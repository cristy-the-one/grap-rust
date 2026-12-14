"""Resume a requirements interview from immutable, independently built rounds."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

import pygrap

from . import hidden as mealy, interview_audit, model_gap, state_inference, table_agreement, timed
from .cargo_impact import load_links
from .cargo_laws import compile_laws
from .cargo_project import CargoProject, digest, snapshot_digest
from .challenge import challenge
from .challenge_review import render_challenge
from .distinguish import answer_law
from .impact_campaign import save
from .interview_review import render_interview
from .replay import _unique
from .state_product import MAX_STATES


def _read(path):
    return json.loads(path.read_bytes(), object_pairs_hook=_unique)


def _fingerprint(folder):
    """Cover the review inputs, Rust sources, patches, proofs and paired logs.

    The queryable graph is a derived index and may change when opened.
    """
    files = {}
    root = folder.resolve()
    for path in folder.rglob("*"):
        name = path.relative_to(folder).as_posix()
        if name not in ("round.json", "laws.json") and not name.startswith("check/"):
            continue
        if name.startswith(("check/evidence/graph/", "check/search/evidence/graph/")):
            continue
        if path.is_symlink() or not path.resolve().is_relative_to(root):
            raise ValueError("linked file in interview evidence")
        if path.is_file():
            files[name] = digest(path.read_bytes())
    return snapshot_digest(files)


def _cut(probe):
    """Exclude the first missing input, preserving all declared alternatives."""
    gap = probe["gap"]
    rows = [*probe["history"], probe][:gap["step"]]
    delays = [r["after_us"] for r in rows]
    if gap["kind"] == "event":
        delays[-1] = None
    return dict(events=[r["event"] for r in rows], delays=delays)


def _question(trial):
    probe, = trial["probes"]
    question, = trial["questions"]
    choices = [dict(value=item["value"], label=item["label"], ranks=item["ranks"])
               for item in question["alternatives"]]
    return dict(event=probe["event"], us=probe["us"], after_us=probe["after_us"],
                history=probe["history"], gap=probe["gap"], exclude=_cut(probe),
                choices=choices, worst_case=trial["worst_case"], partitions=trial["partitions"],
                original=trial["original"].get("values", [None])[0], node=probe["node"])


def decision_for(previous, answer, why):
    if previous["state"] != "asking":
        raise ValueError("no open question in this round")
    key, _, value = answer.partition("=")
    if key != previous["key"]:
        raise ValueError("stale question key, display the current round before answering")
    if value != "exclude":
        if not re.fullmatch(r"0|-?[1-9][0-9]{0,9}", value) or not -(2**31) <= int(value) < 2**31:
            raise ValueError("answer with a signed 32-bit integer or exclude")
        value = int(value)
    if len(why) > 1024:
        raise ValueError("the reason must fit in 1024 characters")
    return dict(question=key, value=value, why=why.strip())


def _apply(previous, decision, target, definitions, excluded):
    q = previous["question"]
    if decision["value"] == "exclude":
        excluded.append(q["exclude"])
        return
    probe = dict(q, prefix=len(q["history"]), number=previous["number"])
    rule = answer_law(target, q["history"], probe, decision["value"], {d["id"] for d in definitions})
    definitions.append(rule)
    decision["law"] = rule["id"]


def _changes(previous, decision, designs):
    """Use implementation hashes across rounds. Ranks are local to a build."""
    if not previous:
        return None
    value = decision["value"]
    compatible = {rank for choice in previous["question"]["choices"]
                  if value == "exclude" or value == choice["value"] for rank in choice["ranks"]}
    prior = {d["sha256"]: d["rank"] for d in previous["designs"]}
    current = {d["sha256"]: d["rank"] for d in designs}
    eliminated = sorted(set(prior.values()) - compatible)
    retained = [dict(before=prior[h], after=current[h]) for h in prior if h in current]
    if any(pair["before"] in eliminated for pair in retained):
        raise ValueError("a rejected implementation was certified against the new answer")
    return dict(eliminated=eliminated, retained=retained,
                unconfirmed=sorted(compatible - {p["before"] for p in retained}),
                new=[rank for h, rank in current.items() if h not in prior])


def _summary(report, previous, decision):
    data, = report["synthesis"]
    trial = data.get("adequacy", {})
    plans = data["candidates"]
    designs = [dict(rank=p["rank"], sha256=p["source_sha256"], family=p["family"],
                    certificate=p["proof"]["certificate"], patch=p["patch"])
               for p in plans if p["state"] == "verified" and p["proof"]["state"] == "proved"]
    out = dict(function=data["function"], original=report["state"], designs=designs,
               changes=_changes(previous, decision, designs), decision=decision,
               failures=[k for k, law in report["laws"].items() if law["state"] == "counterexample"])
    if trial.get("state") == "confirmed":
        if not trial["questions"][0]["includes_suite"]:
            return dict(out, state="capacity", reason="The next answer would exceed the suite limits.")
        question = _question(trial)
        programs = {p["rank"]: p for p in plans if p["state"] == "verified"}
        timed.explain_prefix(question, programs)
        mealy.explain(question, programs)
        return dict(out, state="asking", question=question)
    if (trial.get("state") == "incomplete" or data["state"] in ("unsupported", "incomplete")
            or any(p["state"] == "incomplete" for p in plans)):
        reason = trial.get("reason") if trial.get("state") == "incomplete" else data.get("reason")
        return dict(out, state="incomplete", reason=reason or "Some candidates could not be checked.")
    if not designs:
        return dict(out, state="no_design", reason="No certified design was found within the search limits.")
    if len(designs) == 1:
        return dict(out, state="single", reason="One certified design remains in this search. "
                    "Other designs or untested requirements may still exist.")
    return dict(out, state="unresolved", reason="No permitted disagreement was found within the event depth.")


def _record_decisions(folder, report, history, record):
    """Recreate the decision chain locally. Node numbers never cross graph boundaries."""
    if not history:
        return
    graph = pygrap.IndexedKnowledgeGraph(str(folder))
    origin = report["laws"][record["context"]["law"]]["node"]
    previous = None
    entries = record["decisions"] = []
    for before, after in zip(history, [*history[1:], record]):
        decision = after["decision"]
        node = graph.add_node(before["key"], "RequirementDecision")
        entries.append(dict(node=node, round=before["number"], question=before["key"]))
        graph.add_edge(origin, node, 1.0, dict(role="reviewed_in", round=before["number"],
                                              answer=str(decision["value"]), evidence=before["seal"]))
        if previous is not None:
            graph.add_edge(previous, node, 1.0, dict(role="next_decision"))
        if "law" in decision:
            graph.add_edge(node, report["laws"][decision["law"]]["node"], 1.0,
                           dict(role="specified_by", expected=decision["value"]))
        previous = node
    if "question" in record:
        graph.add_edge(previous, record["question"]["node"], 1.0, dict(role="next_question"))
    graph.save()


@dataclass
class Transcript(ABC):
    """Share the decision protocol and commit each verified round atomically."""

    project: CargoProject
    profile: Path
    rules: Path
    root: Path
    context: dict
    target: dict
    definitions: list
    excluded: list
    rounds: list

    @property
    def current(self):
        return self.rounds[-1] if self.rounds else None

    def resume(self):
        for folder in sorted(self.root.glob("round-*"), key=lambda f: (len(f.name), f.name)):
            if folder.name != f"round-{len(self.rounds) + 1:03d}":
                raise ValueError("missing or unexpected interview round")
            self._accept(folder)
        return self

    @abstractmethod
    def _remember(self, folder, record):
        """Check or index the result while replaying the transcript."""

    @abstractmethod
    def _build(self, folder, record, timeout):
        """Fill in this round's evidence and decision options."""

    @abstractmethod
    def _render(self, record):
        """Render a review for the newly sealed round."""

    def _replay_decision(self, record):
        decision = record["decision"]
        if not isinstance(decision, dict):
            raise ValueError("missing decision in interview history")
        choice = decision_for(self.current, f'{decision["question"]}={decision["value"]}', decision["why"])
        _apply(self.current, choice, self.target, self.definitions, self.excluded)
        if choice != decision:
            raise ValueError("inconsistent decision in interview history")

    def _accept(self, folder):
        if folder.is_symlink() or not folder.is_dir() or folder.resolve().parent != self.root:
            raise ValueError("invalid interview round directory")
        seal = (folder / "seal.txt").read_text(encoding="ascii").strip()
        if _fingerprint(folder) != seal:
            raise ValueError(f"changed evidence in {folder.name}")
        record = _read(folder / "round.json")
        if record["context"] != self.context:
            raise ValueError("project, profile, starting laws or search settings changed")
        if (record["number"] != len(self.rounds) + 1
                or record["previous"] != (self.current["seal"] if self.current else None)):
            raise ValueError("broken interview history")
        if self.current:
            self._replay_decision(record)
        elif record["decision"] is not None:
            raise ValueError("unexpected decision in the first round")
        if _read(folder / "laws.json") != self._document(self.definitions):
            raise ValueError("the saved suite differs from the interview decisions")
        if record["excluded"] != self.excluded:
            raise ValueError("the saved exclusions differ from the interview decisions")
        self._remember(folder, record)
        self.rounds.append(dict(record, key=seal[:12], seal=seal, folder=folder.name))

    def _document(self, definitions):
        return dict(version=1, project=self.project.package, laws=definitions)

    def _check_inputs(self):
        """A terminal prompt can stay open while the engineer edits the project."""
        if (digest(self.rules.read_bytes()) != self.context["rules"]
                or digest(self.profile.read_bytes()) != self.context["profile"]
                or CargoProject(self.project.root).revision != self.context["revision"]):
            raise ValueError("the project or interview inputs changed while awaiting an answer")
        for row in self.rounds:
            if _fingerprint(self.root / row["folder"]) != row["seal"]:
                raise ValueError(f'changed evidence in {row["folder"]}')

    def advance(self, answer=None, why="", *, timeout=10):
        """Publish a complete new round or leave the previous round current."""
        self.project.check_evidence_dir(self.root)
        previous = self.current
        definitions, excluded = self.definitions.copy(), self.excluded.copy()
        decision = None
        if previous:
            if not answer:
                raise ValueError("supply the current question key and an answer")
            decision = decision_for(previous, answer, why)
            _apply(previous, decision, self.target, definitions, excluded)
        elif answer is not None or why:
            raise ValueError("start the interview before answering")
        return self._publish(decision, definitions, excluded, timeout)

    def _publish(self, decision, definitions, excluded, timeout):
        self._check_inputs()
        previous = self.current
        number = len(self.rounds) + 1
        dest = self.root / f"round-{number:03d}"
        if dest.exists():
            raise ValueError("another round was published, reload the session")
        self.root.mkdir(parents=True, exist_ok=True)
        ctx = self.context
        with TemporaryDirectory(dir=self.root, prefix="building-") as work:
            folder = Path(work) / dest.name
            folder.mkdir()
            save(folder / "laws.json", self._document(definitions))
            record = dict(number=number, context=ctx, previous=previous["seal"] if previous else None,
                          decision=decision, excluded=excluded, laws=len(definitions))
            self._build(folder, record, timeout)
            save(folder / "round.json", record)
            seal = _fingerprint(folder)
            (folder / "seal.txt").write_text(seal, encoding="ascii")
            page = self._render(dict(record, key=seal[:12]))
            (folder / "index.html").write_text(page, encoding="utf-8", newline="")
            folder.rename(dest)
        self._accept(dest)
        return self.current


