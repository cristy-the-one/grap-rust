"""Ask one question across every certified controller and its compatible timings."""

from . import joint_policy, joint_search
from .controller_interview import ControllerInterview, open_branch
from .joint_review import render_joint


class JointSession(ControllerInterview):
    mode = "joint"
    compact_name = "basis"

    @property
    def codes(self):
        return {rank: doc["controller"] for rank, doc in self.documents.items()}

    def _render(self, record):
        return render_joint(self.rounds, record)

    def _choose(self, decision, excluded, slots):
        laws = [dict(model=m) for m in self.tables.values()]
        if decision:
            prior = self.current
            pool = joint_search.narrow(prior["structures"], prior["question"], decision["value"])
            decisions = [r["decision"] for r in self.rounds[1:]] + [decision]
            for before, answer in zip(self.rounds, decisions, strict=True):
                laws = joint_policy.extend(laws, self.target, before["question"], answer["value"])
        else:
            pool = joint_search.families(self.documents, self.tables)
        depth = self.context["depth"]
        labels = self.target["model"].get("observations", {})
        result = joint_search.search(laws, self.codes, pool, excluded, depth, labels)
        tree = None
        if result["state"] == "asking" and slots > 0:
            policy, tree = joint_policy.build(result, laws, self.target, self.codes, excluded, depth, slots)
            result["policy"] = policy
        return result, tree

    def _endpoints(self, row):
        return joint_search.endpoints(row["structures"])

    def _basis(self, row):
        initial = joint_search.families(self.documents, self.tables)
        return joint_policy.basis(self.rounds, row, self.codes, initial)


def open_joint(session, root, *, number=None):
    return open_branch(JointSession, session, root, number)
