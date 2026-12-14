"""Separate period ranges with an input pulse robust to every surviving execution window."""

from bisect import bisect_right
from collections import defaultdict

from . import signal_memory
from .state_product import MAX_US


HORIZON_PERIODS = 12
MAX_CLASSES = 512
MAX_CLUSTERS = 32


def ranges(periods):
    groups = []
    for period in periods:
        if groups and groups[-1][1] + 1 == period:
            groups[-1][1] = period
        else:
            groups.append([period, period])
    return groups


def _clusters(bands, jitter, horizon):
    """Merge overlapping possible executions. Each complete cluster can use a constant input."""
    times = defaultdict(list)
    for i, band in enumerate(bands):
        period = band["period_us"]
        first, last = band["phase_us"]
        for k in range((horizon + jitter - first) // period + 1):
            low = max(0, first + k * period - jitter)
            high = last + k * period + jitter
            times[low, high].append(i)
    clusters = []
    for (low, high), indices in sorted(times.items()):
        if clusters and low <= clusters[-1][1] + 1:
            clusters[-1][1] = max(clusters[-1][1], high)
            clusters[-1][2].extend(indices)
        else:
            clusters.append([low, high, indices.copy()])
    return clusters


def _predict(classes, programs, events, group_count):
    """All compatible controllers in a period range must agree on one final output."""
    values = [None] * group_count
    for group, rule, counts in classes:
        state = 0
        plan = programs[rule]
        for i, event in enumerate(events):
            for _ in range(counts[i]):
                state = plan["actions"][event]["next"][state][0]
        bit = int(state == plan["states"] - 1)
        if values[group] is not None and values[group] != bit:
            return None
        values[group] = bit
    return values if len(set(values)) > 1 else None


def design(envelope, rules, clock):
    groups = ranges(envelope["periods"])
    if len(groups) < 2:
        return dict(state="unneeded")
    bands, jitter = envelope["bands"], envelope["jitter_us"]
    horizon = min(HORIZON_PERIODS * groups[0][0], MAX_US - jitter)
    clusters = _clusters(bands, jitter, horizon)
    if len(clusters) > MAX_CLUSTERS:
        return dict(state="limited")
    # Compress only identical execution counts per cluster with the same controller and period group.
    starts = [low for low, _ in groups]
    counts = [[0] * len(clusters) for _ in bands]
    for j, (_, _, indices) in enumerate(clusters):
        for i in indices:
            counts[i][j] += 1
    classes = sorted({(bisect_right(starts, band["period_us"]) - 1, band["rule"], tuple(counts[i]))
                      for i, band in enumerate(bands)})
    if len(classes) > MAX_CLASSES:
        return dict(state="limited")
    programs = {r["id"]: signal_memory.controller(r, clock) for r in rules if r["id"] in envelope["rules"]}
    clear = f'b{len(clock["release_values"]) + 1}'
    for end, (_, high, _) in enumerate(clusters):
        if high > horizon:
            break
        for pulse in range(-1, end + 1):
            events = [clear if i == pulse else "b0" for i in range(end + 1)]
            values = _predict(classes, programs, events, len(groups))
            if values is None:
                continue
            before_next = clusters[end + 1][0] - 1 if end + 1 < len(clusters) else horizon
            steps = [dict(low_us=clusters[i][0], high_us=clusters[i][1], event=e) for i, e in enumerate(events)]
            predictions = [dict(period_us=group, output=v) for group, v in zip(groups, values)]
            return dict(state="predicted", steps=steps, read_us=[high, min(before_next, horizon)],
                        predictions=predictions)
    return dict(state="no_split")


def observations(probe, captures):
    """Credit a run only when the complete stimulus windows are known from its own frames."""
    if probe["state"] != "predicted":
        return []
    low, high = probe["read_us"]
    rows = []
    for capture in captures:
        if not capture.outputs or capture.outputs[-1]["us"] < low:
            continue
        for step in probe["steps"]:
            start = bisect_right(capture.cuts, step["low_us"]) - 1
            stop = bisect_right(capture.cuts, step["high_us"])
            if any(capture.cells[i][1] != (step["event"],) for i in range(start, stop)):
                break
        else:
            rows.extend(dict(run=capture.run["id"], us=r["us"], line=r["line"], observed=r["level"])
                        for r in capture.outputs if low <= r["us"] <= high)
    return rows
