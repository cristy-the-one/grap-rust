"""Find a minimum set of first disagreements between certified timed controllers."""

from __future__ import annotations

from collections import defaultdict, deque
from functools import lru_cache
from itertools import combinations

from . import timed
from .state_inference import _INITIAL, _advance, _read
from .state_product import MAX_US as _MAX_US


MAX_CELLS = 50000


def _bound(zone, i, j, limit):
    """Intersect a closed difference-bound matrix with t[i] - t[j] <= limit.

    Any newly shortest path uses this edge once, unless it creates a negative
    cycle. All clocks are bounded, so no infinity sentinel or rounding is needed.
    """
    if zone[i][j] <= limit:
        return zone
    if zone[j][i] + limit < 0:
        return None
    return tuple(tuple(min(old, row[i] + limit + tail) for old, tail in zip(row, zone[j]))
                 for row in zone)


def _bands(zone, i, ref, cuts, values):
    """Keep distinct successor bands even when their immediate outputs agree."""
    for j, value in enumerate(values):
        cell = _bound(zone, ref, i, -cuts[j - 1]) if j else zone
        if cell is not None and j < len(cuts):
            cell = _bound(cell, i, ref, cuts[j] - 1)
        if cell is not None:
            yield value, cell


def _outputs(plans, states, event, i, zone, values=()):
    """Split all clocks, including earlier pulses, only at observable cutoffs."""
    k = len(values)
    if k == len(plans):
        yield values, zone
        return
    plan, state = plans[k], states[k]
    rule = plan["outputs"][event]
    if rule["kind"] in ("regions", "states"):
        if rule["kind"] == "states":
            ref, cuts, outputs = state[1], plan["actions"][event]["cuts"], rule["values"][state[0]]
        else:
            ref, cuts, outputs = timed.segments(rule, state)
        for value, cell in _bands(zone, i, ref, cuts, outputs):
            yield from _outputs(plans, states, event, i, cell, (*values, value))
        return
    if rule["kind"] != "threshold" or state is None:
        value = _read(plan, state, event, i)
        yield from _outputs(plans, states, event, i, zone, (*values, value))
        return
    # A live timestamp register contains a clock index, including zero on clear.
    for a, b, limit, key in ((i, state, rule["cutoff"] - 1, "low"),
                             (state, i, -rule["cutoff"], "high")):
        subset = _bound(zone, a, b, limit)
        if subset is not None:
            yield from _outputs(plans, states, event, i, subset, (*values, rule[key]))


def _successors(plans, states, event, now):
    return tuple(_advance(_INITIAL[p["family"]], s, p["actions"][event], now)
                 for p, s in zip(plans, states))


def _guard_zones(guard, state, now, zone):
    """Split on a pre-event comparison. Clock indices need not be distinct times."""
    if guard["kind"] == "mode":
        yield state[0] == guard["value"], zone
        return
    slot = guard["clock"]
    stamp = state[slot + 1]
    if stamp is None or (guard["kind"] == "order" and state[2 - slot] is None):
        yield False, zone
        return
    if guard["kind"] == "age":
        a, b, limit = now, stamp, guard["us"] - 1
        yes = guard["op"] == "lt"
    else:
        a, b, limit = state[2 - slot], stamp, -1 if guard["op"] == "gt" else 0
        yes = True
    for take, cell in ((yes, _bound(zone, a, b, limit)), (not yes, _bound(zone, b, a, -limit - 1))):
        if cell is not None:
            yield take, cell


def _successor_cells(plans, states, event, now, zone, updates=()):
    """A common output can conceal different next states. Retain every feasible one."""
    for k in range(len(updates), len(plans)):
        plan, state = plans[k], states[k]
        action = plan["actions"][event]
        if plan["family"] == "hidden":
            for dest, cell in _bands(zone, now, state[1], action["cuts"], action["next"][state[0]]):
                yield from _successor_cells(plans, states, event, now, cell, (*updates, (dest, now)))
            return
        if isinstance(action, dict) and "guard" in action:
            for take, cell in _guard_zones(action["guard"], state, now, zone):
                new = timed.write_registers(state, action, now) if take else state
                yield from _successor_cells(plans, states, event, now, cell, (*updates, new))
            return
        updates = (*updates, _advance(_INITIAL[plan["family"]], state, action, now))
    yield updates, zone


