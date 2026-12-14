"""Separate acquisition errors from reproducible behavior across in-band restarts."""


class Evidence:
    """Every acquisition has one vote per prefix. Dropping it drops the whole run."""

    def __init__(self, limit):
        self.limit = limit
        self.samples, self.support = {}, {}
        self._votes, self._disputes = {}, {}

    def add(self, inputs, outputs, source):
        word = transcript = ()
        for key, value in zip(inputs, outputs, strict=True):
            word += (key,)
            transcript += (value,)
            groups = self._votes.setdefault(word, {})
            sources = groups.setdefault(transcript, [])
            sources.append(source)
            if len(groups) > 1:
                self._disputes[word] = groups
            # Any complete transcript with more supporters than possible faulty
            # runs has at least one truthful supporter, including at every prefix.
            if len(sources) == self.limit + 1:
                self.samples[word] = value, sources[0]
                self.support[word] = sources

    def attempts(self, inputs):
        return sum(map(len, self._votes.get(tuple(inputs), {}).values()))

    def conflict(self):
        """Can removing at most f sources resolve every disputed transcript?

        An incompatible pair requires removing at least one endpoint. With
        f <= 3 at most 15 branches are visited, even for long recordings.
        """
        conflicts = []

        def consistent(ignored):
            for word, groups in self._disputes.items():
                first = None
                for outputs, sources in groups.items():
                    source = next((s for s in sources if s not in ignored), None)
                    if source is None:
                        continue
                    if first is None:
                        first = outputs, source
                        continue
                    other, origin = first
                    end = next(i for i, (a, b) in enumerate(zip(other, outputs, strict=True)) if a != b)
                    pair = dict(inputs=list(word[:end + 1]), outputs=[other[end], outputs[end]], sources=[origin, source])
                    if pair not in conflicts:
                        conflicts.append(pair)
                    return len(ignored) < self.limit and (
                        consistent(ignored | {origin}) or consistent(ignored | {source}))
            return True

        if not consistent(set()):
            return dict(conflicts[0], conflicts=conflicts, fault_limit=self.limit)
