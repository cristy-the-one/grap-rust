"""Blind, budgeted trial protocol shared by identification and change diagnosis."""

from copy import deepcopy

from .identification_inputs import MAX_STEPS, steps
from .investigation import _digest, _money


class TimedTrials:
    """Subclasses select the next trial in _choose and evaluate replies in submit."""

    @property
    def profile(self):
        return deepcopy(self._profile)

    def _schedule(self, max_runs, max_events):
        plan = self._plan
        trial = plan["next"]
        if (len(self._history) >= max_runs or len(self._log["events"]) >= max_events
                or self._steps + len(trial["inputs"]) > MAX_STEPS):
            plan.update(state="limited", reason="Run, recording or journal limit reached.")
        elif trial["cost"] > self._budget - self._spent:
            plan.update(state="budget", reason="The next complete reset run exceeds the remaining budget.")
        else:
            trial["id"] = _digest([self._digest, trial])

    @property
    def request(self):
        if self._plan["state"] == "waiting":
            trial = self._plan["next"]
            inputs = list(trial["inputs"])
            request = dict(id=trial["id"], inputs=inputs, steps=steps(self._profile["inputs"], inputs), cost=trial["cost"])
            if "preparation" in trial:
                request["preparation"] = trial["preparation"]
            return request

    def _record(self, event):
        self._log["events"].append(event)
        self._digest = _digest([self._digest, event])
        self._choose()

    def extend(self, amount):
        if self._plan["state"] != "budget" or not _money(amount):
            raise ValueError("add a positive amount at a budget stop")
        self._budget = _money(self._budget + amount)
        self._record(dict(increase=amount))

    def run(self, measure):
        while request := self.request:
            key = request["id"]
            reading = measure(request)
            if reading is None:
                break
            if not isinstance(reading, dict) or set(reading) != {"outputs", "source"}:
                raise ValueError("a reset run needs outputs and source")
            self.submit(key, **reading)
        return self.report()

    def journal(self):
        return deepcopy(self._log)
