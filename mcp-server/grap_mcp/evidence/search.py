"""Budgeted input exploration and reduction, independent of how a trial is run."""

from __future__ import annotations

from collections import Counter


def greedy_cover(detections, prefer):
    """Choose cases by marginal detection gain, with deterministic tie breaking."""
    remaining = set().union(*detections.values())
    while remaining:
        key = min(detections, key=lambda k: (-len(remaining & detections[k]), prefer(k)))
        remaining -= detections[key]
        yield key


def _matches(trial, check, signature):
    result = trial["checks"][check]
    return result["state"] == "violated" and result["signature"] == signature


class Search:
    """Reuse a trial when shrinking, but always request fresh confirmation."""

    def __init__(self, space, execute, budget, focus=()):
        self.space = space
        self.execute = execute
        self.budget = budget
        self.focus = focus
        self.trials = []
        self.cache = {}
        self.findings = {}
        self.exhausted = False

    def _trial(self, args, purpose, fresh=False):
        if not fresh and args in self.cache:
            return self.cache[args]
        if len(self.trials) >= self.budget:
            self.exhausted = True
            return None
        trial = self.execute(len(self.trials) + 1, args, purpose)
        self.trials.append(trial)
        if not fresh:
            self.cache[args] = trial
        return trial

    def _shrink(self, seed, check, signature):
        """Keep the same failing property and witness class after every actual execution."""
        current = seed
        while True:
            controls = []
            for reduced in dict.fromkeys(self.space.reductions(tuple(current["args"]))):
                candidate = self._trial(reduced, "reduce")
                if candidate is None:
                    return current, controls, False
                if _matches(candidate, check, signature):
                    current = candidate
                    break
                controls.append(candidate["id"])
            else:
                return current, controls, True

    def _investigate(self, trial):
        for check in sorted(trial["checks"], key=lambda k: k not in self.focus):
            result = trial["checks"][check]
            if result["state"] != "violated":
                continue
            signature = result["signature"]
            key = check, signature
            existing = self.findings.get(key)
            if existing and len(existing["args"]) <= len(trial["args"]):
                continue
            reduced, controls, complete = self._shrink(trial, check, signature)
            args = tuple(reduced["args"])
            # Different properties can share one confirmation of the same input.
            repeat = next((t for t in self.trials if t["purpose"] == "confirm" and tuple(t["args"]) == args), None)
            if repeat is None:
                repeat = self._trial(args, "confirm", fresh=True)
            status = "unconfirmed"
            if repeat is not None:
                same = (_matches(repeat, check, signature)
                        and repeat["checks"][check]["trigger"] == reduced["checks"][check]["trigger"])
                status = "confirmed" if same else "unstable"
            self.findings[key] = dict(check=check, signature=signature, seed=trial["id"], case=reduced["id"],
                                      args=list(args), controls=controls, reductions_complete=complete,
                                      confirmation=repeat["id"] if repeat else None, status=status)

    def explore(self):
        cursor = 0
        for args in self.space.candidates():
            if self._trial(args, "explore") is None:
                break
            # A reduction can reveal a different defect. Visit its verdict too.
            while cursor < len(self.trials):
                trial = self.trials[cursor]
                cursor += 1
                if trial["purpose"] == "confirm":
                    continue
                self._investigate(trial)
                if self.space.mode == "switches" and any(
                        c["state"] == "inconclusive" for c in trial["checks"].values()):
                    # Try to recover a missing path by varying one switch.
                    for alternative in self.space.reductions(tuple(trial["args"])):
                        if self._trial(alternative, "contrast") is None:
                            break
            if self.exhausted:
                break
        return self._summary()

    def regress(self, tests):
        """An old witness supplies only the input. Require fresh evidence from the current revision."""
        for args in dict.fromkeys(tuple(test["args"]) for test in tests):
            if self._trial(args, "regression") is None:
                break
            if self._trial(args, "repeat", fresh=True) is None:
                break
        return self._summary()

    def _summary(self):
        counts = Counter(c["state"] for t in self.trials for c in t["checks"].values())
        code = 1 if counts["violated"] else 2 if self.exhausted or set(counts) != {"observed"} else 0
        return dict(trials=self.trials, unique_inputs=len(self.cache), budget=self.budget,
                    budget_exhausted=self.exhausted, counts=dict(counts), exit_code=code,
                    counterexamples=list(self.findings.values()))