@dataclass
class Session(Transcript):
    catalog: dict = field(default_factory=dict)
    initial_tables: dict = field(default_factory=dict)

    def preview(self):
        return dict(state="preview", context=self.context, laws=len(self.definitions),
                    agreement=table_agreement.check(self.initial_tables))

    def _remember(self, folder, record):
        interview_audit.remember(self.catalog, _read(folder / "check/challenge.json"), record["number"])

    def _render(self, record):
        return render_interview(self.rounds, record)

    def _build(self, folder, record, timeout):
        ctx, decision = self.context, record["decision"]
        path, check = folder / "laws.json", folder / "check"
        report = challenge(self.project, self.profile, path, check, run=True, timeout=timeout,
                           synthesis_limit=ctx["limit"], proof_limit=ctx["proof_limit"],
                           expanded=ctx.get("expanded", False), guarded=ctx.get("guarded", False),
                           composed=ctx.get("composed", False),
                           hidden=ctx.get("hidden", False),
                           adequacy_depth=ctx["depth"], interview=dict(law=ctx["law"], excluded=record["excluded"]))
        if report["profile"]["sha256"] != ctx["profile"] or report["rules"]["sha256"] != digest(path.read_bytes()):
            raise ValueError("interview inputs changed during verification")
        record.update(_summary(report, self.current, decision))
        if record["state"] == "no_design":
            data, = report["synthesis"]
            tables = {k: report["laws"][k]["model"] for k in data["laws"]}
            record["agreement"] = table_agreement.check(tables)
            record["cause"], record["reason"] = table_agreement.explain_failure(record["agreement"], data)
            if record["cause"] == "model_gap":
                record["core"] = model_gap.reduce_cases({k: report["laws"][k] for k in tables})
        if decision:
            catalog = self.catalog.copy()
            interview_audit.remember(catalog, report, record["number"])
            decisions = [r["decision"] for r in self.rounds[1:]] + [decision]
            record["audit"] = interview_audit.audit(catalog, decisions, report["laws"])
        _record_decisions(check / "evidence/graph", report, self.rounds, record)
        save(check / "challenge.json", report)
        (check / "review.html").write_text(render_challenge(report), encoding="utf-8", newline="")


