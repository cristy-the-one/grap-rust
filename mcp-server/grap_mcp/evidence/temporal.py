"""Replay a timed or causally ordered event stream against one finite-trace rule.

Timed events share a monotonic microsecond clock. Sequence numbers break ties.
All monitor state lives inside one replay, independent of the archive and CI.
"""

from __future__ import annotations

from collections import Counter, deque

from . import causal

# Each schema is also the acquisition contract displayed by the offline review.
_SLEEP = {"sleep": {"task": str, "duration_us": int}, "wake": {"task": str}}
_OWNER = {"bind": {"task": str, "owner": str}, "run": {"task": str, "owner": str},
          "yield": {"task": str}, "finish": {"task": str}}
SCHEMAS = {
    "deadline": {"request": {"id": str}, "response": {"id": str}},
    "silence": {"arm": {}, "disarm": {}, "heartbeat": {}, "warning": {"active": bool}},
    "sleep": _SLEEP,
    "progress": {"sleep": {"task": str, "worker": str}, "wake": {"task": str},
                 "run": {"task": str, "worker": str}},
    "fifo": {"put": {"item": str}, "take": {"item": str}},
    "ownership": _OWNER,
    "after_yield": _OWNER,
    "pool": {"open": {"capacity": int}, "acquire": {"task": str, "ok": bool},
             "release": {"task": str}},
    "overflow": {"spawn": {"local_full": bool, "global_full": bool, "result": str}},
}


def schema_for(rule):
    if "ordering" not in rule:
        return SCHEMAS[rule["kind"]]
    if rule["ordering"] != "causal":
        raise ValueError("the only explicit ordering supported is causal")
    return causal.schema(rule["kind"])


def unsigned(value):
    return type(value) is int and 0 <= value < 2**63


def _events(kind, stream):
    events = stream["events"]
    if not isinstance(events, list) or not unsigned(stream["end_us"]) or not unsigned(stream["lost"]):
        raise ValueError("expected an event list, end_us and lost count")
    clock = previous = 0
    for seq, event in enumerate(events, 1):
        if not isinstance(event, dict) or type(event.get("event")) is not str:
            raise ValueError(f"invalid event at position {seq}")
        fields = SCHEMAS[kind].get(event["event"])
        if fields is None or set(event) != {"seq", "us", "event", *fields}:
            raise ValueError(f"unexpected event or fields for {kind} at position {seq}")
        if (not unsigned(event["seq"]) or event["seq"] <= previous
                or not stream["lost"] and event["seq"] != seq):
            raise ValueError(f"missing or out-of-order sequence number at position {seq}")
        previous = event["seq"]
        if not unsigned(event["us"]) or not clock <= event["us"] <= stream["end_us"]:
            raise ValueError(f"clock reversed or beyond capture end at event {seq}")
        clock = event["us"]
        for name, expected in fields.items():
            value = event[name]
            if (type(value) is not expected or (expected is str and not value.strip())
                    or (expected is int and not unsigned(value))):
                raise ValueError(f"invalid {name} at event {seq}")
    return events


def _sample(state, message, *events, **measurements):
    return dict(state=state, message=message, events=list(events), **measurements)


def _timing(events, end, rule):
    deadline = rule["kind"] == "deadline"
    key = "id" if deadline else "task"
    pending = {}
    for e in events:
        k = e[key]
        if e["event"] in ("request", "sleep"):
            if k in pending:
                raise ValueError(f"overlapping starts for {k} at event {e['seq']}")
            pending[k] = e
            continue
        if k not in pending:
            raise ValueError(f"unmatched completion for {k} at event {e['seq']}")
        start = pending.pop(k)
        elapsed = e["us"] - start["us"]
        bound = rule["limit_us"] if deadline else start["duration_us"]
        margin = bound - elapsed if deadline else elapsed - bound
        relation = "at most" if deadline else "at least"
        yield _sample("violated" if margin < 0 else "observed",
                      f"{k} took {elapsed} µs, expected {relation} {bound} µs.", start, e,
                      elapsed_us=elapsed, bound_us=bound, margin_us=margin)
    for k, start in pending.items():
        if deadline and end - start["us"] >= rule["limit_us"]:
            due = start["us"] + rule["limit_us"]
            yield _sample("violated", f"No response for {k} by {due} µs. Capture covers through {end} µs.",
                          start, due_us=due, end_us=end)
        else:
            yield _sample("inconclusive", f"{k} was still pending at {end} µs.", start, end_us=end)


