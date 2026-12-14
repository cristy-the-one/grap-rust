"""Choose a minimax question over integer cutoffs without enumerating their values."""

from collections import defaultdict
from math import prod

from . import timed
from .adequacy_search import MAX_CELLS
from .induction_search import earliest_cutoffs
from .state_inference import _INITIAL, _advance, _read
from .state_product import MAX_US


def ranges(doc, models):
    """Keep the certified program fixed except for independently movable cutoffs."""
    code = doc["controller"]
    if code["family"] == "timed":
        return timed.ranges(doc, models)
    minimum = earliest_cutoffs(code, models, doc["invariants"])
    return {e: [minimum.get(e, out["cutoff"]), out["cutoff"]]
            for e, out in code["outputs"].items() if out["kind"] == "threshold" and out["low"] != out["high"]}


def size(bounds):
    return prod(hi - lo + 1 for lo, hi in bounds.values())


def lower_bound(bounds):
    """Each binary answer can constrain only one independent coordinate."""
    return sum((hi - lo).bit_length() for lo, hi in bounds.values())


def narrow(bounds, question, output):
    if output == "exclude":
        return bounds
    for option in question["choices"]:
        if output == option["value"]:
            return {**bounds, question["event"]: option["range_us"]}
    return None


def _intervals(first, last, blocked):
    """Split only at excluded ages, even when the clock spans all of u64."""
    for stop in sorted(a for a in blocked if first <= a <= last):
        if first < stop:
            yield first, stop - 1
        first = stop + 1
    if first <= last:
        yield first, last


def _pivot(lo, hi, intervals):
    """The best age in a contiguous interval is the median clamped to it."""
    middle = (lo + hi - 1) // 2
    possible = (max(first, min(last, middle)) for first, last in intervals)
    return min(possible, key=lambda a: (max(a - lo + 1, hi - a), a), default=None)


def _coverage(bounds, available):
    """An observable age a distinguishes cutoffs a and a+1, on any valid prefix."""
    classes, gaps = 1, {}
    for event, (lo, hi) in bounds.items():
        start, splits = lo, 0
        for first, last in sorted(available.get(event, ())):
            if first > start:
                gaps.setdefault(event, [start, start + 1])
            splits += max(0, last + 1 - max(first, start))
            start = max(start, last + 1)
        if start < hi:
            gaps.setdefault(event, [start, start + 1])
        classes *= splits + 1
    return dict(response_classes=classes, indistinguishable=gaps)


def _forbidden(excluded):
    cuts = defaultdict(set)
    for cut in excluded:
        prefix = tuple(zip(cut["events"][:-1], cut["delays"][:-1]))
        cuts[prefix, cut["events"][-1]].add(cut["delays"][-1])
    return cuts


def search(models, plan, bounds, excluded, depth, labels, *, budget=MAX_CELLS):
    """Interpolate delays of events enabled after a known, permitted prefix.

    The stored time and all earlier outputs are identical for the entire box of
    cutoffs. The final output divides just one axis, at the age before its update.
    """
    total = size(bounds)
    result = dict(ranges=bounds, remaining=total, minimum_questions=lower_bound(bounds), cells=0)
    if total == 1:
        return dict(result, state="resolved", response_classes=1, indistinguishable={},
                    reason="One cutoff assignment remains for this controller.")
    cuts = _forbidden(excluded)
    available = defaultdict(set)
    edges = defaultdict(list)
    for key, model in models.items():
        for row in model["transitions"]:
            edges[key, row["from"]].append((row["event"], row.get("after_us", 0), (key, row["to"])))
    initial = _INITIAL[plan["family"]]
    stack = [((), [], [(k, m["initial"]) for k, m in models.items()], initial, 0)]
    best = None
    while stack:
        prefix, history, states, stored, now = stack.pop()
        enabled = defaultdict(lambda: defaultdict(list))
        for state in states:
            for event, delay, target in edges[state]:
                result["cells"] += 1
                if result["cells"] > budget:
                    return dict(result, state="incomplete", reason="Deadline search exceeded its prefix budget.")
                enabled[event][delay].append(target)
        for event, delays in enabled.items():
            cut = cuts.get((prefix, event), set())
            if None in cut:
                continue
            if len(history) + 1 < depth:
                for delta, successors in delays.items():
                    when = now + delta
                    if when > MAX_US or delta in cut:
                        continue
                    step = dict(event=event, after_us=delta, us=when, expect=_read(plan, stored, event, when))
                    updated = _advance(initial, stored, plan["actions"][event], when)
                    stack.append(((*prefix, (event, delta)), [*history, step], successors, updated, when))

            if stored is None or event not in bounds:
                continue
            lo, hi = bounds[event]
            age = now - stored
            forbidden = {age + d for d in (*cut, *delays)}
            intervals = list(_intervals(max(lo, age), min(hi - 1, MAX_US - stored), forbidden))
            available[event].update(intervals)
            pivot = _pivot(lo, hi, intervals)
            if pivot is None:
                continue
            width = hi - lo + 1
            worst = max(pivot - lo + 1, hi - pivot) * (total // width)
            score = (worst, -width, len(history), stored + pivot, event, prefix)
            if best is not None and best[0] <= score:
                continue
            delta = pivot - age
            choices = []
            for side, start, end in (("low", pivot + 1, hi), ("high", lo, pivot)):
                value = plan["outputs"][event][side]
                choices.append(dict(value=value, label=labels.get(str(value)), range_us=[start, end],
                                    remaining=(end - start + 1) * (total // width)))
            gap = dict(kind="timing", step=len(history) + 1, event=event, after_us=delta, declared_us=sorted(delays))
            best = score, dict(history=history, event=event, us=stored + pivot, after_us=delta, age_us=pivot,
                               stored_us=stored, choices=choices, worst_case=worst, gap=gap)
    result.update(_coverage(bounds, available))
    if best is None:
        return dict(result, state="unresolved", reason="No permitted split at a declared event within this depth.")
    return dict(result, state="asking", question=best[1])
