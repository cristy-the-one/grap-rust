"""Periodic task chains with exact clock, transport and inbox alternatives."""

from itertools import product
from math import gcd, lcm

from . import chain_delivery, recordings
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


def transfer_range(delay):
    if not isinstance(delay, list) or len(delay) != 2:
        raise ValueError("transfer_us must be [minimum, maximum]")
    lower = recordings._integer(delay[0], 0, MAX_US, "minimum transfer_us")
    recordings._integer(delay[1], lower, MAX_US, "maximum transfer_us")
    return delay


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
        if not isinstance(stage, dict) or set(stage) - {"tap", "optional", "transfer_us", "delivery"} != required:
            raise ValueError("each stage needs name, period_us, phase_us and optional transfer_us, delivery, optional or tap")
        name, optional = stage["name"], stage.get("optional", False)
        if not isinstance(name, str) or not recordings._EVENT.fullmatch(name) or name in names:
            raise ValueError("stage names must be distinct lowercase aliases separate from the input and response")
        names.add(name)
        final = i == len(stages) - 1
        if type(optional) is not bool or optional and (i == 0 or final or "tap" in stage):
            raise ValueError("only untapped interior stages may be optional")
        if final and {"transfer_us", "tap", "delivery"}.intersection(stage):
            raise ValueError("the final stage uses the response and has no outgoing transfer")
        periods = _choices(stage["period_us"], 1, MAX_US, "period_us")
        phases = _choices(stage["phase_us"], 0, periods[0] - 1, "phase_us")
        delay = transfer_range(stage.get("transfer_us", [0, 0]))
        if "tap" in stage:
            taps[name] = stage["tap"]
        normalized.append(dict(name=name, period_us=periods, phase_us=phases, transfer_us=delay,
                               optional=optional, observe="response" if final else name if name in taps else None))
        if "delivery" in stage:
            normalized[-1]["delivery"] = chain_delivery.alternatives(stage["delivery"], MAX_CANDIDATES)
    if any("delivery" in s for s in normalized):
        # Account for every hop on mixed paths, even when bypassing the
        # only task with a custom policy. Preserve older clock-only reports.
        for stage in normalized[:-1]:
            stage.setdefault("delivery", [dict(kind="latest")])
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


class DelayClassLimit(ValueError):
    """The delay bands of this route exceed the comparison budget."""


def delay_classes(stages, limit):
    """Partition a concrete route again whenever a clock or link changes."""
    bands, size = [], 1
    for left, right in zip(stages, stages[1:]):
        options = []
        for interval in _transfers(left, right):
            options.append(interval)
            if len(options) * size > limit:
                raise DelayClassLimit(f"more than {MAX_CANDIDATES} task chains, narrow the transfer ranges")
        size *= len(options)
        bands.append(options)
    for delays in product(*bands):
        yield [dict(s, transfer_us=d) for s, d in zip(stages, (*delays, [0, 0]), strict=True)]


def candidates(config):
    choices, count = [], 1
    for stage in config["stages"]:
        policies = stage.get("delivery", [None])
        count *= len(stage["period_us"]) * len(stage["phase_us"]) * len(policies) + int(stage["optional"])
        if count > MAX_CANDIDATES:
            raise ValueError(f"more than {MAX_CANDIDATES} task chains, narrow the clock choices or delivery options")
        variants = [None] if stage["optional"] else []
        for p, f, policy in product(stage["period_us"], stage["phase_us"], policies):
            variant = dict(name=stage["name"], period_us=p, phase_us=f, observe=stage["observe"],
                           transfer_us=stage["transfer_us"])
            if policy:
                variant["delivery"] = policy
            variants.append(variant)
        choices.append(variants)
    result = []
    for path in product(*choices):
        stages = [s for s in path if s is not None]
        for rows in delay_classes(stages, MAX_CANDIDATES - len(result)):
            result.append(dict(id=f"C{len(result) + 1}", stages=rows))
    return result


