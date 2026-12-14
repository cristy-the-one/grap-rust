"""Periodic latest-value chains. Times on a handoff boundary see the new value."""

from itertools import product
from math import gcd, lcm

from . import recordings
from .state_product import MAX_US


MAX_CANDIDATES = 256
MAX_CYCLE_EVENTS = 200_000


def _choices(value, low, high, field):
    values = value if isinstance(value, list) else [value]
    if not values or len(values) > MAX_CANDIDATES:
        raise ValueError(f"{field} needs a nonempty list of at most {MAX_CANDIDATES} alternatives")
    for item in values:
        recordings._integer(item, low, high, field)
    if len(set(values)) != len(values):
        raise ValueError(f"duplicate {field} choice")
    return sorted(values)


def settings(data, inputs):
    """Validate structural alternatives separately from DBC signal resolution."""
    if len(inputs) != 1 or not isinstance(data, dict) or set(data) != {"stages"}:
        raise ValueError("chain needs one input and a stages list")
    stages = data["stages"]
    if not isinstance(stages, list) or not 2 <= len(stages) <= 6:
        raise ValueError("chain needs two through six periodic stages")
    names = {"response", *inputs}
    taps, normalized = {}, []
    required = {"name", "period_us", "phase_us"}
    for i, stage in enumerate(stages):
        if not isinstance(stage, dict) or set(stage) - {"tap", "optional", "transfer_us"} != required:
            raise ValueError("each stage needs name, period_us, phase_us and optional transfer_us, optional or tap")
        name, optional = stage["name"], stage.get("optional", False)
        if not isinstance(name, str) or not recordings._EVENT.fullmatch(name) or name in names:
            raise ValueError("stage names must be distinct lowercase aliases separate from the input and response")
        names.add(name)
        final = i == len(stages) - 1
        if type(optional) is not bool or optional and (i == 0 or final or "tap" in stage):
            raise ValueError("only untapped interior stages may be optional")
        if final and ("transfer_us" in stage or "tap" in stage):
            raise ValueError("the final stage uses the response and has no outgoing transfer")
        periods = _choices(stage["period_us"], 1, MAX_US, "period_us")
        phases = _choices(stage["phase_us"], 0, periods[0] - 1, "phase_us")
        delay = stage.get("transfer_us", [0, 0])
        if not isinstance(delay, list) or len(delay) != 2:
            raise ValueError("transfer_us must be [minimum, maximum]")
        lower = recordings._integer(delay[0], 0, MAX_US, "minimum transfer_us")
        recordings._integer(delay[1], lower, MAX_US, "maximum transfer_us")
        if "tap" in stage:
            taps[name] = stage["tap"]
        normalized.append(dict(name=name, period_us=periods, phase_us=phases, transfer_us=delay,
                               optional=optional, observe="response" if final else name if name in taps else None))
    return dict(stages=normalized, input=next(iter(inputs)), taps=list(taps)), taps


def _transfers(left, right):
    """Exact delay classes. A selected write changes only just after a tick difference."""
    low, high = left["transfer_us"]
    stride = gcd(left["period_us"], right["period_us"])
    residue = (right["phase_us"] - left["phase_us"]) % stride
    while low <= high:
        end = min(high, low + (residue - low) % stride)
        yield [low, end]
        low = end + 1


def candidates(config):
    choices, count = [], 1
    for stage in config["stages"]:
        count *= len(stage["period_us"]) * len(stage["phase_us"]) + int(stage["optional"])
        if count > MAX_CANDIDATES:
            raise ValueError(f"more than {MAX_CANDIDATES} task chains, narrow the clock choices")
        variants = [None] if stage["optional"] else []
        variants.extend(dict(name=stage["name"], period_us=p, phase_us=f, observe=stage["observe"],
                             transfer_us=stage["transfer_us"]) for p, f in product(stage["period_us"], stage["phase_us"]))
        choices.append(variants)
    result = []
    for path in product(*choices):
        stages = [s for s in path if s is not None]
        bands, size = [], 1
        for left, right in zip(stages, stages[1:]):
            options = []
            for interval in _transfers(left, right):
                options.append(interval)
                if len(result) + len(options) * size > MAX_CANDIDATES:
                    raise ValueError(f"more than {MAX_CANDIDATES} task chains, narrow the transfer ranges")
            size *= len(options)
            bands.append(options)
        for delays in product(*bands):
            rows = [dict(s, transfer_us=d) for s, d in zip(stages, (*delays, [0, 0]), strict=True)]
            result.append(dict(id=f"C{len(result) + 1}", stages=rows))
    return result


