"""An active, reset-based identification session with measured state distinctions."""

from copy import deepcopy

from . import identification_inputs, identification_proof, identification_search, recordings
from . import reset_analysis, reset_evidence, reset_sequences
from .identification_inputs import MAX_STATES, MAX_STEPS
from .identification_search import predict as predict
from .investigation import _digest, _money


FORMAT = "grap-identification-v1"
MAX_RUNS = 256
MAX_EVENTS = 2 * MAX_RUNS


class Session:
    def __init__(self, profile, initial=(), *, budget, reserved_sources=()):
        self._profile = deepcopy(profile)
        identification_inputs.validate(self._profile)
        self._log = dict(format=FORMAT, profile=self._profile, initial=deepcopy(list(initial)),
                         budget=_money(budget), events=[])
        self._bound, self._budget = profile.get("max_states"), budget
        self._samples, self._sources, self._history = {}, set(), []
        # A follow-up study may inherit acquisition IDs without their answers.
        for source in reserved_sources:
            identification_inputs.validate_source(source)
            if source in self._sources or len(self._sources) >= MAX_STEPS + MAX_RUNS:
                raise ValueError("duplicate or excessive reserved sources")
            self._sources.add(source)
        if self._sources:
            self._log["reserved_sources"] = sorted(self._sources)
        self._evidence, self._free, self._probes = None, None, {}
        if self._bound is None:
            self._free = reset_sequences.FreeRuns(self._profile)
        elif (limit := identification_inputs.fault_limit(profile)) is not None:
            self._evidence = reset_evidence.Evidence(limit)
            self._samples = self._evidence.samples
        self._access, self._conflict = [()], None
        self._spent = self._steps = 0
        for row in self._log["initial"]:
            if not isinstance(row, dict) or set(row) != {"inputs", "outputs", "source"}:
                raise ValueError("each reset run needs inputs, outputs and source")
            self._observe(**row)
        self._digest = _digest(self._log)
        self._choose()

    def _observe(self, inputs, outputs, source):
        identification_inputs.validate_run(self._profile["inputs"], inputs, outputs, source)
        if source in self._sources:
            raise ValueError("each run needs a fresh source")
        if self._steps + len(inputs) > MAX_STEPS:
            raise ValueError("too many recorded steps")
        self._sources.add(source)
        self._steps += len(inputs)
        if recorder := self._free or self._evidence:
            recorder.add(inputs, outputs, source)
            return
        word = ()
        for key, value in zip(inputs, outputs, strict=True):
            word += (key,)
            previous, origin = self._samples.setdefault(word, (value, source))
            if previous != value and not self._conflict:
                self._conflict = dict(inputs=list(word), outputs=[previous, value], sources=[origin, source])

    def _learn(self):
        if self._evidence and (conflict := self._evidence.conflict()):
            return dict(state="conflict", conflict=conflict,
                        reason="No removal within the fault allowance reconciles the complete runs.")
        if self._conflict:
            return dict(state="conflict", conflict=self._conflict,
                        reason="The same input history from reset produced different outputs.")
        search = identification_search.Search(self._profile, self._samples, self._access, self._bound)
        plan = search.plan()
        plan.update(access=[list(p) for p in self._access], lower_bound=len(self._access),
                    distinctions=search.witnesses())
        if self._evidence:
            self._audit(plan)
        return plan

    def _choose(self):
        self._plan = plan = self._free.plan() if self._free else self._learn()
        if "max_faults" in self._profile:
            plan["max_faults"] = self._profile["max_faults"]
        if plan["state"] == "identified":
            plan["verification"] = identification_proof.verify(self.certificate())
        if plan["state"] != "waiting":
            return
        trial = plan["next"]
        if (len(self._history) >= MAX_RUNS or len(self._log["events"]) >= MAX_EVENTS
                or self._steps + len(trial["inputs"]) > MAX_STEPS):
            plan.update(state="limited", reason="Run, recording or journal limit reached.")
        elif trial["cost"] > self._budget - self._spent:
            plan.update(state="budget", reason="The next complete reset run exceeds the remaining budget.")
        else:
            trial["id"] = _digest([self._digest, trial])

    def _audit(self, plan):
        if rows := plan.get("model"):
            rejected = [r["source"] for r in (*self._log["initial"], *self._history)
                        if predict(rows, r["inputs"]) != r["outputs"]]
            if len(rejected) > self._evidence.limit:
                # All bounded candidates agree on the corroborated prefixes. The
                # remaining raw readings can still disprove that entire class.
                plan.pop("model")
                plan.pop("verified_through")
                plan.update(state="bound_exceeded", incompatible_sources=rejected,
                            reason="The only behavior within the bound disagrees with too many runs.")
            else:
                plan["excluded_sources"] = rejected
        if "resets" not in self._profile:
            return
        plan["resets"] = reset_analysis.findings(self._profile, self._evidence, plan.get("model"))
        if plan["state"] == "waiting":
            trial = reset_analysis.probe(self._profile, self._evidence, plan, self._probes, self._budget - self._spent)
            plan["next"] = dict(trial, previous_runs=self._evidence.attempts(trial["inputs"]))

    @property
    def request(self):
        if self._plan["state"] == "waiting":
            trial = self._plan["next"]
            inputs = list(trial["inputs"])
            return dict(id=trial["id"], inputs=inputs, steps=identification_inputs.steps(self._profile["inputs"], inputs),
                        cost=trial["cost"])

    def _record(self, event):
        self._log["events"].append(event)
        self._digest = _digest([self._digest, event])
        self._choose()

    def submit(self, request_id, outputs, *, source):
        request = self.request
        if not request or request["id"] != request_id:
            raise ValueError("no matching outstanding request")
        outputs = deepcopy(outputs)
        self._observe(request["inputs"], outputs, source)
        trial = dict(self._plan["next"], outputs=outputs, source=source)
        if "forecast" in trial:
            for i, (pred, actual) in enumerate(zip(trial["forecast"], outputs, strict=True), 1):
                if pred != actual:
                    trial["mismatch"] = dict(step=i, predicted=pred, observed=actual)
                    break
        self._history.append(trial)
        self._spent += trial["cost"]
        self._record(dict(request=request_id, outputs=outputs, source=source))

    def extend(self, amount):
        if self._plan["state"] != "budget" or not _money(amount):
            raise ValueError("add a positive amount at a budget stop")
        self._budget = _money(self._budget + amount)
        self._record(dict(increase=amount))

    def raise_bound(self, bound):
        if self._free:
            raise ValueError("the unknown-start study has no state bound")
        recordings._integer(bound, self._bound + 1, MAX_STATES, "new state bound")
        if self._plan["state"] not in ("bound_exceeded", "identified") or len(self._log["events"]) >= MAX_EVENTS:
            raise ValueError("raise the bound only after identification or a disproved bound")
        self._bound = bound
        self._record(dict(max_states=bound))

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

    def report(self):
        return deepcopy(dict(question=self._profile["question"], inputs=self._profile["inputs"],
                             budget=self._budget, spent=self._spent, remaining=self._budget - self._spent,
                             max_states=self._bound, history=self._history,
                             prefixes=len(self._free.prefixes if self._free else self._samples),
                             journal_sha256=_digest(self._log), **self._plan))

    def journal(self):
        return deepcopy(self._log)

    def certificate(self):
        if self._plan["state"] != "identified":
            raise ValueError("the identification is incomplete")
        runs = [*self._log["initial"], *({k: r[k] for k in ("inputs", "outputs", "source")} for r in self._history)]
        proof = dict(format=identification_proof.FORMAT, profile=dict(self._profile, max_states=self._bound),
                     runs=runs, **{k: self._plan[k] for k in ("access", "model", "distinctions")})
        if self._evidence:
            kind = identification_proof.RESET_FORMAT if "resets" in self._profile else identification_proof.FAULT_FORMAT
            proof.update(format=kind, excluded_sources=self._plan["excluded_sources"])
        return deepcopy(proof)


def replay(log):
    fields = {"format", "profile", "initial", "budget", "events"}
    if (not isinstance(log, dict) or set(log) - {"reserved_sources"} != fields
            or not isinstance(log.get("reserved_sources", []), list)
            or log["format"] != FORMAT or not isinstance(log["initial"], list)
            or not isinstance(log["events"], list) or len(log["events"]) > MAX_EVENTS):
        raise ValueError("invalid identification journal")
    session = Session(log["profile"], log["initial"], budget=log["budget"],
                      reserved_sources=log.get("reserved_sources", ()))
    for event in log["events"]:
        if isinstance(event, dict) and set(event) == {"increase"}:
            session.extend(event["increase"])
        elif isinstance(event, dict) and set(event) == {"max_states"}:
            session.raise_bound(event["max_states"])
        elif isinstance(event, dict) and set(event) == {"request", "outputs", "source"}:
            session.submit(event["request"], event["outputs"], source=event["source"])
        else:
            raise ValueError("invalid identification event")
    return session
