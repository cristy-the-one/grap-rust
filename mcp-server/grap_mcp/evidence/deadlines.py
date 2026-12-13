"""Continue from a certified interview design by eliciting its timing parameters."""

from . import deadline_search as search
from .controller_interview import ControllerInterview, open_branch
from .deadline_review import render_deadlines


class DeadlineSession(ControllerInterview):
    mode = "deadlines"
    compact_name = "boundaries"

    @property
    def certificate(self):
        return self.documents[self.context["design"]]

    def _render(self, record):
        return render_deadlines(self.rounds, record)

    def _choose(self, decision, excluded, slots):
        """Every new law ends at its first gap, so it introduces no new live prefix."""
        if decision:
            prior = self.current
            bounds = search.narrow(prior["ranges"], prior["question"], decision["value"])
            if bounds is None:
                return dict(state="conflict", remaining=0, ranges={},
                            reason="No cutoff of the selected controller can produce this answer."), None
        else:
            bounds = search.ranges(self.certificate, self.tables)
        result = search.search(self.tables, self.certificate["controller"], bounds, excluded,
                               self.context["depth"], self.target["model"].get("observations", {}))
        if (result["state"] == "asking" and not result["indistinguishable"]
                and result["minimum_questions"] <= slots):
            # All adjacent pairs can be separated. Each remaining subinterval
            # therefore still admits its median after either numeric answer.
            result["worst_case_questions"] = result["minimum_questions"]
        return result, None

    def _endpoints(self, row):
        """The latest endpoint gives the low output, the earliest gives the high one."""
        bounds = row["ranges"]
        for side in ((1, 0) if search.size(bounds) > 1 else (1,)):
            yield self.context["design"], {name: pair[side] for name, pair in bounds.items()}

    def _basis(self, row):
        """Each later bound on one side replaces an earlier, weaker bound."""
        active = {}
        for before, after in zip(self.rounds, [*self.rounds[1:], row]):
            answer = after["decision"]
            if "law" in answer:
                q = before["question"]
                active[q["event"], answer["value"]] = (before["number"], answer["law"])
        return sorted(active.values())


def open_deadlines(session, root, *, number=None, rank=None):
    branch = open_branch(DeadlineSession, session, root, number, rank)
    if branch.certificate["controller"]["family"] == "hidden":
        raise ValueError("use --joint to investigate hidden states")
    if branch.certificate["controller"]["family"] == "timed":
        raise ValueError("use --joint to investigate multi-region timing")
    if not search.ranges(branch.certificate, branch.tables):
        raise ValueError("this controller has no distinct threshold outputs")
    return branch
