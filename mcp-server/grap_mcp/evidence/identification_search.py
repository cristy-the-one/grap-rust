"""Identify a Mealy machine by separating reset histories with measured continuations."""

from heapq import heappop, heappush
from itertools import combinations, product

from .identification_inputs import MAX_LENGTH


MAX_WORK = 250_000


class _Limit(Exception):
    pass


def predict(rows, inputs, state=0):
    outputs = []
    for key in inputs:
        edge = rows[state][key]
        outputs.append(edge["output"])
        state = edge["to"]
    return outputs


class Search:
    """One evidence prefix. Only the mutually distinguished histories persist across rounds."""

    def __init__(self, profile, samples, access, bound):
        self.menu = profile["inputs"]
        self.reset = profile["reset_cost"]
        self.samples, self.access, self.bound = samples, access, bound
        self.work = 0
        self._pairs = {}

    def _charge(self):
        self.work += 1
        if self.work > MAX_WORK:
            raise _Limit

    def _distinguish(self, a, b, *, charge=True):
        """Least costly measured distinction. Only equal-output paths need extending."""
        if a == b:
            return None
        if (a, b) not in self._pairs:
            queue = [(0, 0, ())]
            best = None
            while queue:
                spent, length, prefix = heappop(queue)
                if best and spent >= best[0]:
                    break
                for key in self.menu:
                    if charge:
                        self._charge()
                    word = (*prefix, key)
                    left, right = self.samples.get(a + word), self.samples.get(b + word)
                    if left and right:
                        option = spent + self.menu[key]["cost"], length + 1, word
                        if left[0] != right[0]:
                            if best is None or option < best:
                                best = option
                        else:
                            heappush(queue, option)
            self._pairs[a, b] = self._pairs[b, a] = best[2] if best else None
        return self._pairs[a, b]

    def _witness(self, i, j):
        a, b = self.access[i], self.access[j]
        # A stopped search still owes the evidence for its existing lower bound.
        # Extraction is bounded separately by the recorded tree and 36 pairs.
        word = self._distinguish(a, b, charge=False)
        left, right = self.samples[a + word], self.samples[b + word]
        return dict(states=[i, j], suffix=list(word), outputs=[left[0], right[0]], sources=[left[1], right[1]])

    def _trial(self, options, purpose, rows=None):
        def price(word):
            return self.reset + sum(self.menu[k]["cost"] for k in word)

        valid = (w for w in options if len(w) <= MAX_LENGTH)
        word = min(valid, key=lambda w: (price(w), len(w), w), default=None)
        if not word:
            return dict(state="limited", reason="No remaining trial fits the run length limit.")
        trial = dict(purpose=purpose, inputs=list(word), cost=price(word), **options[word])
        if rows:
            trial["forecast"] = predict(rows, word)
        return dict(state="waiting", next=trial)

    def _close(self):
        """Resolve the destination of every one-step extension of a representative."""
        while len(self.access) <= self.bound:
            missing, splits, rows = {}, {}, [{} for _ in self.access]
            for (state, prefix), key in product(enumerate(self.access), self.menu):
                word = (*prefix, key)
                if word not in self.samples:
                    missing[word] = {}
                    continue
                if word in self.access:
                    matches = [self.access.index(word)]
                else:
                    matches = [i for i, other in enumerate(self.access) if not self._distinguish(word, other)]
                if not matches:
                    # Every earlier state has a measured separating suffix.
                    self.access.append(word)
                    break
                if len(matches) == 1:
                    rows[state][key] = dict(output=self.samples[word][0], to=matches[0])
                for i, j in combinations(matches, 2):
                    pair = self._witness(i, j)
                    splits[word + tuple(pair["suffix"])] = dict(alternatives=pair["states"], suffix=pair["suffix"],
                                                               predictions=pair["outputs"])
            else:
                if missing:
                    return None, self._trial(missing, "transition")
                if splits:
                    return None, self._trial(splits, "separate")
                return rows, None
        return None, dict(state="bound_exceeded", reason="The measurements distinguish more states than allowed.")

    def _replay(self, rows):
        """Find a missing comparison along a recorded history that refutes this merge."""
        reached = {(): 0}
        for word in sorted(self.samples, key=lambda w: (len(w), w)):
            edge = rows[reached[word[:-1]]][word[-1]]
            reached[word] = edge["to"]
            actual, source = self.samples[word]
            if actual != edge["output"]:
                # Replace successively longer prefixes by their representatives. If
                # every such run were known, two adjacent replacements would already
                # witness an impossible merge in _close.
                options = {}
                for pos in range(1, len(word)):
                    trial = self.access[reached[word[:pos]]] + word[pos:]
                    if trial not in self.samples:
                        options[trial] = dict(counterexample=list(word), counterexample_source=source)
                return None, self._trial(options, "refine", rows)
        return reached, None

    def _cover(self, rows, reached, pairs):
        """Test one extra layer beyond the furthest possible unseen state."""
        n = len(rows)
        suffixes = [set() for _ in rows]
        for pair in pairs:
            for i in pair["states"]:
                suffixes[i].add(tuple(pair["suffix"]))
        # A longer measurement also checks its prefixes.
        tails = [sorted(s for s in group if not any(t != s and t[:len(s)] == s for t in group)) or [()]
                 for group in suffixes]
        layer = set(self.access)
        visited = set(layer)
        for limit in range(n, self.bound + 1):
            trials, following = {}, set()
            for word in sorted(layer):
                for key in self.menu:
                    self._charge()
                    target = rows[reached[word]][key]["to"]
                    nxt = (*word, key)
                    if nxt in visited:
                        continue
                    following.add(nxt)
                    for suffix in tails[target]:
                        self._charge()
                        probe = nxt + suffix
                        if probe not in self.samples:
                            trials[probe] = dict(test_bound=limit)
            if trials:
                result = self._trial(trials, "challenge", rows)
                if limit > n:
                    result["verified_through"] = limit - 1
                return result
            visited.update(following)
            layer = following
        return dict(state="identified", verified_through=self.bound, model=rows,
                    reason="Every behavior within the declared state bound agrees on these inputs.")

    def plan(self):
        try:
            rows, stop = self._close()
            if stop:
                return stop
            reached, stop = self._replay(rows)
            if stop:
                return stop
            return self._cover(rows, reached, self.witnesses())
        except _Limit:
            return dict(state="limited", reason="The identification search reached its work limit.")

    def witnesses(self):
        return [self._witness(i, j) for i, j in combinations(range(len(self.access)), 2)]
