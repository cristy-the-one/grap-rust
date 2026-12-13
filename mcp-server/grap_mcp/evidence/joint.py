"""Ask one question across every certified controller and its compatible timings."""

from . import hidden, joint_policy, joint_recovery, joint_search, timed
from .controller_interview import ControllerInterview, _evidence, open_branch
from .joint_review import render_joint


class JointSession(ControllerInterview):
    mode = "joint"
    compact_name = "basis"

    @property
    def codes(self):
        return {rank: doc["controller"] for rank, doc in self.documents.items()}

    def _render(self, record):
        return render_joint(self.rounds, record)

    @property
    def can_recover(self):
        return bool(self.current and self.current["state"] == "conflict")

    @property
    def can_expand(self):
        return bool(self.current and joint_recovery.expansion(self.current))

    @property
    def search_stage(self):
        if self.current and (stage := joint_recovery.expansion(self.current)):
            return stage
        stages = {joint_recovery.grammar(code) for code in self.codes.values()}
        if len(stages) != 1:
            raise ValueError("the joint population must share one synthesis grammar")
        return stages.pop()

    @property
    def guarded(self):
        return self.search_stage in ("guarded", "composed")

    @property
    def expanded(self):
        return self.search_stage != "scalar"

    def expand(self, *, timeout=10):
        """Advance one search stage without changing the saved evidence."""
        if not self.can_expand:
            raise ValueError("expansion requires a joint model gap")
        self.project.check_evidence_dir(self.root)
        return self._publish(None, self.definitions, self.excluded, timeout)

    def recover(self, *, timeout=10):
        """Publish a new search without answering twice or altering the rejected round."""
        if not self.can_recover:
            raise ValueError("recovery requires a joint answer that eliminated every current program")
        self.project.check_evidence_dir(self.root)
        return self._publish(None, self.definitions, self.excluded, timeout)

    def _replay_decision(self, record):
        if self.can_recover or self.can_expand:
            if record["decision"] is not None or not record.get("recovery"):
                raise ValueError("a recovery must preserve the rejected answer exactly once")
        else:
            super()._replay_decision(record)

    def _build(self, folder, record, timeout):
        if not (self.can_recover or self.can_expand):
            return super()._build(folder, record, timeout)
        summary, restart = joint_recovery.build(self, folder, timeout)
        record["recovery"] = summary
        if restart:
            ControllerInterview._build(restart, folder, record, timeout)
        else:
            record.update(joint_recovery.stopped(summary, self.target["function"]))
            _evidence(folder / "check/evidence/graph", record, self.rounds)

    def _remember(self, folder, record):
        if not (self.can_recover or self.can_expand):
            if "recovery" in record:
                raise ValueError("unexpected recovery without a rejected population")
            return super()._remember(folder, record)
        summary, restart = joint_recovery.restore(self, folder)
        if summary != record["recovery"]:
            raise ValueError("recovery differs from the checked search")
        if not restart:
            expected = joint_recovery.stopped(summary, self.target["function"])
            if "question" in record or any(record.get(k) != v for k, v in expected.items()):
                raise ValueError("failed recovery cannot supply a question or a design")
            return
        ControllerInterview._remember(restart, folder, record)
        self.documents, self.tables, self.start = restart.documents, restart.tables, restart.start
        self.base_count, self.cases = restart.base_count, restart.cases

    def _choose(self, decision, excluded, slots):
        laws = [dict(model=m) for m in self.tables.values()]
        if decision:
            prior = self.current
            pool = joint_search.narrow(prior["structures"], prior["question"], decision["value"])
            decisions = [r["decision"] for r in self.active[1:]] + [decision]
            for before, answer in zip(self.active, decisions, strict=True):
                laws = joint_policy.extend(laws, self.target, before["question"], answer["value"])
        else:
            pool = joint_search.families(self.documents, self.tables)
        depth = self.context["depth"]
        labels = self.target["model"].get("observations", {})
        result = joint_search.search(laws, self.codes, pool, excluded, depth, labels)
        tree = None
        if result["state"] == "asking" and slots > 0:
            # Only output cutoffs vary within a structure. All endpoints
            # follow the same guard path on this concrete question.
            active = {f["rank"]: self.documents[f["rank"]]["controller"] for f in pool}
            timed.explain_prefix(result["question"], active)
            hidden.explain(result["question"], active)
            policy, tree = joint_policy.build(result, laws, self.target, self.codes, excluded, depth, slots)
            result["policy"] = policy
        return result, tree

    def _endpoints(self, row):
        return joint_search.endpoints(row["structures"])

    def _basis(self, row):
        initial = joint_search.families(self.documents, self.tables)
        return joint_policy.basis(self.active, row, self.codes, initial)


def open_joint(session, root, *, number=None):
    return open_branch(JointSession, session, root, number)