def _language(laws):
    """Keep distinct automata separate even when their state names coincide."""
    edges, delays = defaultdict(dict), defaultdict(set)
    initial = []
    for n, law in enumerate(laws):
        model = law["model"]
        initial.append((n, model["initial"]))
        for row in model["transitions"]:
            event, delay = row["event"], row.get("after_us", 0)
            edges[(n, row["from"]), event][delay] = (n, row["to"])
            delays[event].add(delay)
    return initial, edges, {e: sorted(ds) for e, ds in delays.items()}


def _witness(language, word, zone):
    """Prefer a declared prefix where feasible. This changes presentation only."""
    active, edges, nominal = language
    steps, gap = [], None
    for i, event in enumerate(word, 1):
        choices = [edges.get((state, event), {}) for state in active]
        listed = sorted({d for table in choices for d in table})
        # The previous clocks are fixed. The projection for this delay is
        # an interval and every point in it admits a completion of the word.
        lo, hi = -zone[i - 1][i], zone[i][i - 1]
        delay = lo
        if i < len(word):
            delay = next((d for ds in (listed, nominal[event]) for d in ds if lo <= d <= hi), lo)
            zone = _bound(_bound(zone, i, i - 1, delay), i - 1, i, -delay)
        active = [table[delay] for table in choices if delay in table]
        if not active and gap is None:
            gap = dict(step=i, event=event, after_us=delay, declared_us=listed,
                       kind="timing" if listed else "event")
        now = (steps[-1]["us"] if steps else 0) + delay
        steps.append(dict(event=event, after_us=delay, us=now))
    if gap is None:
        raise ValueError("certified controllers disagree on a declared path")
    return steps, gap


def _probe(plans, steps, values, gap):
    """Replay concrete clocks and bound the final delay with this prefix fixed."""
    states = tuple(_INITIAL[p["family"]] for p in plans)
    for row in steps[:-1]:
        event, now = row["event"], row["us"]
        actual = {_read(p, s, event, now) for p, s in zip(plans, states)}
        if len(actual) != 1:
            raise ValueError("question contains an earlier disagreement")
        row["expect"] = actual.pop()
        states = _successors(plans, states, event, now)
    row = steps[-1]
    event, now = row["event"], row["us"]
    if tuple(_read(p, s, event, now) for p, s in zip(plans, states)) != values:
        raise ValueError("concrete replay disagreed with the symbolic search")
    delay = row["after_us"]
    previous = now - delay
    lo, hi = 0, _MAX_US - previous
    for plan, state in zip(plans, states):
        rule = plan["outputs"][event]
        if rule["kind"] == "states":
            ref, cuts = state[1], plan["actions"][event]["cuts"]
        elif rule["kind"] == "regions":
            ref, cuts, _ = timed.segments(rule, state)
        elif state is not None and rule["kind"] == "threshold" and rule["low"] != rule["high"]:
            ref, cuts = state, (rule["cutoff"],)
        else:
            continue
        for cut in cuts:
            boundary = cut - (previous - ref)
            if delay >= boundary:
                lo = max(lo, boundary)
            else:
                hi = min(hi, boundary - 1)
    return dict(**row, history=steps[:-1], prefix=len(steps) - 1, predicted=list(values),
                gap=gap, interval_us=[lo, hi])


def _minimum(masks, goal):
    """Exact set cover with deterministic tie breaks, over at most eight designs.

    Remaining pairs are equivalence classes of identical answers so far. Every
    solution must split the pivot pair. Memoize the resulting refinements.
    """
    choices = {bit: tuple(i for i, mask in enumerate(masks) if mask & bit)
               for bit in (1 << k for k in range(goal.bit_length())) if goal & bit}
    order = sorted(choices, key=lambda bit: len(choices[bit]))

    @lru_cache(None)
    def visit(remaining):
        if not remaining:
            return ()
        pivot = next(bit for bit in order if remaining & bit)
        return min((tuple(sorted((i, *visit(remaining & ~masks[i])))) for i in choices[pivot]),
                   key=lambda a: (len(a), a))

    return visit(goal)


