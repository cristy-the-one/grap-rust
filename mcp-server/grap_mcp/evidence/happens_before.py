"""Partial order from worker-local sequence numbers and one-shot handoffs.

A deterministic topological traversal lets us visit dependencies first. Only
reachability, never that traversal's tie-breaker, establishes an ordering.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from heapq import heapify, heappop, heappush


def index_events(events, schema, lost):
    nodes, tokens = {}, {"release": {}, "acquire": {}}
    counts = Counter()
    for i, event in enumerate(events, 1):
        if not isinstance(event, dict) or type(event.get("event")) is not str:
            raise ValueError(f"invalid causal event at position {i}")
        name = event["event"]
        if name not in schema or set(event) != {"event", "seq", "worker", *schema[name]}:
            raise ValueError(f"unexpected causal event or fields at position {i}")
        for field in ("worker", *schema[name]):
            if not isinstance(event[field], str) or not event[field].strip():
                raise ValueError(f"invalid {field} at position {i}")
        worker, seq = event["worker"], event["seq"]
        if type(seq) is not int or not 1 <= seq < 2**63 or (worker, seq) in nodes:
            raise ValueError(f"invalid or duplicate local sequence at position {i}")
        key = worker, seq
        nodes[key] = event
        counts[worker] += 1
        if name in tokens:
            token = event["token"]
            if token in tokens[name]:
                raise ValueError(f"duplicate {name} for token {token}")
            tokens[name][token] = key
    # Positive unique sequence numbers bounded by the count must be contiguous.
    if not lost and any(seq > counts[worker] for worker, seq in nodes):
        raise ValueError("gap in worker sequence without declared loss")
    return nodes, tokens["release"], tokens["acquire"]


class HappensBefore:
    """Sparse vector clocks with a provenance pointer for each imported bound."""

    def __init__(self, nodes, releases, acquires):
        self.nodes = nodes
        self.transfers = {acquires[t]: releases[t] for t in releases.keys() & acquires.keys()}
        self.order = []
        self._clock = {}
        # Program edges are implicit. At most one extra edge enters each acquire.
        outgoing = defaultdict(list)
        degree = {key: int(key[1] > 1) for key in nodes}
        for target, source in self.transfers.items():
            outgoing[source].append(target)
            degree[target] += 1
        ready = [key for key, n in degree.items() if not n]
        heapify(ready)
        while ready:
            key = heappop(ready)
            self.order.append(key)
            worker, seq = key
            # Consecutive events share a snapshot until a handoff changes it.
            clock = self._clock.get((worker, seq - 1), {})
            if key in self.transfers:
                source = self.transfers[key]
                clock = clock.copy()
                for other, (bound, _) in self._clock[source].items():
                    if other != worker and bound > clock.get(other, (0,))[0]:
                        clock[other] = bound, key
                other, bound = source
                if other != worker and bound > clock.get(other, (0,))[0]:
                    clock[other] = bound, key
            self._clock[key] = clock
            following = worker, seq + 1
            targets = outgoing.pop(key, [])
            if following in nodes:
                targets.append(following)
            for target in targets:
                degree[target] -= 1
                if degree[target] == 0:
                    heappush(ready, target)
        if len(self.order) != len(nodes):
            raise ValueError("cycle in worker order and synchronization edges")

    def before(self, a, b):
        if a[0] == b[0]:
            return a[1] < b[1]
        return a[1] <= self._clock[b].get(a[0], (0,))[0]

    def _path(self, a, b):
        """Reconstruct just the transfers needed for a < b, collapsing local steps."""
        backwards = []
        while a[0] != b[0]:
            _, acquire = self._clock[b][a[0]]
            if acquire != b:
                backwards.append((acquire, b, "program"))
            release = self.transfers[acquire]
            backwards.append((release, acquire, "handoff"))
            b = release
        if a != b:
            backwards.append((a, b, "program"))
        return reversed(backwards)

    def witness(self, state, message, keys, pairs):
        """Use zero-based indices into the witness event list for compact edges."""
        positions, edges = {}, []

        def index(key):
            return positions.setdefault(key, len(positions))

        for a, b in pairs:
            if self.before(b, a):
                a, b = b, a
            path = self._path(a, b) if self.before(a, b) else [(a, b, "unlinked")]
            for source, target, kind in path:
                edges.append({"from": index(source), "to": index(target), "kind": kind})
        for key in keys:
            index(key)
        return dict(state=state, message=message, events=[self.nodes[k] for k in positions], edges=edges)
