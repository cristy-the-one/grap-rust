"""Run a sealed follow-up interview over one or more certified structures."""

from __future__ import annotations

from abc import abstractmethod
from dataclasses import dataclass
from pathlib import Path

import pygrap

from . import hidden, induction_models as models, state_rust
from .cargo_laws import MAX_CASES, MAX_LAWS, write_suite
from .cargo_project import digest
from .distinguish import observe_candidates, observe_original
from .impact_campaign import save
from .interview import Transcript, _cut, _fingerprint, _read
from .interview_review import word
from .state_certificate import check_file


def _evidence(folder, row, rounds):
    """Trace a split to its earlier answers, the endpoint programs and their two runs."""
    graph = pygrap.IndexedKnowledgeGraph(str(folder))
    ctx = row["context"]
    if "sources" in ctx:
        previous = graph.add_node(ctx["seal"], "ControllerSet")
        for source in ctx["sources"]:
            controller = graph.add_node(source["sha256"], "CertifiedController")
            graph.add_edge(previous, controller, 1.0, dict(role="includes", rank=source["rank"]))
    else:
        previous = graph.add_node(ctx["source_sha256"], "CertifiedController")
    row["controller_node"] = previous
    for before, after in zip(rounds, [*rounds[1:], row]):
        if recovery := after.get("recovery"):
            node = graph.add_node(before["seal"], "ControllerSearch")
            graph.add_edge(previous, node, 1.0, dict(role="triggered", outcome=recovery["state"],
                                                     round=after["number"]))
            base = f'../../../round-{after["number"]:03d}/check/search/evidence'
            for source in recovery["sources"]:
                controller = graph.add_node(source["sha256"], "CertifiedController")
                graph.add_edge(node, controller, 1.0, dict(role="recovered", rank=source["rank"],
                                                            certificate=f'{base}/{source["certificate"]}'))
            previous = node
            continue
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
        if plan["family"] == "hidden":
            certificate = _read(folder.parent / plan["certificate"])
            hidden.record(graph, proof, plan["proof_sha256"], plan, certificate["distinctions"])
        edge = dict(role="checked_against", rank=plan["rank"], certificate=plan["certificate"])
        if "structure" in plan:
            edge["structure"] = plan["structure"]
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
    predicted = q.get("predicted", [o["value"] for o in q["choices"]])
    if actual != list(enumerate(predicted, 1)):
        raise ValueError("the endpoint implementations did not reproduce every prediction twice")
    observe_original(suite, project, folder / "original", data)