def cycle_us(stages):
    """Include the sender's loss pattern as well as all task periods."""
    return lcm(*(s["period_us"] * s.get("delivery", {}).get("every", 1) for s in stages))


def ancestry(stages, index, at):
    """Trace one reading backwards, using the common sample selected by the full delay band."""
    ticks = [chain_delivery.last_tick(stages[index], at)]
    for i in range(index - 1, -1, -1):
        left, right = stages[i], stages[i + 1]
        low, high = left["transfer_us"]
        tick = chain_delivery.selected(left, right, ticks[-1], low)
        if low != high and tick != chain_delivery.selected(left, right, ticks[-1], high):
            raise ValueError("transfer interval crosses a receiver boundary")
        ticks.append(tick)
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
            sent = previous
            if i and "delivery" in stages[i - 1]:
                row["inbox"] = chain_delivery.snapshot(stages[i - 1], stages[i], at)
                sent = row["inbox"]["write_us"]
                if sent > previous:
                    row["refresh_us"] = sent - previous
                    row["skipped"] = chain_delivery.skipped_by(stages[i - 1], previous)
            row.update(span_us=span, transfer_us=[low, high], wait_us=[at - sent - high, at - sent - low])
        rows.append(row)
        previous = at
    return rows


def propagate(stages, onset):
    """First reaction to a persistent step. Independently use the other end of every delay band."""
    ticks = [chain_delivery.next_tick(stages[0], onset)]
    for left, right in zip(stages, stages[1:]):
        ticks.append(chain_delivery.first_read(left, right, ticks[-1], left["transfer_us"][1]))
    return ticks


def latency(stages, budget):
    """Bound a persistent change by visiting only ticks of the slowest task.

    At consecutive ticks of any one stage let a and b be their input
    ancestors. Every onset in (a, b] first reaches this stage on the
    second tick, then has the same downstream arrival. Empty intervals
    are refreshes. The intervals tile one cycle, including its wrap.
    """
    cycle = cycle_us(stages)
    pivot = max(range(len(stages)), key=lambda i: stages[i]["period_us"])
    period = stages[pivot]["period_us"]
    steady = chain_delivery.steady_from(stages)
    if steady is None:
        start = stages[pivot]["phase_us"]
        stop = cycle
        previous = ancestry(stages, pivot, start - period)[0]
    else:
        # A queue can differ only during filling. Include every live pivot
        # tick up to the one used at the first steady endpoint, then one
        # complete cycle of subsequent source intervals and their arrivals.
        start = propagate(stages[:pivot + 1], 0)[-1]
        stop = ancestry(stages, len(stages) - 1, steady)[pivot] + cycle + 1
        previous = -1
    count = (stop - start + period - 1) // period
    if count > budget[0] or cycle > MAX_US or (steady is not None and steady + cycle > MAX_US):
        return dict(state="limited")
    budget[0] -= count
    tail = stages[pivot:]
    fastest, slowest = None, None
    for at in range(start, stop, period):
        source = ancestry(stages, pivot, at)[0]
        if source == previous:
            continue
        arrival = propagate(tail, at)[-1]
        if fastest is None or arrival - source < fastest[0]:
            fastest = arrival - source, source % cycle if steady is None else source
        if slowest is None or arrival - previous - 1 > slowest[0]:
            slowest = arrival - previous - 1, (previous + 1) % cycle if steady is None else previous + 1
        previous = source

    low, best_onset = fastest
    high, worst_onset = slowest
    best, worst = propagate(stages, best_onset), propagate(stages, worst_onset)
    if max(best[-1], worst[-1]) > MAX_US:
        return dict(state="limited")
    if best[-1] - best_onset != low or worst[-1] - worst_onset != high:
        raise ValueError("the reaction bound failed forward replay")
    result = dict(state="exact", cycle_us=cycle, range_us=[low, high], best_onset_us=best_onset,
                  worst_onset_us=worst_onset, best_path=path(stages, best, onset=best_onset),
                  worst_path=path(stages, worst, onset=worst_onset))
    if steady is not None:
        result["steady_from_us"] = steady
    return result
