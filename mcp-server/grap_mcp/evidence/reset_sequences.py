"""Look for a reset counterexample even when the initial state is uncontrollable."""

from collections import Counter, defaultdict
from itertools import product


def _trials(profile):
    """Repeat an identical readout in the same run with an intervening preparation."""
    menu, settings = profile["inputs"], profile["resets"]
    keys = [k for k in menu if k not in settings["test"]]
    words = [w for n in range(1, settings["depth"] + 1) for w in product(keys, repeat=n)]
    for key in settings["test"]:
        for suffix in words:
            for between in [(), *words]:
                trial = (key, *suffix, *between, key, *suffix)
                cost = profile["reset_cost"] + sum(menu[k]["cost"] for k in trial)
                yield cost, trial, key, between, suffix


class FreeRuns:
    """No prefix from the beginning of a recording is assumed reproducible."""

    def __init__(self, profile):
        settings = profile["resets"]
        self.limit, self.depth = settings["max_faults"], settings["depth"]
        self.menu = profile["inputs"]
        self._options = sorted(_trials(profile))
        self._seen = Counter()
        self._readings = {key: defaultdict(dict) for key in settings["test"]}
        self.prefixes = set()

    def add(self, inputs, outputs, source):
        self._seen[tuple(inputs)] += 1
        restart = None
        for i, key in enumerate(inputs):
            self.prefixes.add(tuple(inputs[:i + 1]))
            if key in self._readings:
                restart, start = key, i + 1
            elif restart is not None and i - start < self.depth:
                suffix = tuple(inputs[start:i + 1])
                sources = self._readings[restart][suffix].setdefault(outputs[i], {})
                # Repeated occurrences in one acquisition can never outvote a faulty source.
                sources.setdefault(source, i + 1)

    def _effect(self, readings):
        def price(word):
            return sum(self.menu[k]["cost"] for k in word), len(word), word

        for suffix in sorted(readings, key=price):
            arms = []
            for value, sources in readings[suffix].items():
                if len(sources) > self.limit:
                    ids = list(sources)[:self.limit + 1]
                    arms.append(dict(output=value, sources=ids, steps=[sources[s] for s in ids]))
                if len(arms) == 2:
                    return dict(effect="retains", witness=dict(suffix=list(suffix), arms=arms))
        return dict(effect="unresolved")

    def plan(self):
        results = {key: self._effect(readings) for key, readings in self._readings.items()}
        remaining = {k for k, item in results.items() if "witness" not in item}
        if not remaining:
            return dict(resets=results, state="retention_detected",
                        reason="The same inputs after each tested restart gave different responses beyond the fault limit.")
        for cost, trial, key, between, suffix in self._options:
            attempts = self._seen[trial]
            if key in remaining and attempts < 2 * self.limit + 1:
                return dict(resets=results, state="waiting", next=dict(
                    purpose="reset_pair", cost=cost, inputs=list(trial), previous_runs=attempts,
                    restart=key, between=list(between), suffix=list(suffix)))
        return dict(resets=results, state="inconclusive",
                    reason="The tested sequences cannot establish whether every restart erases prior history.")