def last_tick(stage, when):
    """Use mathematical floor even before reset. Negative ancestry selects the reset value."""
    phase, period = stage["phase_us"], stage["period_us"]
    return phase + (when - phase) // period * period


def ancestry(stages, index, at):
    """Trace one reading backwards, using the common sample selected by the full delay band."""
    ticks = []
    for i in range(index, -1, -1):
        stage = stages[i]
        low, high = stage["transfer_us"] if i < index else (0, 0)
        tick = last_tick(stage, at - low)
        if low != high and tick != last_tick(stage, at - high):
            raise ValueError("transfer interval crosses a receiver boundary")
        ticks.append(tick)
        at = tick
    return ticks[::-1]


def path(stages, ticks, *, onset=None):
    """Split each elapsed span into complementary incoming transfer and scheduling waits."""
    rows = []
    previous = onset
    for i, at in enumerate(ticks):
        row = dict(stage=stages[i]["name"], us=at)
        if previous is not None:
            span = at - previous
            low, high = stages[i - 1]["transfer_us"] if i else (0, 0)
            row.update(span_us=span, transfer_us=[low, high], wait_us=[span - high, span - low])
        rows.append(row)
        previous = at
    return rows


def propagate(stages, onset):
    """First reaction to a persistent step. Independently use the other end of every delay band."""
    at = onset
    ticks = []
    for stage in stages:
        phase, period = stage["phase_us"], stage["period_us"]
        tick = phase + max(0, (at - phase + period - 1) // period) * period
        ticks.append(tick)
        at = tick + stage["transfer_us"][1]
    return ticks


def latency(stages, budget):
    """Bound a persistent change by visiting only ticks of the slowest task.

    At consecutive ticks of any one stage let a and b be their input
    ancestors. Every onset in (a, b] first reaches this stage on the
    second tick, then has the same downstream arrival. Empty intervals
    are refreshes. The intervals tile one cycle, including its wrap.
    """
    cycle = lcm(*(s["period_us"] for s in stages))
    pivot = max(range(len(stages)), key=lambda i: stages[i]["period_us"])
    period = stages[pivot]["period_us"]
    count = cycle // period
    if count > budget[0] or cycle > MAX_US:
        return dict(state="limited")
    budget[0] -= count
    phase = stages[pivot]["phase_us"]
    tail = stages[pivot:]
    previous = ancestry(stages, pivot, phase - period)[0]
    fastest, slowest = None, None
    for at in range(phase, cycle, period):
        source = ancestry(stages, pivot, at)[0]
        if source == previous:
            continue
        arrival = propagate(tail, at)[-1]
        if fastest is None or arrival - source < fastest[0]:
            fastest = arrival - source, source % cycle
        if slowest is None or arrival - previous - 1 > slowest[0]:
            slowest = arrival - previous - 1, (previous + 1) % cycle
        previous = source

    low, best_onset = fastest
    high, worst_onset = slowest
    best, worst = propagate(stages, best_onset), propagate(stages, worst_onset)
    if max(best[-1], worst[-1]) > MAX_US:
        return dict(state="limited")
    if best[-1] - best_onset != low or worst[-1] - worst_onset != high:
        raise ValueError("the reaction bound failed forward replay")
    return dict(state="exact", cycle_us=cycle, range_us=[low, high], best_onset_us=best_onset,
                worst_onset_us=worst_onset, best_path=path(stages, best, onset=best_onset),
                worst_path=path(stages, worst, onset=worst_onset))