def _silence(events, threshold, after_disarm=None):
    """Compare sampled warning state to time since arming or the last pulse."""
    origin = None
    stopped = None
    sampled_stop = False
    stops = 0
    seen = set()
    for e in events:
        action = e["event"]
        if action == "arm":
            if origin is not None:
                raise ValueError("already armed")
            if stopped and not sampled_stop:
                yield _sample("not_exercised", "Need a warning sample between disarm and rearm.",
                              stopped, e, phase="disarmed")
            stopped = None
            origin = e
        elif action == "disarm":
            if origin is None:
                raise ValueError("not armed")
            origin = None
            if after_disarm == "off":
                stopped, sampled_stop = e, False
                stops += 1
        elif origin is None:
            if stopped and action == "warning":
                sampled_stop = True
                active = e["active"]
                yield _sample("violated" if active else "observed",
                              f"After disarm, expected warning off, observed {'on' if active else 'off'}.",
                              stopped, e, expected=False, phase="disarmed")
            continue
        elif action == "heartbeat":
            origin = e
        else:
            elapsed = e["us"] - origin["us"]
            expected = elapsed >= threshold
            seen.add(expected)
            actual = e["active"]
            yield _sample("observed" if expected == actual else "violated",
                          f"After {elapsed:,} µs of silence, expected warning "
                          f"{'on' if expected else 'off'}, observed {'on' if actual else 'off'}.",
                          origin, e, elapsed_us=elapsed, bound_us=threshold, expected=expected,
                          phase="timeout" if expected else "before")
    if len(seen) < 2:
        yield _sample("not_exercised", "Need warning samples on both sides of the timeout while armed.")
    if after_disarm == "off" and (not stops or stopped and not sampled_stop):
        yield _sample("not_exercised", "Need a disarm followed by a warning sample.", phase="disarmed")


def _progress(events):
    # The latest two distinct tasks per worker suffice to find an intervening
    # dispatch of a different task without scanning every active sleep.
    sleeping, recent = {}, {}
    for e in events:
        task = e["task"]
        if e["event"] == "sleep":
            if task in sleeping:
                raise ValueError(f"overlapping sleeps for {task}")
            sleeping[task] = e
        elif e["event"] == "run":
            worker = e["worker"]
            recent[worker] = [e] + [r for r in recent.get(worker, []) if r["task"] != task][:1]
        else:
            if task not in sleeping:
                raise ValueError(f"unmatched wake for {task}")
            start = sleeping.pop(task)
            other = next((r for r in recent.get(start["worker"], [])
                          if r["task"] != task and r["seq"] > start["seq"]), None)
            if other:
                yield _sample("observed", f"{other['task']} ran on {start['worker']} while {task} slept.",
                              start, other, e)
            else:
                yield _sample("inconclusive", "No intervening dispatch. Runnable work is unknown.", start, e)
    for start in sleeping.values():
        yield _sample("inconclusive", "Sleep interval still open.", start)


def _fifo(events):
    # The capture starts with one known-empty queue. Compare occurrences,
    # including repeated payloads. Stop on divergence to avoid cascading errors.
    queue = deque()
    exercised = False
    for e in events:
        if e["event"] == "put":
            if queue and queue[0]["item"] != e["item"]:
                exercised = True
            queue.append(e)
            continue
        if not queue:
            yield _sample("violated", f"Received {e['item']} from an empty queue.", e)
            return
        head = queue.popleft()
        if e["item"] != head["item"]:
            yield _sample("violated", f"Expected {head['item']} at the head, received {e['item']}.", head, e)
            return
        yield _sample("observed", f"Received {e['item']} in order.", head, e)
    if queue:
        yield _sample("inconclusive", f"{len(queue)} queued items remain at capture end.", queue[0])
    elif not exercised:
        yield _sample("not_exercised", "No two distinct items awaited delivery at the same time.")


def _ownership(events, after_yield):
    bound, paused, dispatched = {}, {}, set()
    for e in events:
        task, event = e["task"], e["event"]
        if event == "bind":
            if task in bound:
                raise ValueError(f"duplicate binding for {task}")
            bound[task] = e
        elif task not in bound:
            raise ValueError(f"no owner binding for {task}")
        elif event == "yield":
            if task not in dispatched or task in paused:
                raise ValueError(f"yield without running for {task}")
            paused[task] = e
        elif event == "finish":
            if task in paused:
                raise ValueError(f"missing resume before finish for {task}")
            del bound[task]
            dispatched.discard(task)
        else:
            start = bound[task]
            dispatched.add(task)
            pause = paused.pop(task, None)
            same = start["owner"] == e["owner"]
            if not same or not after_yield or pause:
                witness = (start, pause, e) if pause else (start, e)
                yield _sample("observed" if same else "violated",
                              f"{task} bound to {start['owner']}, ran on {e['owner']}.", *witness)
    if after_yield:
        for pause in paused.values():
            yield _sample("inconclusive", "No resume before capture end.", pause)


