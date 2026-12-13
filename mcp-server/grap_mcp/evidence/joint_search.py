"""Minimax questions over disjoint families of certified timed controllers."""

from bisect import bisect_right
from collections import defaultdict, deque

from . import adequacy_search as clocks
from . import timed
from .deadline_search import ranges, size
from .induction_models import with_cutoffs
from .state_inference import _INITIAL
from .state_product import MAX_US


def _family(rank, bounds):
    return dict(rank=rank, ranges=bounds, remaining=size(bounds))


def families(docs, models):
    """Count each program structure once, independently of its starting rank."""
    result, known = [], []
    for rank, doc in sorted(docs.items()):
        bounds = ranges(doc, models)
        structure = with_cutoffs(doc["controller"], dict.fromkeys(bounds, 0))
        if structure in known:
            if result[known.index(structure)]["ranges"] != bounds:
                raise ValueError("the same structure has inconsistent cutoff bounds")
            continue
        known.append(structure)
        result.append(_family(rank, bounds))
    return result


def endpoints(pool):
    """Latest first, then earliest if the family contains more than one assignment."""
    for family in pool:
        for i in ((1, 0) if family["remaining"] > 1 else (1,)):
            yield family["rank"], {event: pair[i] for event, pair in family["ranges"].items()}


def narrow(pool, question, output):
    if output == "exclude":
        return pool
    return next((o["structures"] for o in question["choices"] if o["value"] == output), [])


def max_responses(plans):
    """Upper bound on the number of different answers to any one event."""
    def possible(out):
        if out["kind"] == "states":
            return (v for row in out["values"] for v in row)
        if out["kind"] == "regions":
            return timed.values(out)
        return (v for k, v in out.items() if k in ("value", "absent", "low", "high"))

    return max(len({v for plan in plans for v in possible(plan["outputs"][event])})
               for event in plans[0]["outputs"])


def _split(plan, event, state, now, zone):
    """Locate the sole movable boundary between the two endpoint regions."""
    if plan["family"] != "timed":
        return event, state
    out = plan["outputs"][event]
    ref, cuts, _ = timed.segments(out, state)
    # The latest endpoint still reads the preceding region throughout this cell.
    index = bisect_right(cuts, -zone[ref][now])
    return timed.axis(event, timed.branch(out, state), index), ref


def _forms(pool, event, states, values, plans, now, zone):
    """In one clock region every response count is affine in the live ages.

    If the endpoint outputs differ, the high branch receives age - lo + 1
    choices. All other thresholds vary independently. Several controllers can
    share one reference clock or even reverse the polarity of their outputs.
    """
    base = defaultdict(int)
    terms = defaultdict(lambda: defaultdict(int))
    offset = 0
    for family in pool:
        n = family["remaining"]
        late, early = values[offset], values[offset + (n > 1)]
        if late == early:
            base[late] += n
        else:
            key, ref = _split(plans[offset], event, states[offset], now, zone)
            lo, hi = family["ranges"][key]
            weight = n // (hi - lo + 1)
            base[late] += hi * weight
            base[early] += (1 - lo) * weight
            slopes = terms[ref]
            slopes[late] -= weight
            slopes[early] += weight
        offset += 1 + (n > 1)
    return dict(base), {j: dict(v) for j, v in terms.items() if any(v.values())}


def _pin(zone, now, clock, age):
    return clocks._bound(clocks._bound(zone, now, clock, age), clock, now, -age)


def _optimize(base, terms, zone, now, total, best, charge):
    """Minimize the largest response count over an integer clock region.

    With one free age the maximum of the lines is convex. With several, split
    one age and propagate both bounds through the difference constraints. A
    partial search is never reported as an optimum.
    """
    floor = (total + len(base) - 1) // len(base)
    chosen = None
    pending = [zone]
    while pending and best > floor:
        region = pending.pop()
        charge()
        fixed, free = base.copy(), []
        for j, slopes in terms.items():
            lo, hi = -region[j][now], region[now][j]
            if lo != hi:
                free.append((hi - lo, j, lo, hi))
            else:
                for value, slope in slopes.items():
                    fixed[value] += slope * lo
        if not free:
            cost = max(fixed.values())
            if cost < best:
                best, chosen = cost, region
        elif len(free) == 1:
            _, j, lo, hi = free[0]

            def cost_at(age):
                return max(n + terms[j].get(value, 0) * age for value, n in fixed.items())

            while lo < hi:
                mid = (lo + hi) // 2
                if cost_at(mid) <= cost_at(mid + 1):
                    hi = mid
                else:
                    lo = mid + 1
            cost = cost_at(lo)
            if cost < best:
                best, chosen = cost, _pin(region, now, j, lo)
        else:
            # Even letting each response independently minimize every term
            # cannot beat an incumbent below this bound.
            lower = fixed.copy()
            for _, j, lo, hi in free:
                for value, slope in terms[j].items():
                    lower[value] += min(slope * lo, slope * hi)
            if max(lower.values()) >= best:
                continue
            _, j, lo, hi = min(free)
            mid = (lo + hi) // 2
            if mid < hi:
                pending.append(clocks._bound(region, j, now, -mid - 1))
            if lo < mid:
                pending.append(clocks._bound(region, now, j, mid - 1))
            pending.append(_pin(region, now, j, mid))
    return best, chosen


