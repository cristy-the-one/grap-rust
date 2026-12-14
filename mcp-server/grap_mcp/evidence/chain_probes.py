"""Compare exact source-time maps and choose endpoint or intermediate measurements."""

from bisect import bisect_left, bisect_right
from itertools import combinations
from math import lcm

from . import adequacy_search, chain_delivery, chain_timing
from .signal_capture import RESPONSE
from .state_product import MAX_US


def _channels(rules, taps):
    """Prefer the endpoint, then mapped taps, then possible new instrumentation."""
    common = set.intersection(*({s["name"] for s in r["stages"][:-1]} for r in rules))
    return {"endpoint": [RESPONSE], "mapped": taps, "instrumented": sorted(common - set(taps))}


def _partitions(signatures, rules):
    groups = {}
    for signature, rule in zip(signatures, rules, strict=True):
        groups.setdefault(tuple(signature), []).append(rule["id"])
    return list(groups.values())


def _from_reset(paths, clocks, channel, cycle, budget):
    """Compare actual startup, then one full period after every prefix repeats.

    The output before the first live input is fixed low. It has a single
    sentinel -1, irrespective of how far before reset its ancestry extends.
    """
    live = [chain_timing.propagate(path, 0)[-1] for path in paths]
    steady = max(chain_delivery.steady_from(path) or first for path, first in zip(paths, live))
    start, stop = min(live), steady + cycle
    if stop - 1 > MAX_US:
        return None
    ticks = [(start + (phase - start) % p, p) for p, phase in clocks]
    budget[0] -= len(paths) * sum((stop - first + p - 1) // p for first, p in ticks)
    if budget[0] < 0:
        return None
    times = sorted({t for first, p in ticks for t in range(first, stop, p)})
    times.append(stop)
    return [(channel, [a, b - 1], [max(-1, chain_timing.ancestry(path, len(path) - 1, a)[0]) for path in paths])
            for a, b in zip(times, times[1:])]


def _startup_only(rows, rules, cycle):
    """Find groups whose last possible endpoint disagreement occurs during startup."""
    if not rows:
        return []
    cutoff = rows[-1][1][1] + 1 - cycle
    signatures = [[] for _ in rules]
    for _, window, sources in rows:
        if window[0] >= cutoff:
            for signature, source in zip(signatures, sources):
                signature.append(source)
    indices = {r["id"]: i for i, r in enumerate(rules)}
    groups = []
    for keys in _partitions(signatures, rules):
        if len(keys) < 2:
            continue
        members = [indices[key] for key in keys]
        for _, window, sources in reversed(rows):
            if window[0] < cutoff and len({sources[i] for i in members}) > 1:
                groups.append(dict(rules=keys, same_from_us=window[1] + 1, last_difference_us=window))
                break
    return groups


def _windows(rules, channel, cycle, budget):
    indices = [len(r["stages"]) - 1 if channel == RESPONSE else
               next(i for i, stage in enumerate(r["stages"]) if stage["name"] == channel) for r in rules]
    # Identical prefixes cannot distinguish any pair. Outgoing transfer
    # starts after the observation and is irrelevant at this channel.
    paths = [r["stages"][:i + 1] for i, r in zip(indices, rules)]
    prefixes = {tuple((s["period_us"], s["phase_us"], s["transfer_us"][0], tuple(s.get("delivery", {}).items()))
                      for s in path[:-1]) for path in paths}
    clocks = {(path[-1]["period_us"], path[-1]["phase_us"]) for path in paths}
    if len(prefixes) == len(clocks) == 1:
        return []
    if any("delivery" in s for path in paths for s in path[:-1]):
        return _from_reset(paths, clocks, channel, cycle, budget)
    budget[0] -= (1 + sum(cycle // p for p, _ in clocks)) * len(rules)
    if budget[0] < 0:
        return None
    times = sorted({t for p, f in clocks for t in range(f, cycle, p)})
    times.append(times[0] + cycle)
    rows = []
    for low, stop in zip(times, times[1:]):
        # On the infinite time line, source(t + cycle) = source(t) + cycle.
        # Negative source times select OFF after reset. Compare the untruncated
        # maps and shift each proposed observation until all paths are live.
        times_read = [chain_timing.ancestry(path, len(path) - 1, low)[0] for path in paths]
        shift = max(0, (-min(times_read) + cycle - 1) // cycle) * cycle
        if stop - 1 + shift > MAX_US:
            return None
        rows.append((channel, [low + shift, stop - 1 + shift], [t + shift for t in times_read]))
    return rows


def _choices(rows, pairs, indices, goal):
    """Each distinct cut in source time is a persistent step with a binary prediction."""
    best = {}
    for channel, window, sources in rows:
        times = sorted(set(sources))
        for lo, hi in zip(times, times[1:]):
            mask = sum(1 << k for k, (a, b) in enumerate(pairs)
                       if (sources[indices[a]] <= lo) != (sources[indices[b]] <= lo)) & goal
            if not mask:
                continue
            cost = (window[0], lo - hi, channel, lo)
            if mask not in best or cost < best[mask][0]:
                best[mask] = (cost, [lo + 1, hi], channel, window, sources)
    return best


def _minimum_readings(tiers, indices):
    """Solve set cover separately for each measurement tier on small frontiers."""
    pairs = list(combinations(range(len(indices)), 2))
    remaining = (1 << len(pairs)) - 1
    for tier, rows in tiers.items():
        if not remaining:
            break
        choices = _choices(rows, pairs, indices, remaining)
        masks = sorted(choices, key=lambda m: choices[m][0])
        goal = 0
        for mask in masks:
            goal |= mask
        for index in adequacy_search._minimum(masks, goal):
            _, edge, channel, window, sources = choices[masks[index]]
            yield tier, edge, channel, window, sources
        remaining &= ~goal


def _refine_readings(tiers, indices):
    """Larger searches need at most one reading per additional distinct behavior.

    At each window split only groups that still agree on all chosen answers.
    A threshold before every new source time in a group distinguishes its
    subgroups. Use global adjacent times to keep every prediction unambiguous.
    """
    groups = [indices]
    for tier, rows in tiers.items():
        for channel, window, sources in rows:
            cuts, refined = set(), []
            for group in groups:
                buckets = {}
                for i in group:
                    buckets.setdefault(sources[i], []).append(i)
                refined.extend(buckets.values())
                cuts.update(sorted(buckets)[1:])
            if not cuts:
                continue
            times = sorted(set(sources))
            for low, high in zip(times, times[1:]):
                if high in cuts:
                    yield tier, [low + 1, high], channel, window, sources
            groups = [group for group in refined if len(group) > 1]
            if not groups:
                return


def _compare(rules, taps, cycle):
    """Keep completed comparisons if an additional channel exceeds the budget."""
    budget = [chain_timing.MAX_CYCLE_EVENTS]
    signatures = [[] for _ in rules]
    partitions, tiers = {}, {}
    groups = []
    for tier, channels in _channels(rules, taps).items():
        rows = []
        if len(groups) < len(rules):
            for channel in channels:
                windows = _windows(rules, channel, cycle, budget)
                if windows is None:
                    return partitions, tiers, groups
                rows.extend(windows)
            for _, _, times in rows:
                for signature, t in zip(signatures, times):
                    signature.append(t)
            groups = _partitions(signatures, rules)
        partitions[tier] = groups
        tiers[tier] = rows
    return partitions, tiers, groups


def _controls(rules, experiments):
    """Backup constant inputs for levels the distinguishing readings alone can miss."""
    covered = {r["id"]: set() for r in rules}
    for trial in experiments:
        for reading in trial["readings"]:
            if reading["channel"] == RESPONSE:
                for key, bit in reading["predicted"].items():
                    if reading["sources"][key] is not None:
                        covered[key].add(bit)
    ready = max(chain_timing.propagate(r["stages"], 0)[-1] for r in rules)
    if ready > MAX_US:
        return []
    return [dict(id=f"K{bit + 1}", level=bit, read_from_us=ready, needed_by=missing) for bit in (0, 1)
            if (missing := [key for key, bits in covered.items() if bit not in bits])]


def plan(rules, config):
    """Choose steps for proven differences, preferring already observable signals."""
    if len(rules) < 2:
        return dict(state="unneeded", experiments=[])
    cycle = lcm(*(chain_timing.cycle_us(r["stages"]) for r in rules))
    if cycle > MAX_US:
        return dict(state="limited", experiments=[])
    partitions, tiers, groups = _compare(rules, config["chain"]["taps"], cycle)
    if not groups:
        return dict(state="limited", experiments=[])
    state = "complete" if "instrumented" in partitions else "limited"
    result = dict(state=state, cycle_us=cycle, **partitions, experiments=[])
    if any("delivery" in stage for rule in rules for stage in rule["stages"]):
        result["startup_only"] = _startup_only(tiers["endpoint"], rules, cycle)
    keys = [r["id"] for r in rules]
    indices = [keys.index(group[0]) for group in groups]
    choose = _minimum_readings if len(groups) <= 8 else _refine_readings
    result["selection"] = "minimum_per_tier" if len(groups) <= 8 else "refinement"
    selected = {}
    for tier, edge, channel, window, sources in choose(tiers, indices):
        # If only a live sample at t=0 distinguishes a reset value, start
        # high. Otherwise leave time to record a low sample at reset.
        if edge[0] == 0 and edge[1] > 0:
            edge[0] = 1
        selected.setdefault(tuple(edge), []).append(dict(
            channel=channel, mapped=tier != "instrumented", read_us=window,
            sources={k: t if t >= 0 else None for k, t in zip(keys, sources)},
            predicted={k: int(t >= edge[1]) for k, t in zip(keys, sources)}))
    for i, (edge, readings) in enumerate(sorted(selected.items()), 1):
        readings.sort(key=lambda r: r["read_us"])
        for j, reading in enumerate(readings, 1):
            reading["id"] = f"P{i}.{j}"
        result["experiments"].append(dict(id=f"P{i}", edge_us=list(edge), readings=readings))
    answers = [[q["predicted"][key] for rows in selected.values() for q in rows] for key in keys]
    if _partitions(answers, rules) != groups:
        raise ValueError("the proposed steps missed a distinguishable task chain")
    if selected:
        result["controls"] = _controls(rules, result["experiments"])
    return result


def _step_prefix(samples, gap):
    """Bracket one rise from reset and find how long the high level stays confirmed."""
    if not samples or samples[0]["us"] != 0 or samples[0]["level"] is None:
        return None
    edge = [0, 0] if samples[0]["level"] else None
    previous = samples[0]
    for row in samples[1:]:
        if row["level"] is None or row["us"] - previous["us"] > gap:
            break
        if row["level"] != previous["level"]:
            if edge:
                break
            edge = [previous["us"] + 1, row["us"]]
        previous = row
    return (edge, previous["us"]) if edge else None


def observe(plan, runs, config):
    """Check the stimulus independently of the outputs up to each actual read."""
    if not plan["experiments"]:
        return {}
    trigger = config["chain"]["input"]
    gap = config["signals"][trigger]["max_gap_us"]
    prefixes = [(run, step) for run in runs if (step := _step_prefix(run["samples"][trigger], gap))]
    results = {}
    for trial in plan["experiments"]:
        start, end = trial["edge_us"]
        for reading in trial["readings"]:
            matches = results[reading["id"]] = []
            if not reading["mapped"]:
                continue
            lo, hi = reading["read_us"]
            for run, (edge, through) in prefixes:
                if not start <= edge[0] <= edge[1] <= end or through < lo:
                    continue
                rows = run["samples"][reading["channel"]]
                first = bisect_left(rows, lo, key=lambda row: row["us"])
                stop = bisect_right(rows, min(hi, through), key=lambda row: row["us"])
                matches.extend(dict(run=run["id"], line=r["line"], us=r["us"], observed=r["level"], edge_us=edge)
                               for r in rows[first:stop] if r["level"] is not None)
    return results
