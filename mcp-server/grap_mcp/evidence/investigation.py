"""A replayable, budgeted investigation. A measurement provider sees only the chosen inputs."""

from copy import deepcopy
from hashlib import sha256
import json

from . import decision_cases, decision_discovery, decision_plan, decisions
from . import experiment_boundaries, investigation_policy, invention


MAX_ROUNDS = 64
MAX_BUDGET = 10**12
FORMAT = "grap-investigation-v1"


def _digest(value):
    # Keep case order. It is an input to deterministic tie breaking.
    return sha256(json.dumps(value, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _money(amount):
    if type(amount) is not int or not 0 <= amount <= MAX_BUDGET:
        raise ValueError(f"budget must be an integer from 0 to {MAX_BUDGET}")
    return amount


class Session:
    def __init__(self, spec, initial=(), *, budget, invent=None):
        self._spec, self._rows = deepcopy(spec), deepcopy(list(initial))
        self._log = dict(format=FORMAT, spec=self._spec, initial=list(self._rows), budget=_money(budget), events=[])
        self._design = None
        if invent is not None:
            self._log["invent"] = deepcopy(invent)
            self._spec, self._design = invention.prepare(self._spec, self._log["invent"], self._rows)
            self._design["cases"] = {k: c for k, c in self._spec["cases"].items() if k not in spec["cases"]}
            experiment_boundaries.validate(spec, invent)
        self._budget, self._spent = budget, 0
        self._history, self._generations = [], []
        self._active = self._spec
        self._assess(decisions.analyze(self._active, self._rows))

    def _assess(self, assessment):
        if self._design:
            self._design.pop("boundaries", None)
        self._assessment = assessment
        self._original = None if self._generations else assessment
        if assessment["failed_cases"] or any(c["verdict"] == "failed" for c in assessment["checks"]):
            self._choice = dict(state="failed", reason="A measurement violates a stated expectation.")
            return
        if assessment["state"] == "conflict":
            if assessment["conflict"]["kind"] == "readings" or not self._spec.get("models"):
                self._choice = dict(state="conflict", reason="The readings disagree beyond the allowed uncertainty.")
                return
            # Revise the original specification only after all frozen forecasts fail.
            found = decision_discovery.search(self._spec, self._rows, [], decision_plan.MAX_WORK, plan=False)
            if not found.get("candidates"):
                reason = "The readings are inconsistent." if found["state"] == "inconsistent" else (
                    "No supported exception to the original models was found.")
                self._choice = dict(state=found["state"], reason=found.get("reason", reason))
                return
            proposals = [dict(id=c["id"], answers=c["answers"], rules=c["rules"]) for c in found["candidates"]]
            self._generations.append(dict(fit_count=len(self._rows), proposals=proposals))
            self._active = dict(self._spec, models={c["id"]: c["answers"] for c in proposals})
            self._assessment = decisions.analyze(self._active, self._rows)
        self._choose()

    def _choose(self):
        generation = self._generations[-1] if self._generations else None
        challenges = [step["reading"] for step in self._history
                      if step["generation"] == len(self._generations) and step["purpose"] == "challenge"]
        available = self._budget - self._spent
        invented = self._design["cases"] if self._design else ()
        self._choice, live = investigation_policy.next_step(self._active, self._assessment, generation, challenges,
                                                            available, invented)
        profile = self._log.get("invent", {})
        if self._choice["state"] == "resolved" and profile.get("boundaries"):
            self._design["boundaries"], self._choice = experiment_boundaries.plan(
                self._spec, profile, self._assessment, self._history, available)
        if self._choice["state"] in ("waiting", "budget") and (
                len(self._history) >= MAX_ROUNDS or len(self._log["initial"]) + len(self._history) >= decision_cases.MAX_SAMPLES
                or len(self._log["events"]) >= 2 * MAX_ROUNDS):
            self._choice = dict(state="limited", reason="Measurement or journal limit reached.")
            return
        if self._choice["state"] == "waiting":
            key = self._choice["case"]
            self._choice["forecast"] = {} if self._choice.get("direct_only") else investigation_policy.forecast(live, key)
            if self._design and "boundary" not in self._choice and key not in self._log["spec"]["cases"]:
                self._choice["invention"] = invention.describe(self._choice, self._active, self._rows,
                                                              self._log["spec"]["cases"])
            inputs = self._choice.pop("inputs", None) or self._spec["cases"][key]["inputs"]
            self._choice["request"] = dict(id=_digest([self._log, self._choice]), case=key,
                                           inputs=inputs, cost=self._choice["cost"])

    @property
    def request(self):
        return deepcopy(self._choice.get("request"))

    def submit(self, request_id, reading):
        """Refuse stale replies, reused sources and off-plan readings without charging them."""
        request = self.request
        if not request or request_id != request["id"]:
            raise ValueError("no matching outstanding request")
        row = deepcopy(reading)
        if not isinstance(row, dict) or row.get("case") != request["case"]:
            raise ValueError("reading is for a different case")
        decision_cases.validate_reading(row, self._active.get("uncertainty"))
        if any(r["source"] == row["source"] for r in self._log["initial"]) or any(
                h["reading"]["source"] == row["source"] for h in self._history):
            raise ValueError("use a fresh source for each experiment")
        rows, tested = self._rows, self._assessment
        if not self._choice.get("direct_only"):
            rows = [*self._rows, row]
            tested = decisions.analyze(self._active, rows)
        self._history.append(dict(self._choice, generation=len(self._generations), reading=row,
                                  state=tested["state"], survivors=tested["survivors"]))
        self._log["events"].append(dict(request=request_id, reading=row))
        self._rows = rows
        self._spent += request["cost"]
        self._assess(tested)

    def extend(self, amount):
        if self._choice["state"] != "budget" or not _money(amount):
            raise ValueError("add a positive amount at a budget stop")
        self._budget = _money(self._budget + amount)
        self._log["events"].append(dict(increase=amount))
        self._choose()

    def run(self, measure):
        """Stop at a conclusion, a resource limit or an unavailable reading."""
        while request := self.request:
            key = request["id"]
            reading = measure(request)
            if reading is None:
                break
            self.submit(key, reading)
        return self.report()

    def journal(self):
        return deepcopy(self._log)

    def catalog(self):
        """Return the question with feasible experimental cases for input-bound CSVs."""
        catalog = deepcopy(self._spec)
        for choice in (*self._history, self._choice):
            if choice.get("direct_only"):
                catalog["cases"][choice["case"]] = dict(inputs=deepcopy(choice["request"]["inputs"]), cost=choice["cost"])
        return catalog

    def report(self):
        if self._original is None:
            self._original = decisions.analyze(self._spec, self._rows)
        original = self._original
        return deepcopy(dict(question=self._spec["question"], budget=self._budget, spent=self._spent,
                             remaining=self._budget - self._spent, state=self._choice["state"], next=self._choice,
                             history=self._history, generations=self._generations, assessment=self._assessment,
                             original=dict(state=original["state"], conflict=original.get("conflict")),
                             journal_sha256=_digest(self._log), **({"invention": self._design} if self._design else {})))


def replay(log):
    """Reconstruct every choice from its evidence prefix, including explicit budget increases."""
    if (not isinstance(log, dict) or set(log) - {"invent"} != {"format", "spec", "initial", "budget", "events"}
            or "invent" in log and not isinstance(log["invent"], dict)
            or log["format"] != FORMAT or not isinstance(log["initial"], list)
            or not isinstance(log["events"], list) or len(log["events"]) > 2 * MAX_ROUNDS):
        raise ValueError("invalid investigation journal")
    session = Session(log["spec"], log["initial"], budget=log["budget"], invent=log.get("invent"))
    for event in log["events"]:
        if isinstance(event, dict) and set(event) == {"increase"}:
            session.extend(event["increase"])
        elif isinstance(event, dict) and set(event) == {"request", "reading"}:
            session.submit(event["request"], event["reading"])
        else:
            raise ValueError("invalid investigation event")
    return session