def _permitted(zone, patterns):
    """Subtract excluded timed prefixes at exactly their last event.

    Split at the first differing delay. A final None excludes every delay
    of an event after the exact earlier times. Descendants inherit the cut.
    """
    regions = [zone]
    for delays in patterns:
        kept = []
        for region in regions:
            for i, delay in enumerate(delays, 1):
                if delay is None:
                    break
                if -region[i - 1][i] > delay or region[i][i - 1] < delay:
                    kept.append(region)
                    break
                before = _bound(region, i, i - 1, delay - 1)
                after = _bound(region, i - 1, i, -delay - 1)
                kept.extend(part for part in (before, after) if part is not None)
                region = _bound(_bound(region, i, i - 1, delay), i - 1, i, -delay)
        regions = kept
    return regions


def _next(classes):
    """Minimize the largest surviving group, then the pairs left together."""
    def cost(index):
        sizes = [len(g) for g in classes[index]]
        return max(sizes), sum(n * n for n in sizes), index

    return min(range(len(classes)), key=cost)


def search(laws, plans, depth, *, budget=MAX_CELLS, interview=None):
    """Cover all distinguishable pairs up to depth with common-prefix questions."""
    ranks = [p["rank"] for p in plans]
    pairs = list(combinations(range(len(plans)), 2))
    report = dict(depth=depth, ranks=ranks, pairs=len(pairs), cells=0, budget=budget, probes=[])
    excluded = defaultdict(list)
    if interview is not None:
        report["selection"] = "adaptive"
        for cut in interview["excluded"]:
            excluded[tuple(cut["events"])].append(cut["delays"])
    if len(plans) < 2:
        return dict(report, state="insufficient", reason="At least two certified controllers are needed.")
    language = _language(laws)
    events = sorted(language[2])
    # t[0] = 0 and 0 <= t[1] <= ... <= t[depth] <= u64::MAX, ties included.
    zone = tuple(tuple(0 if i <= j else _MAX_US for j in range(depth + 1)) for i in range(depth + 1))
    initial = tuple(_INITIAL[p["family"]] for p in plans)
    todo = deque([((), initial, zone)])
    best, goal = {}, 0
    while todo:
        prefix, states, zone = todo.popleft()
        i = len(prefix) + 1
        for event in events:
            word = (*prefix, event)
            regions = _permitted(zone, excluded.get(word, ()))
            for values, subset in (cell for r in regions for cell in _outputs(plans, states, event, i, r)):
                if report["cells"] >= budget:
                    return dict(report, state="incomplete", reason="Symbolic search budget exhausted.")
                report["cells"] += 1
                if len(set(values)) == 1:
                    if i < depth:
                        for n, (updated, cell) in enumerate(_successor_cells(plans, states, event, i, subset)):
                            if n:
                                if report["cells"] >= budget:
                                    return dict(report, state="incomplete", reason="Symbolic search budget exhausted.")
                                report["cells"] += 1
                            todo.append((word, updated, cell))
                    continue
                mask = sum(1 << k for k, (a, b) in enumerate(pairs) if values[a] != values[b])
                goal |= mask
                steps, gap = _witness(language, word, subset)
                score = (i - gap["step"], gap["kind"] != "timing", i, steps[-1]["us"],
                         word, tuple(s["us"] for s in steps))
                if mask not in best or score < best[mask][0]:
                    best[mask] = (score, _probe(plans, steps, values, gap))
    masks = sorted(best, key=lambda mask: best[mask][0])
    unresolved = [[ranks[a], ranks[b]] for k, (a, b) in enumerate(pairs) if not goal & (1 << k)]
    # Keep every achievable partition so minimum cardinality can be audited
    # independently of the optimizer. Only the selected probes have Rust logs.
    classes = []
    for mask in masks:
        groups = defaultdict(list)
        for rank, value in zip(ranks, best[mask][1]["predicted"]):
            groups[value].append(rank)
        classes.append(list(groups.values()))
    report.update(partitions=len(best), response_classes=classes, unresolved=unresolved,
                  separated=len(pairs) - len(unresolved))
    if interview is not None and goal:
        index = _next(classes)
        selected = [index]
        report.update(worst_case=max(map(len, classes[index])), reachable=report["separated"],
                      separated=masks[index].bit_count())
    else:
        selected = _minimum(masks, goal)
    for index in selected:
        mask = masks[index]
        probe = best[mask][1]
        probe["partition"] = index + 1
        probe["separates"] = [[ranks[a], ranks[b]] for k, (a, b) in enumerate(pairs) if mask & (1 << k)]
        report["probes"].append(probe)
    report["state"] = "predicted" if goal else "no_difference"
    return report