@dataclass
class ControllerInterview(Transcript):
    origin: Path
    documents: dict
    layout: dict
    path: str
    lock: str
    base_count: int
    cases: int
    tables: dict
    start: int = 0

    @property
    def active(self):
        """Rounds since the latest synthesis, whose laws already include all earlier answers."""
        return self.rounds[self.start:]

    def _check_inputs(self):
        super()._check_inputs()
        if _fingerprint(self.origin) != self.context["seal"]:
            raise ValueError("source interview evidence changed")

    @abstractmethod
    def _choose(self, decision, excluded, slots):
        """Return the next result and an optional decision tree."""

    @abstractmethod
    def _endpoints(self, row):
        """Yield source rank and cutoff assignment in predicted observation order."""

    @abstractmethod
    def _basis(self, row):
        """Return the question numbers and law IDs for a smaller resolved suite."""

    def _next(self, decision, excluded):
        added = sum("law" in r["decision"] for r in self.active[1:]) + int(bool(decision and "law" in decision))
        slots = min(MAX_LAWS - self.base_count, MAX_CASES - self.cases) - added
        result, tree = self._choose(decision, excluded, slots)
        if result["state"] == "asking":
            result["answer_slots"] = slots
            if slots <= 0:
                del result["question"]
                result.update(state="capacity", reason="The current suite cannot hold another answer.")
            else:
                q = result["question"]
                q["exclude"] = _cut(q)
        return result, tree

    def preview(self):
        result, _ = self._next(None, self.excluded)
        return dict(result, context=self.context, preview=True)

    def _remember(self, folder, record):
        expected, tree = self._next(record["decision"], self.excluded)
        if (any(record.get(k) != v for k, v in expected.items())
                or ("question" in record) != ("question" in expected)):
            raise ValueError("inconsistent controller calculation in saved round")
        root = folder / "check"
        if tree is not None and _read(root / "policy.json") != tree:
            raise ValueError("the saved decision tree differs from the computed policy")
        if expected["state"] == "conflict":
            if record["designs"]:
                raise ValueError("a conflicting answer cannot have a certified endpoint")
            return
        self._check_proofs(root, folder / "laws.json", record["designs"], record)
        if expected["state"] == "resolved" and self.active and (active := self._basis(record)):
            compact = root / self.compact_name
            laws = {d["id"]: d for d in self.definitions}
            subset = self.definitions[:self.base_count] + [laws[name] for _, name in active]
            info = record[self.compact_name]
            if (_read(compact / "laws.json") != self._document(subset)
                    or info["answers"] != [n for n, _ in active]):
                raise ValueError("different answers in the compact suite")
            self._check_proofs(compact, compact / "laws.json", [info["design"]], record)

    def _check_proofs(self, root, rules, plans, row):
        pairs = zip(self._endpoints(row), plans, strict=True)
        for rank, ((source, values), plan) in enumerate(pairs, 1):
            certificate = root / "evidence" / f"design-{rank}/certificate.json"
            doc = _read(certificate)
            expected = models.with_cutoffs(self.documents[source]["controller"], values)
            if (plan["rank"] != rank or plan.get("structure", source) != source
                    or digest(certificate.read_bytes()) != plan["proof_sha256"]
                    or doc["source_sha256"] != plan["source_sha256"] or doc["controller"] != expected):
                raise ValueError("different controller certificate")
            check_file(self.project, self.profile, rules, certificate)

    def _verify(self, root, rules, row, timeout):
        suite, refs = models.load_suite(self, rules, root / "evidence", timeout, self.lock)
        if refs["profile"]["sha256"] != self.context["profile"]:
            raise ValueError("the interview profile changed")
        write_suite(suite.evidence / "suite", self.project, suite.laws, suite.source)
        method = row["function"]
        tables = models.library_models(suite, method)
        plans = []
        for rank, (source, values) in enumerate(self._endpoints(row), 1):
            doc = dict(self.documents[source], rules_sha256=refs["rules"]["sha256"])
            proof = models.prove(doc, tables, values, self.context["proof_limit"])
            plan = models.archive(self.project, suite, refs, proof, self.layout, self.path, rank)
            plan["structure"] = source
            plans.append(plan)
        models.verify_builds(self.project, suite, method, self.layout, self.path, plans)
        return suite, plans

    def _build(self, folder, record, timeout):
        result, tree = self._next(record["decision"], record["excluded"])
        record.update(result)
        record.update(function=self.target["function"], designs=[])
        if record["state"] == "incomplete":
            raise ValueError(record["reason"])
        root = folder / "check"
        if record["state"] != "conflict":
            suite, plans = self._verify(root, folder / "laws.json", record, timeout)
            record["designs"] = plans
            if "question" in record:
                _measure(self.project, suite, self.target, self.layout, self.path, record)
            if tree is not None:
                save(root / "policy.json", tree)
            if record["state"] == "resolved" and self.active and (active := self._basis(record)):
                compact = root / self.compact_name
                compact.mkdir()
                definitions = self.definitions[:self.base_count]
                definitions.extend(suite.laws[name]["definition"] for _, name in active)
                save(compact / "laws.json", self._document(definitions))
                _, [proof] = self._verify(compact, compact / "laws.json", record, timeout)
                if proof["source_sha256"] != plans[0]["source_sha256"]:
                    raise ValueError("compact suite changed the controller")
                record[self.compact_name] = dict(answers=[n for n, _ in active], design=proof)
        _evidence(root / "evidence/graph", record, self.rounds)


def open_branch(cls, session, root, number, rank=None):
    """Pin a separate transcript to a specific sealed source round."""
    number = len(session.rounds) if number is None else number
    if type(number) is not int or not 1 <= number <= len(session.rounds):
        raise ValueError("select an existing interview round")
    row = session.rounds[number - 1]
    if not row["designs"] or row["state"] == "incomplete":
        raise ValueError("the round has no usable set of certified designs")
    root = root.resolve()
    if root.is_relative_to(session.root) or session.root.is_relative_to(root):
        raise ValueError("use a separate directory for the follow-up interview")
    session.project.check_evidence_dir(root)
    ctx = dict(session.context, mode=cls.mode, origin=number, seal=row["seal"])
    suite, report = models.snapshot(session, number, 10)
    documents, tables, layout, path = models.certified(session, number, suite, report)
    if cls.mode == "deadlines":
        if rank is None and len(documents) == 1:
            rank = next(iter(documents))
        if type(rank) is not int or rank not in documents:
            raise ValueError("choose a certified controller with --design from " + ", ".join(map(str, documents)))
        documents = {rank: documents[rank]}
        ctx.update(design=rank, source_sha256=documents[rank]["source_sha256"])
    else:
        ctx["sources"] = row["designs"]
    definitions = [law["definition"] for law in suite.laws.values()]
    branch = cls(session.project, session.profile, session.rules, root, ctx, session.target,
                 definitions, row["excluded"].copy(), [], session.root / row["folder"],
                 documents, layout, path, suite.lock, len(definitions),
                 sum(len(law["cases"]) for law in suite.laws.values()), tables)
    return branch.resume()
