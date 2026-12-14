"""Test competing behavioral explanations of the last observed change."""

from copy import deepcopy

from . import change_mechanisms, changes, decision_cases, identification_inputs, mechanism_probes, recordings
from .identification import MAX_EVENTS, MAX_RUNS
from .investigation import _digest, _money
from .timed_trials import TimedTrials


FORMAT = "grap-explanation-v1"


class Session(TimedTrials):
    def __init__(self, baseline, runs, *, max_faults, budget, fixtures=None):
        timeline = changes.analyze(baseline, runs, max_faults=max_faults, price_final=True)
        self._profile = deepcopy(baseline["profile"])
        self._original = change_mechanisms.Machine(deepcopy(baseline["model"]))
        self._limit, self._budget = max_faults, _money(budget)
        self._preparations = dict(default=dict(state=None, cost=self._profile["reset_cost"],
                                               instruction="Use the original preparation."))
        if fixtures is not None:
            self._register(fixtures)
        self._log = deepcopy(dict(format=FORMAT, baseline=baseline, runs=runs, max_faults=max_faults,
                                  budget=budget, fixtures=fixtures, events=[]))
        self._digest = _digest(self._log)
        self._sources = {r["source"] for r in baseline["runs"] + runs}
        self._steps = self._spent = 0
        self._history = []
        self._cuts = timeline.get("prefix_costs", [])
        self._finding, proposals, self._tested = change_mechanisms.propose(self._original.rows, timeline)
        self._machines, self._candidates = {}, {}
        for name, (machine, edit, fits) in proposals.items():
            self._machines[name] = machine
            self._candidates[name] = dict(id=name, edit=edit, fits=fits, disagreements=[])
        self._choose()

    def _register(self, fixtures):
        if not isinstance(fixtures, dict) or not fixtures:
            raise ValueError("declare at least one independent fixture")
        states = {p["state"] for p in self._preparations.values()}
        for name, spec in fixtures.items():
            decision_cases._name(name)
            if name in self._preparations or not isinstance(spec, dict) or set(spec) != {"state", "cost", "instruction"}:
                raise ValueError("each new fixture needs a unique name, state, cost and instruction")
            state = recordings._integer(spec["state"], 0, len(self._original.rows) - 1, "state")
            recordings._integer(spec["cost"], 0, 10**9, "cost")
            decision_cases._text(spec["instruction"], "instruction", 1024)
            if state in states:
                raise ValueError("supply one fixture per distinct state")
            states.add(state)
        self._preparations.update(deepcopy(fixtures))

    def add_fixtures(self, fixtures):
        if self._plan["state"] != "equivalent" or len(self._log["events"]) >= MAX_EVENTS:
            raise ValueError("add fixtures only after finding equivalent explanations")
        self._register(fixtures)
        self._record(dict(fixtures=deepcopy(fixtures)))

    def _survivors(self):
        for name, row in self._candidates.items():
            used = len(row["disagreements"])
            costs = [(p["after"], p["prior_faults"] + len(p["mismatches"]) + used) for p in row["fits"]]
            row["faults"] = min(loss for _, loss in costs)
            row["after"] = [i for i, loss in costs if loss <= self._limit]
            if row["after"]:
                yield name

    def _choose(self):
        live = {k: self._machines[k] for k in self._survivors()}
        self._plan = plan = dict(survivors=list(live), groups=[], support=[])
        if not live:
            plan["state"] = self._finding or "no_match"
            return
        menu = self._profile["inputs"]
        groups = plan["groups"] = mechanism_probes.groups(live, self._preparations)
        names = [g[0] for g in groups]
        left = [self._limit - self._candidates[k]["faults"] for k in names]
        if len(groups) > 1:
            trial = mechanism_probes.choose([live[k] for k in names], left, self._preparations, menu,
                                            self._budget - self._spent)
            if "state" in trial:
                plan.update(trial)
                return
            trial["purpose"] = "distinguish"
        else:
            # Demand a fresh, correctly predicted contrast with the original
            # table. At least one such source must be reliable under the bound.
            winner = names[0]
            plan["support"] = [r["source"] for r in self._history
                               if r["predictions"][winner] == r["outputs"] != r["original"]]
            if len(plan["support"]) > left[0]:
                plan["state"] = "isolated" if len(live) == 1 else "equivalent"
                if len(live) > 1:
                    plan["suggestion"] = mechanism_probes.suggestion(live, menu)
                return
            trial = mechanism_probes.contrast(live[winner], self._original, self._preparations, menu)
            if not trial:
                plan.update(state="limited", reason="No confirmation trial was found within the search limit.")
                return
            trial["purpose"] = "confirm"

        start = self._preparations[trial["preparation"]]["state"]
        trial["original"] = self._original.forecast(trial["inputs"], start)
        trial["predictions"] = {k: machine.forecast(trial["inputs"], start) for k, machine in live.items()}
        plan.update(state="waiting", next=trial)
        self._schedule(MAX_RUNS, MAX_EVENTS)

    def submit(self, request_id, outputs, *, source):
        request = self.request
        if not request or request["id"] != request_id:
            raise ValueError("no matching outstanding request")
        identification_inputs.validate_run(self._profile["inputs"], request["inputs"], outputs, source)
        if source in self._sources:
            raise ValueError("each trial must have a fresh source")
        self._sources.add(source)
        trial = dict(self._plan["next"], outputs=list(outputs), source=source)
        for name, forecast in trial["predictions"].items():
            if outputs != forecast:
                self._candidates[name]["disagreements"].append(source)
        self._steps += len(outputs)
        self._spent += trial["cost"]
        self._history.append(trial)
        self._record(dict(request=request_id, outputs=trial["outputs"], source=source))
        trial["remaining"] = self._plan["survivors"]

    def report(self):
        return deepcopy(dict(question=self._profile["question"], inputs=self._profile["inputs"],
                             budget=self._budget, spent=self._spent, remaining=self._budget - self._spent,
                             max_faults=self._limit, preparations=self._preparations, prefix_costs=self._cuts,
                             tested=self._tested, candidates=list(self._candidates.values()), history=self._history,
                             journal_sha256=_digest(self._log), **self._plan))


def replay(log):
    fields = {"format", "baseline", "runs", "max_faults", "budget", "fixtures", "events"}
    if (not isinstance(log, dict) or set(log) != fields or log["format"] != FORMAT
            or not isinstance(log["events"], list) or len(log["events"]) > MAX_EVENTS):
        raise ValueError("invalid explanation journal")
    study = Session(log["baseline"], log["runs"], max_faults=log["max_faults"],
                    budget=log["budget"], fixtures=log["fixtures"])
    for event in log["events"]:
        if isinstance(event, dict) and set(event) == {"increase"}:
            study.extend(event["increase"])
        elif isinstance(event, dict) and set(event) == {"fixtures"}:
            study.add_fixtures(event["fixtures"])
        elif isinstance(event, dict) and set(event) == {"request", "outputs", "source"}:
            study.submit(event["request"], event["outputs"], source=event["source"])
        else:
            raise ValueError("invalid explanation event")
    return study