def _pool(events):
    active = {}
    opened = blocked = freed = acquired = None
    recovered = False
    for e in events:
        if e["event"] == "open":
            if opened or e["capacity"] == 0:
                raise ValueError("expected one pool with positive capacity")
            opened = e
            continue
        if not opened:
            raise ValueError("pool must start with open")
        task = e["task"]
        if e["event"] == "release":
            if task not in active:
                raise ValueError(f"release without acquisition for {task}")
            previous = active.pop(task)
            if blocked and not freed:
                acquired, freed = previous, e
            continue
        if task in active:
            raise ValueError(f"duplicate active task {task}")
        full = len(active) == opened["capacity"]
        if e["ok"] == full:
            evidence = [opened]
            if blocked and freed:
                evidence.extend([acquired, blocked, freed])
            elif active:
                evidence.append(next(reversed(active.values())))
            reason = "Acquisition succeeded on a full pool." if full else "Acquisition failed with a free slot."
            yield _sample("violated", reason, *evidence, e, occupied=len(active), capacity=opened["capacity"])
            return
        if full:
            blocked = e
            yield _sample("observed", "The exhausted pool refused a new task.", opened, e, phase="full")
        else:
            active[task] = e
            if freed:
                yield _sample("observed", "A released slot was available again.", acquired, blocked, freed, e,
                              phase="reuse")
                recovered = True
                blocked = freed = None
    if blocked:
        yield _sample("inconclusive", "No complete release and reacquisition after exhaustion.", blocked)
    elif not recovered:
        yield _sample("not_exercised", "No acquisition was attempted while the pool was full.")


def _overflow(events):
    saw = set()
    for e in events:
        if e["result"] not in ("local", "global", "fatal"):
            raise ValueError("unknown spawn result")
        if not e["local_full"]:
            continue
        expected = "fatal" if e["global_full"] else "global"
        saw.add(expected)
        yield _sample("observed" if e["result"] == expected else "violated",
                      f"Expected {expected}, observed {e['result']}.", e, phase=expected)
    if len(saw) < 2:
        yield _sample("not_exercised", "Exercise both spill to the global queue and failure with both queues full.")


def replay(rule, stream):
    """Return bounded witnesses, retaining totals and the worst timing margin."""
    if "ordering" in rule or "ordering" in stream:
        if rule.get("ordering") != "causal" or stream.get("ordering") != "causal" or "end_us" in stream:
            raise ValueError("causal replay requires matching rule and stream ordering without end_us")
        if not unsigned(stream["lost"]) or not isinstance(stream["events"], list):
            raise ValueError("expected an event list and lost count")
        return causal.replay(rule, stream)
    kind = rule["kind"]
    events = _events(kind, stream)
    if stream["lost"]:
        return dict(state="inconclusive", counts={}, witnesses=[
            _sample("inconclusive", f"The capture reports {stream['lost']} lost events.")])
    if kind in ("sleep", "deadline"):
        samples = _timing(events, stream["end_us"], rule)
    elif kind == "silence":
        samples = _silence(events, rule["limit_us"], rule.get("after_disarm"))
    elif kind in ("ownership", "after_yield"):
        samples = _ownership(events, kind == "after_yield")
    else:
        samples = {"progress": _progress, "fifo": _fifo, "pool": _pool, "overflow": _overflow}[kind](events)
    counts, witnesses = Counter(), {}
    worst = None
    for sample in samples:
        state = sample["state"]
        counts[state] += 1
        key = (state, sample.get("phase"))
        if key not in witnesses or sample.get("margin_us", 0) < witnesses[key].get("margin_us", 0):
            witnesses[key] = sample
        if "margin_us" in sample and (worst is None or sample["margin_us"] < worst):
            worst = sample["margin_us"]
    if not counts:
        witnesses["not_exercised", None] = _sample("not_exercised", "No qualifying event pair in this stream.")
    priority = ("violated", "inconclusive", "not_exercised", "observed")
    ordered = sorted(witnesses.values(), key=lambda sample: priority.index(sample["state"]))
    return dict(state=ordered[0]["state"], counts=dict(counts), worst_margin_us=worst, witnesses=ordered)
