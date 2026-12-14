"""Replay a sampled controller when each evaluation may move inside a disjoint time window."""

from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from decimal import Decimal
from typing import NamedTuple

from . import hidden, signal_memory, signal_ticks
from .signal_capture import RESPONSE
from .state_product import MAX_US


@dataclass
class Capture:
    run: dict
    outputs: list
    ones: list
    cuts: list
    cells: list

    def restrict(self, states, active, start, end):
        """Intersect with every response in [start, end) while the output is constant."""
        if start == end:
            return states
        high = self.ones[end] - self.ones[start]
        if high == 0:
            return states & (active - 1)
        if high == end - start:
            return states & active
        return 0


class Choice(NamedTuple):
    low: int
    high: int
    before: int
    events: tuple


class Window(NamedTuple):
    nominal: int
    choices: list


def prepare(run, config):
    """Cut integer time wherever input possibilities or the number of earlier readings changes."""
    outputs = [r for r in run["samples"][RESPONSE] if r["level"] is not None]
    times = [r["us"] for r in outputs]
    ones = [0]
    for row in outputs:
        ones.append(ones[-1] + row["level"])
    cuts, cells = [], []
    if outputs:
        releases = list(map(Decimal, config["clock"]["release_values"]))
        points = {0, *(t + 1 for t in times)}
        for name in config["inputs"]:
            for row in run["samples"][name]:
                if row["us"] <= times[-1]:
                    points.update((row["us"], row["us"] + 1))
        for at in sorted(points):
            # A tick after the last reading is irrelevant to the recorded prefix.
            events = signal_ticks._tick(run, config, at, releases)["events"] if at <= times[-1] else []
            cell = (bisect_left(times, at), tuple(events))
            if not cells or cells[-1] != cell:
                cuts.append(at)
                cells.append(cell)
    return Capture(run, outputs, ones, cuts, cells)


def windows(capture, period, phase, jitter, budget):
    """Times are inclusive. An observation at the tick sees the updated controller."""
    if not capture.outputs:
        return []
    last = min(MAX_US, capture.outputs[-1]["us"] + jitter)
    count = (last - phase) // period + 1
    if count > signal_ticks.MAX_TICKS:
        raise ValueError(f"more than {signal_ticks.MAX_TICKS} clock ticks in a run")
    budget.charge(count)
    result = []
    cuts = capture.cuts
    for i in range(count):
        nominal = phase + i * period
        low, high = max(0, nominal - jitter), min(MAX_US, nominal + jitter)
        first = bisect_right(cuts, low) - 1
        stop = bisect_right(cuts, high)
        budget.charge(stop - first)
        choices = []
        for j in range(first, stop):
            start = max(low, cuts[j])
            end = min(high, cuts[j + 1] - 1) if j + 1 < len(cuts) else high
            choices.append(Choice(start, end, *capture.cells[j]))
        result.append(Window(nominal, choices))
    return result


def _step(states, events, policy, active, resume):
    if not states or not events:
        return states
    return signal_memory._advance(states, {policy[e] for e in events}, active, resume)


def score(capture, schedule, rule, policy, history=None):
    """Return a mask of forced levels, or None when no single history can produce all rows.

    The filtered frontier remembers prior readings. The other ignores them entirely
    so an ambiguous output cannot become independent evidence by conditioning on itself.
    """
    active = 1 << (rule["periods"] + 1)
    consistent = reachable = 1
    cursor = levels = 0
    for i, window in enumerate(schedule):
        first, end = window.choices[0].before, window.choices[-1].before
        consistent = capture.restrict(consistent, active, cursor, first)
        if not consistent:
            return None
        if i and cursor < first:
            levels |= _forced(reachable, active)
        if history is not None:
            history.append(consistent)
        accepted = possible = 0
        for option in window.choices:
            # One shared time chooses BOTH the inputs and which readings precede this update.
            prior = capture.restrict(consistent, active, first, option.before)
            after = _step(prior, option.events, policy, active, rule["resume"])
            accepted |= capture.restrict(after, active, option.before, end)
            possible |= _step(reachable, option.events, policy, active, rule["resume"])
        if not accepted:
            return None
        cursor, consistent, reachable = end, accepted, possible
    consistent = capture.restrict(consistent, active, cursor, len(capture.outputs))
    if not consistent:
        return None
    if schedule and cursor < len(capture.outputs):
        levels |= _forced(reachable, active)
    if history is not None:
        history.append(consistent)
    return levels


def _forced(states, active):
    if states == active:
        return 2
    return 0 if states & active else 1


def _predecessor(capture, window, states, target, rule, policy):
    """Trace one concrete incoming state, event and timestamp for an accepted successor."""
    active = 1 << (rule["periods"] + 1)
    first, end = window.choices[0].before, window.choices[-1].before

    def nearest(option):
        return min(option.high, max(option.low, window.nominal))

    for option in sorted(window.choices, key=lambda x: abs(nearest(x) - window.nominal)):
        if not capture.restrict(target, active, option.before, end):
            continue
        prior = capture.restrict(states, active, first, option.before)
        while prior:
            source = prior & -prior
            prior -= source
            if not option.events and source == target:
                return source, None
            for event in option.events:
                if _step(source, [event], policy, active, rule["resume"]) == target:
                    at = nearest(option)
                    return source, dict(nominal_us=window.nominal, us=at, offset_us=at - window.nominal,
                                        event=event, state=target.bit_length() - 1)
    raise ValueError("clock witness has no consistent predecessor")


def witness(capture, schedule, rule, config):
    """Reconstruct one feasible timing and independently replay the compiled controller."""
    clock = config["clock"]
    policy = {k: signal_memory._action(rule, e) for k, e in clock["events"].items()}
    history = []
    levels = score(capture, schedule, rule, policy, history)
    if levels is None:
        raise ValueError("selected clock conflicts with its evidence")
    target = history[-1] & -history[-1]
    ticks = []
    for window, states in zip(reversed(schedule), reversed(history[:-1]), strict=True):
        target, tick = _predecessor(capture, window, states, target, rule, policy)
        if tick:
            ticks.append(tick)
    ticks.reverse()
    plan = signal_memory.controller(rule, clock)
    state, output = hidden.INITIAL, 0
    releases = list(map(Decimal, clock["release_values"]))
    i = 0
    initial = []
    readings = initial
    for row in capture.outputs:
        while i < len(ticks) and ticks[i]["us"] <= row["us"]:
            tick = ticks[i]
            event, now = tick["event"], tick["us"]
            refs = signal_ticks._tick(capture.run, config, now, releases)
            if event not in refs["events"]:
                raise ValueError("clock witness uses an unavailable input")
            output = hidden.read(plan, state, event, now)
            state = hidden.advance(state, plan["actions"][event], now)
            if state[0] != tick["state"]:
                raise ValueError("clock witness failed concrete state replay")
            readings = []
            tick.update(inputs=refs["inputs"], alternatives=refs["events"], output=output, lines=readings)
            i += 1
        if output != row["level"]:
            raise ValueError("clock witness failed concrete output replay")
        readings.append(row["line"])
    return dict(run=capture.run["id"], split=capture.run["split"], initial_lines=initial,
                forced_levels=[bit for bit in (0, 1) if levels & (1 << bit)], ticks=ticks)
