"""Check deterministic timed requirements against each other, independent of any controller."""

from collections import defaultdict
from heapq import heappop, heappush
from itertools import combinations

from .state_product import MAX_STATES, MAX_US


def _index(model):
    edges = defaultdict(dict)
    for row in model["transitions"]:
        edges[row["from"]][row["event"], row.get("after_us", 0)] = row
    return edges


def _witness(keys, parents, pair, now, event, delay, rows):
    path = [dict(event=event, after_us=delay, us=now)]
    while parents[pair] is not None:
        pair, step = parents[pair]
        path.append(step)
    claims = [dict(law=k, state=r["from"], expect=r["expect"]) for k, r in zip(keys, rows)]
    return dict(history=path[::-1], claims=claims)


def check(tables, *, budget=MAX_STATES):
    """Check all common timed prefixes, including cycles beyond the test depths.

    A pair of states reached earlier admits every continuation of a later
    visit. All delays are nonnegative, so the first visit removed from the
    priority queue is enough, even with zero-time cycles. Missing inputs
    impose no obligations. A disagreement has a concrete two-law witness.
    """
    edges = {k: _index(table) for k, table in tables.items()}
    result = dict(laws=sorted(tables), pairs=0, states=0, transitions=0, overflows=0, budget=budget)
    for a, b in combinations(sorted(tables), 2):
        result["pairs"] += 1
        start = tables[a]["initial"], tables[b]["initial"]
        pending = [(0, start)]
        times, parents = {start: 0}, {start: None}
        while pending:
            now, pair = heappop(pending)
            if times[pair] != now:
                continue
            if result["states"] >= budget:
                return dict(result, state="incomplete", reason="The comparison reached its state limit.")
            result["states"] += 1
            left, right = edges[a][pair[0]], edges[b][pair[1]]
            for event, delay in sorted(left.keys() & right.keys()):
                at = now + delay
                if at > MAX_US:
                    result["overflows"] += 1
                    continue
                result["transitions"] += 1
                x, y = left[event, delay], right[event, delay]
                if x["expect"] != y["expect"]:
                    witness = _witness((a, b), parents, pair, at, event, delay, (x, y))
                    return dict(result, state="contradiction", witness=witness,
                                reason=f'{a} requires {x["expect"]} and {b} requires {y["expect"]} '
                                       f'for the same history ending in {event} at {at} us.')
                child = x["to"], y["to"]
                if at < times.get(child, MAX_US + 1):
                    times[child] = at
                    parents[child] = pair, dict(event=event, after_us=delay, us=at, expect=x["expect"])
                    heappush(pending, (at, child))
    return dict(result, state="consistent", reason="The library tables agree on all shared timed histories.")


def explain_failure(agreement, data):
    """A search result alone cannot establish that the requirements disagree."""
    if agreement["state"] != "consistent":
        return agreement["state"], agreement["reason"]
    if data["state"] == "no_fit":
        return "model_gap", ("The tables agree, but no controller in the supported grammar fits the examples.")
    return "no_design", ("The tables agree. No design passed all checks within the current search limits.")