def open_session(project, profile, rules, root, *, law=None, limit=8, depth=4, proof_limit=4096,
                 expanded=False, guarded=False, composed=False, hidden=False):
    """Rebuild the cumulative suite from the caller's inputs and ordered decisions."""
    if any(type(n) is not int or not 1 <= n <= cap for n, cap in ((limit, 8), (depth, 5), (proof_limit, MAX_STATES))):
        raise ValueError("invalid interview search limits")
    links, profile_ref = load_links(project, profile)
    laws, ref, _ = compile_laws(project, links, rules, expand_replays=True)
    eligible = [k for k, v in laws.items() if v["kind"] == "state_machine" and v["model"]["driver"] == "library"]
    if law is None and len(eligible) == 1:
        law = eligible[0]
    if law not in eligible:
        raise ValueError("select a library state machine with --law from " + ", ".join(eligible))
    context = dict(version=1, revision=project.revision, profile=profile_ref["sha256"], rules=ref["sha256"],
                   law=law, depth=depth, limit=limit, proof_limit=proof_limit)
    context.update(state_inference.flags(state_inference.select(expanded, guarded, composed, hidden)))
    root = root.resolve()
    tables = {k: laws[k]["model"] for k in eligible if laws[k]["function"] == laws[law]["function"]}
    session = Session(project, profile, rules, root, context, laws[law],
                      [v["definition"] for v in laws.values()], [], [], initial_tables=tables)
    return session.resume()
