"""Continue from a certified interview design by eliciting its timing parameters."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pygrap

from . import deadline_search as search, induction_models as models, state_rust
from .cargo_laws import MAX_CASES, MAX_LAWS, write_suite
from .cargo_project import digest
from .deadline_review import render_deadlines
from .distinguish import observe_candidates, observe_original
from .impact_campaign import save
from .interview import Transcript, _cut, _fingerprint, _read
from .interview_review import word
from .state_certificate import check_file


def _evidence(folder, row, rounds):
    """Trace a split to its earlier answers, the endpoint programs and their two runs."""
    graph = pygrap.IndexedKnowledgeGraph(str(folder))
    ctx = row["context"]
    previous = graph.add_node(ctx["source_sha256"], "CertifiedController")
    row["controller_node"] = previous
    for before, after in zip(rounds, [*rounds[1:], row]):
        prior = graph.add_node(word(before["question"]), "RequirementQuestion")
        graph.add_edge(previous, prior, 1.0, dict(role="next_question", seal=before["seal"]))
        answer = after["decision"]
        previous = graph.add_node(before["key"], "RequirementDecision")
        graph.add_edge(prior, previous, 1.0, dict(role="answered_by", output=str(answer["value"]),
                                                  law=answer.get("law", ""), remaining=str(after["remaining"])))
    if "question" in row:
        node = row["question_node"] = graph.add_node(word(row["question"]), "RequirementQuestion")
        graph.add_edge(previous, node, 1.0, dict(role="next_question", worst_case=str(row["question"]["worst_case"])))
        previous = node
    for plan in row["designs"]:
        proof = graph.add_node(plan["proof_sha256"], "VerificationCertificate")
        edge = dict(role="checked_against", rank=plan["rank"], certificate=plan["certificate"])
        if "question" in row:
            response = row["experiment"]["probes"][0]["responses"][plan["rank"] - 1]
            edge.update(actual=response["actual"], log=response["logs"][0], repeat=response["logs"][1])
        graph.add_edge(previous, proof, 1.0, edge)
    graph.save()


def _measure(project, suite, law, layout, path, row):
    q = row["question"]
    probe = {k: q[k] for k in ("history", "event", "us", "after_us")}
    data = row["experiment"] = dict(probes=[probe])
    folder = suite.evidence / "experiments"
    observe_candidates(suite, project, law, path, [], row["designs"], folder, data,
                       lambda base, plan: state_rust.implement(base, law["function"], layout, plan))
    actual = [(r["rank"], r.get("actual")) for r in probe["responses"]]
    if actual != [(i, o["value"]) for i, o in enumerate(q["choices"], 1)]:
        raise ValueError("the endpoint implementations did not reproduce both predictions twice")
    observe_original(suite, project, folder / "original", data)


def _active(rounds, record):
    """Each later bound on one side replaces an earlier, weaker bound."""
    active = {}
    for before, after in zip(rounds, [*rounds[1:], record]):
        answer = after["decision"]
        if "law" in answer:
            q = before["question"]
            active[q["event"], answer["value"]] = (before["number"], answer["law"])
    return sorted(active.values())


def _endpoints(bounds):
    """The latest endpoint gives the low output, the earliest gives the high one."""
    for rank, side in enumerate((1, 0) if search.size(bounds) > 1 else (1,), 1):
        yield rank, {name: pair[side] for name, pair in bounds.items()}


@dataclass
class DeadlineSession(Transcript):
    origin: Path
    certificate: dict
    layout: dict
    path: str
    lock: str
    base_count: int
    cases: int
    tables: dict

    def _render(self, record):
        return render_deadlines(self.rounds, record)

    def _check_inputs(self):
        super()._check_inputs()
        if _fingerprint(self.origin) != self.context["seal"]:
            raise ValueError("source interview evidence changed")

    def _next(self, decision, excluded):
        """Every new law ends at its first gap, so it introduces no new live prefix."""
        if decision:
            prior = self.current
            bounds = search.narrow(prior["ranges"], prior["question"], decision["value"])
            if bounds is None:
                return dict(state="conflict", remaining=0, ranges={},
                            reason="No cutoff of the selected controller can produce this answer.")
        else:
            bounds = search.ranges(self.certificate, self.tables)
        result = search.search(self.tables, self.certificate["controller"], bounds, excluded,
                               self.context["depth"], self.target["model"].get("observations", {}))
        if result["state"] == "asking":
            added = sum("law" in r["decision"] for r in self.rounds[1:]) + int(bool(decision and "law" in decision))
            slots = min(MAX_LAWS - self.base_count, MAX_CASES - self.cases) - added
            result["answer_slots"] = slots
            if not result["indistinguishable"] and result["minimum_questions"] <= slots:
                # All adjacent pairs can be separated. Each remaining subinterval
                # therefore still admits its median after either numeric answer.
                result["worst_case_questions"] = result["minimum_questions"]
            if slots <= 0:
                del result["question"]
                result.update(state="capacity", reason="The current suite cannot hold another answer.")
            else:
                q = result["question"]
                q["exclude"] = _cut(q)
        return result

    def preview(self):
        return dict(self._next(None, self.excluded), context=self.context, preview=True)

    def _remember(self, folder, record):
        expected = self._next(record["decision"], self.excluded)
        if (any(record.get(k) != v for k, v in expected.items())
                or ("question" in record) != ("question" in expected)):
            raise ValueError("inconsistent deadline calculation in saved round")
        if expected["state"] == "conflict":
            if record["designs"]:
                raise ValueError("a conflicting answer cannot have a certified endpoint")
            return
        root = folder / "check"
        self._check_proofs(root, folder / "laws.json", record["designs"], record["ranges"])
        if expected["state"] == "resolved" and self.rounds:
            compact = root / "boundaries"
            active = _active(self.rounds, record)
            laws = {d["id"]: d for d in self.definitions}
            subset = self.definitions[:self.base_count] + [laws[name] for _, name in active]
            if (_read(compact / "laws.json") != self._document(subset)
                    or record["boundaries"]["answers"] != [n for n, _ in active]):
                raise ValueError("different boundary answers in the compact suite")
            self._check_proofs(compact, compact / "laws.json", [record["boundaries"]["design"]], record["ranges"])

    def _check_proofs(self, root, rules, plans, bounds):
        for (rank, values), plan in zip(_endpoints(bounds), plans, strict=True):
            certificate = root / "evidence" / f"design-{rank}/certificate.json"
            doc = _read(certificate)
            if (plan["rank"] != rank or digest(certificate.read_bytes()) != plan["proof_sha256"]
                    or doc["source_sha256"] != plan["source_sha256"]
                    or doc["controller"] != models.with_cutoffs(self.certificate["controller"], values)):
                raise ValueError("different deadline certificate")
            check_file(self.project, self.profile, rules, certificate)

    def _verify(self, root, rules, bounds, timeout):
        suite, refs = models.load_suite(self, rules, root / "evidence", timeout, self.lock)
        if refs["profile"]["sha256"] != self.context["profile"]:
            raise ValueError("the deadline interview profile changed")
        write_suite(suite.evidence / "suite", self.project, suite.laws, suite.source)
        method = self.certificate["function"]
        tables = models.library_models(suite, method)
        doc = dict(self.certificate, rules_sha256=refs["rules"]["sha256"])
        plans = []
        for rank, values in _endpoints(bounds):
            proof = models.prove(doc, tables, values, self.context["proof_limit"])
            plans.append(models.archive(self.project, suite, refs, proof, self.layout, self.path, rank))
        models.verify_builds(self.project, suite, method, self.layout, self.path, plans)
        return suite, plans

    def _build(self, folder, record, timeout):
        record.update(self._next(record["decision"], record["excluded"]))
        record.update(function=self.certificate["function"], designs=[])
        if record["state"] == "incomplete":
            raise ValueError(record["reason"])
        if record["state"] != "conflict":
            suite, plans = self._verify(folder / "check", folder / "laws.json", record["ranges"], timeout)
            record["designs"] = plans
            if "question" in record:
                _measure(self.project, suite, self.target, self.layout, self.path, record)
            if record["state"] == "resolved" and self.rounds:
                active = _active(self.rounds, record)
                compact = folder / "check/boundaries"
                compact.mkdir()
                definitions = self.definitions[:self.base_count]
                definitions.extend(suite.laws[name]["definition"] for _, name in active)
                save(compact / "laws.json", self._document(definitions))
                _, [proof] = self._verify(compact, compact / "laws.json", record["ranges"], timeout)
                if proof["source_sha256"] != plans[0]["source_sha256"]:
                    raise ValueError("boundary suite changed the controller")
                record["boundaries"] = dict(answers=[n for n, _ in active], design=proof)
        _evidence(folder / "check/evidence/graph", record, self.rounds)


def open_deadlines(session, root, *, number=None, rank=None):
    """Pin a separate transcript to one certified structure and a specific sealed round."""
    number = len(session.rounds) if number is None else number
    if type(number) is not int or not 1 <= number <= len(session.rounds):
        raise ValueError("select an existing interview round")
    row = session.rounds[number - 1]
    if not row["designs"] or row["state"] == "incomplete":
        raise ValueError("the round has no usable set of certified designs")
    root = root.resolve()
    if root.is_relative_to(session.root) or session.root.is_relative_to(root):
        raise ValueError("use a separate directory for the deadline interview")
    session.project.check_evidence_dir(root)
    ranks = [d["rank"] for d in row["designs"]]
    if rank is None and len(ranks) == 1:
        rank = ranks[0]
    if type(rank) is not int or rank not in ranks:
        raise ValueError("choose a certified controller with --design from " + ", ".join(map(str, ranks)))
    suite, report = models.snapshot(session, number, 10)
    documents, tables, layout, path = models.certified(session, number, suite, report)
    doc = documents[rank]
    if not search.ranges(doc, tables):
        raise ValueError("this controller has no distinct threshold outputs")
    ctx = dict(session.context, mode="deadlines", origin=number, seal=row["seal"], design=rank,
               source_sha256=doc["source_sha256"])
    definitions = [law["definition"] for law in suite.laws.values()]
    branch = DeadlineSession(session.project, session.profile, session.rules, root, ctx, session.target,
                             definitions, row["excluded"].copy(), [], session.root / row["folder"],
                             doc, layout, path, suite.lock, len(definitions),
                             sum(len(law["cases"]) for law in suite.laws.values()), tables)
    return branch.resume()
