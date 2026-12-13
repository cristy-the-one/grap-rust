"""Explore the product of a timed law and a synthesized controller, without a depth bound."""

from collections import defaultdict
from heapq import heappop, heappush
from itertools import count

from . import timed

MAX_US = 2**64 - 1
MAX_STATES = 65_536


def _enabled(guard, mode, ages, order):
    if guard["kind"] == "mode":
        return mode == guard["value"]
    slot = guard["clock"]
    if guard["kind"] == "age":
        age = ages[slot]
        if age is None:
            return False
        return age < guard["us"] if guard["op"] == "lt" else age >= guard["us"]
    if order is None:
        return False
    relative = order if slot == 0 else -order
    return relative >= 0 if guard["op"] == "ge" else relative > 0


def _timed_step(plan, memory, edge, now, caps):
    """Run on saturated ages, independently of the concrete timestamp interpreter."""
    event = edge["event"]
    action, output = plan["actions"][event], plan["outputs"][event]
    delay = edge.get("after_us", 0)
    mode = memory[0]
    ages = [None if age is None else min(age + delay, caps[i]) for i, age in enumerate(memory[1:3])]
    ordered = len(memory) == 4
    order = memory[3] if ordered else None
    if output["kind"] == "constant":
        result = output["value"]
    else:
        choices = output["branches"]
        rule = choices[-1] if mode else choices[0]
        age = now if rule["clock"] == timed.START else ages[rule["clock"]]
        if age is None:
            result = rule["absent"]
        else:
            result = rule["values"][sum(age >= cut for cut in rule["cuts"])]
    if "guard" in action and not _enabled(action["guard"], mode, ages, order):
        return result, (mode, *ages, *memory[3:])
    for i, op in enumerate(action["clocks"]):
        if op == "clear":
            ages[i] = None
        elif op == "stamp" or (op == "refresh" and ages[i] is not None):
            ages[i] = 0
    mode = {"keep": mode, "set": True, "clear": False, "toggle": not mode}[action["mode"]]
    if ordered:
        # Positive ages can both saturate. Their original order persists
        # until a write, when the fresh age is exactly zero.
        if None in ages:
            order = None
        elif 0 in ages:
            order = (ages[0] < ages[1]) - (ages[0] > ages[1])
        return result, (mode, *ages, order)
    return result, (mode, *ages)


def _step(plan, memory, edge, now, cap):
    """Advance the clock, read, then update. A saturated age stays saturated until a write."""
    family, event = plan["family"], edge["event"]
    out, action = plan["outputs"][event], plan["actions"][event]
    if family == "hidden":
        # Every event resets the clock. Only the finite state survives a step.
        band = sum(edge.get("after_us", 0) >= cut for cut in action["cuts"])
        return out["values"][memory][band], action["next"][memory][band]
    if family in ("u64", "Option<u64>") and memory is not None:
        memory = min(cap, memory + edge.get("after_us", 0))
    kind = out["kind"]
    if kind == "constant":
        actual = out["value"]
    elif kind == "flag":
        actual = out["high"] if memory else out["low"]
    elif kind == "present":
        actual = out["low"] if memory is None else out["high"]
    elif family == "Option<u64>" and memory is None:
        actual = out["absent"]
    else:
        age = now if family == "stateless" else memory
        actual = out["high"] if age >= out["cutoff"] else out["low"]

    if action == "clear":
        # Clearing a plain timestamp stores zero, so its age is time since startup.
        memory = {"bool": False, "u64": min(now, cap), "Option<u64>": None}[family]
    elif action == "set":
        memory = True
    elif action == "toggle":
        memory = not memory
    elif action == "stamp" or (action == "refresh" and memory is not None):
        memory = 0
    elif action not in ("keep", "refresh"):
        raise ValueError("unsupported state update")
    return actual, memory


def _trace(model, states, index, edge, now):
    steps = []
    while True:
        row = model["transitions"][edge]
        steps.append(dict(row, after_us=row.get("after_us", 0), us=now))
        node = states[index]
        if node["via"] is None:
            return steps[::-1]
        now = node["us"]
        index, edge = node["via"]


def explore(model, plan, limit):
    """Keep the earliest representative of each clock region to respect the u64 horizon."""
    if type(limit) is not int or not 1 <= limit <= MAX_STATES:
        raise ValueError(f"proof limit must be between 1 and {MAX_STATES}")
    family = plan["family"]
    caps = timed.limits(plan) if family == "timed" else None
    cap = max(caps.values()) if caps else max(o.get("cutoff", 0) for o in plan["outputs"].values())
    absolute = family == "stateless" or (family == "u64" and "clear" in plan["actions"].values())
    edges = defaultdict(list)
    for i, row in enumerate(model["transitions"]):
        edges[row["from"]].append((i, row))
    for options in edges.values():
        options.sort(key=lambda t: (t[1]["event"], t[1].get("after_us", 0)))

    # Equal abstract states have identical outputs and updates. Arriving earlier
    # permits at least every continuation possible from a later occurrence.
    initial = {"stateless": None, "bool": False, "u64": 0, "Option<u64>": None,
               "timed": timed.INITIAL, "hidden": 0}[family]
    if caps and timed.tracks_order(plan):
        initial = (*initial, None)
    horizon = caps[timed.START] if caps else cap if absolute else 0
    start = (model["initial"], initial, 0)
    distance = {start: 0}
    order = count()
    pending = [(0, next(order), start, None)]
    states = []
    checks = skipped = 0
    truncated = False
    while pending:
        time, _, key, via = heappop(pending)
        if distance[key] != time:
            continue
        control, memory, _ = key
        index = len(states)
        states.append(dict(state=control, us=time, memory=list(memory) if caps else memory, via=via))
        for number, row in edges[control]:
            now = time + row.get("after_us", 0)
            if now > MAX_US:
                skipped += 1
                continue
            checks += 1
            if caps:
                actual, updated = _timed_step(plan, memory, row, now, caps)
            else:
                actual, updated = _step(plan, memory, row, now, cap)
            if actual != row["expect"]:
                return dict(state="counterexample", states=len(states), checks=checks, overflow=skipped,
                            steps=_trace(model, states, index, number, now), actual=actual)
            if row["to"] in model["terminal"]:
                continue
            dest = (row["to"], updated, min(now, horizon))
            if dest not in distance and len(distance) == limit:
                truncated = True
                continue
            if now < distance.get(dest, MAX_US + 1):
                distance[dest] = now
                heappush(pending, (now, next(order), dest, [index, number]))
    result = dict(state="incomplete" if truncated else "closed", states=len(states), checks=checks,
                  overflow=skipped, cap_us=cap)
    if not truncated:
        result["invariant"] = states
    return result