def _question(language, plans, pool, labels, selected, best):
    word, zone, states, values = selected
    steps, gap = clocks._witness(language, word, zone)
    probe = clocks._probe(plans, steps, values, gap)
    event = probe["event"]
    groups = defaultdict(list)
    offset = 0
    for family in pool:
        n = family["remaining"]
        late, early = values[offset], values[offset + (n > 1)]
        if late == early:
            groups[late].append(family)
        else:
            key, ref = _split(plans[offset], event, states[offset], len(word), zone)
            age = probe["us"] - (steps[ref - 1]["us"] if ref else 0)
            bounds = family["ranges"]
            lo, hi = bounds[key]
            if not lo <= age < hi:
                raise ValueError("endpoint disagreement outside the cutoff interval")
            for value, pair in ((late, [age + 1, hi]), (early, [lo, age])):
                groups[value].append(_family(family["rank"], {**bounds, key: pair}))
        offset += 1 + (n > 1)

    choices = [dict(value=v, label=labels.get(str(v)), structures=group,
                    remaining=sum(f["remaining"] for f in group)) for v, group in sorted(groups.items())]
    counts = [c["remaining"] for c in choices]
    if max(counts) != best or sum(counts) != sum(f["remaining"] for f in pool):
        raise ValueError("concrete replay did not reproduce the estimated split")
    return dict(history=probe["history"], event=event, us=probe["us"], after_us=probe["after_us"],
                gap=gap, choices=choices, worst_case=best, predicted=list(values))


class _Budget(Exception):
    pass


def search(laws, programs, pool, excluded, depth, labels, *, budget=clocks.MAX_CELLS):
    """Search all permitted first disagreements, including previously unmodeled events."""
    total = sum(f["remaining"] for f in pool)
    result = dict(remaining=total, structures=pool, cells=0, budget=budget)
    if not total:
        return dict(result, state="conflict", reason="No structure and cutoff assignment fits that output.")
    if total == 1:
        return dict(result, state="resolved", reason="One program remains in this search.")

    def charge():
        if result["cells"] >= budget:
            raise _Budget
        result["cells"] += 1

    plans = [with_cutoffs(programs[rank], cutoffs) for rank, cutoffs in endpoints(pool)]
    language = clocks._language(laws)
    events = sorted(language[2])
    max_groups = max_responses(plans)
    floor = (total + max_groups - 1) // max_groups
    if len(pool) == 1 and plans[0]["family"] == "timed":
        # One history selects one mode and at most one movable cutoff.
        # Every other dimension multiplies both counts, even for A/B/A.
        widths = (hi - lo + 1 for lo, hi in pool[0]["ranges"].values())
        floor = min((total // w) * ((w + 1) // 2) for w in widths if w > 1)
    cuts = defaultdict(list)
    for cut in excluded:
        cuts[tuple(cut["events"])].append(cut["delays"])

    zone = tuple(tuple(0 if i <= j else MAX_US for j in range(depth + 1)) for i in range(depth + 1))
    initial = tuple(_INITIAL[p["family"]] for p in plans)
    todo = deque([((), initial, zone)])
    best, selected = total, None
    try:
        while todo and best > floor:
            prefix, states, zone = todo.popleft()
            i = len(prefix) + 1
            for event in events:
                word = (*prefix, event)
                for region in clocks._permitted(zone, cuts.get(word, ())):
                    for values, cell in clocks._outputs(plans, states, event, i, region):
                        charge()
                        if len(set(values)) == 1:
                            if i < depth:
                                successors = clocks._successor_cells(plans, states, event, i, cell)
                                for n, (updated, part) in enumerate(successors):
                                    if n:
                                        charge()
                                    todo.append((word, updated, part))
                            continue
                        base, terms = _forms(pool, event, states, values, plans, i, cell)
                        best, winner = _optimize(base, terms, cell, i, total, best, charge)
                        if winner is not None:
                            selected = word, winner, states, values
                            if best == floor:
                                q = _question(language, plans, pool, labels, selected, best)
                                return dict(result, state="asking", question=q)
    except _Budget:
        return dict(result, state="incomplete", reason="Joint search exceeded its clock region budget.")
    if selected is None:
        return dict(result, state="unresolved", reason="No permitted split within the event depth.")
    q = _question(language, plans, pool, labels, selected, best)
    return dict(result, state="asking", question=q)
