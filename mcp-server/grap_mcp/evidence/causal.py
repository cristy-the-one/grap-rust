"""Concurrent projections of the FIFO, dispatch, affinity and progress rules."""

from __future__ import annotations

from collections import Counter, defaultdict

from .happens_before import HappensBefore, index_events

_TASK = {"task": str}
_OWNER = {**_TASK, "owner": str}
_ITEM = {**_TASK, "item": str}
_TRANSFER = {**_TASK, "token": str}
SCHEMAS = {
    "fifo": {"put": _ITEM, "take": _ITEM},
    "ownership": {"bind": _OWNER, "register": _OWNER, "run": _TASK},
    "after_yield": {"run": _TASK, "yield": _TASK},
    "progress": {"sleep": _TASK, "wake": _TASK, "run": _TASK},
}


def schema(kind):
    if kind not in SCHEMAS:
        raise ValueError(f"{kind} requires a timed stream or a different causal rule")
    return {**SCHEMAS[kind], "release": _TRANSFER, "acquire": _TRANSFER}


def _sample(state, message, *keys, pairs=None):
    if pairs is None:
        pairs = list(zip(keys, keys[1:]))
    return state, message, keys, pairs


def _ambiguous(graph, keys):
    # A topologically sorted subset is a chain iff every adjacent pair is ordered.
    for a, b in zip(keys, keys[1:]):
        if not graph.before(a, b):
            return a, b
    return None


def _fifo(g, events):
    puts = [k for k in events if g.nodes[k]["event"] == "put"]
    takes = [k for k in events if g.nodes[k]["event"] == "take"]
    for label, keys in (("insertions", puts), ("removals", takes)):
        if pair := _ambiguous(g, keys):
            yield _sample("inconclusive", f"Cannot establish the order of the {label}.", *pair)
            return
    overlap = False
    for i, (put, take) in enumerate(zip(puts, takes)):
        expected, actual = g.nodes[put]["item"], g.nodes[take]["item"]
        if g.before(take, put):
            yield _sample("violated", f"Removal {i + 1} precedes insertion {i + 1}.", take, put)
            return
        if expected != actual:
            # The input and output sequences are each proven chains. No merge
            # can reconcile different values at the same occurrence.
            yield _sample("violated", f"Delivery {i + 1} expected {expected}, received {actual}.", put, take)
            return
        if not g.before(put, take):
            yield _sample("inconclusive", f"Missing handoff from insertion to removal of {actual}.", put, take)
            continue
        if (i + 1 < len(puts) and g.nodes[puts[i + 1]]["item"] != expected
                and g.before(puts[i + 1], take)):
            overlap = True
        yield _sample("observed", f"Delivery {i + 1} received {actual} in order.", put, take)
    if len(takes) > len(puts):
        yield _sample("violated", "More removals than insertions on an initially empty queue.", takes[len(puts)])
    elif len(puts) > len(takes):
        yield _sample("inconclusive", "Pending items at the end of the recording.", puts[len(takes)])
    elif not overlap:
        yield _sample("not_exercised", "Need two distinct items proven pending together.")


def _ownership(g, events):
    owners, bindings = {}, {}
    for key in events:
        event = g.nodes[key]
        if event["event"] == "register":
            if key[0] in owners:
                raise ValueError(f"duplicate engine registration on {key[0]}")
            owners[key[0]] = key
        elif event["event"] == "bind":
            task = event["task"]
            if task in bindings:
                raise ValueError(f"duplicate binding for task instance {task}")
            bindings[task] = key
    for run in events:
        if g.nodes[run]["event"] != "run":
            continue
        task = g.nodes[run]["task"]
        owner, bind = owners.get(run[0]), bindings.get(task)
        if not owner or not g.before(owner, run):
            yield _sample("inconclusive", f"Need independent registration of {run[0]} before dispatch.", run)
        elif not bind:
            yield _sample("inconclusive", f"No binding for {task}.", run)
        elif not g.before(bind, run):
            yield _sample("inconclusive", f"Cannot establish a binding before dispatch of {task}.", bind, run)
        else:
            expected, actual = g.nodes[bind]["owner"], g.nodes[owner]["owner"]
            yield _sample("observed" if expected == actual else "violated",
                          f"{task} bound to {expected}, ran on {run[0]} registered to {actual}.",
                          bind, owner, run, pairs=[(bind, run), (owner, run)])


def _groups(g, events, names):
    groups = defaultdict(list)
    for k in events:
        e = g.nodes[k]
        if e["event"] in names:
            groups[e["task"]].append(k)
    yield from sorted(groups.items())


def _resume(g, events):
    for task, steps in _groups(g, events, {"run", "yield"}):
        if pair := _ambiguous(g, steps):
            yield _sample("inconclusive", f"Missing dispatch order for {task}.", *pair)
            continue
        for i, pause in enumerate(steps):
            if g.nodes[pause]["event"] != "yield":
                continue
            if (not i or g.nodes[steps[i - 1]]["event"] != "run" or steps[i - 1][0] != pause[0]):
                yield _sample("inconclusive", f"No preceding dispatch of {task} on the yielding worker.", pause)
            elif i + 1 == len(steps) or g.nodes[steps[i + 1]]["event"] != "run":
                yield _sample("inconclusive", f"Missing resume of {task}.", pause)
            else:
                resume = steps[i + 1]
                yield _sample("observed" if pause[0] == resume[0] else "violated",
                              f"{task} yielded on {pause[0]} and resumed on {resume[0]}.",
                              steps[i - 1], pause, resume)


def _progress(g, events):
    # For each sleep, the first later dispatch of a different task on that
    # worker suffices. All subsequent local dispatches happen after it.
    recent, intervening = {}, {}
    for k in reversed(events):
        e, worker = g.nodes[k], k[0]
        if e["event"] == "run":
            recent[worker] = [k] + [r for r in recent.get(worker, []) if g.nodes[r]["task"] != e["task"]][:1]
        elif e["event"] == "sleep":
            intervening[k] = next((r for r in recent.get(worker, []) if g.nodes[r]["task"] != e["task"]), None)
    for task, steps in _groups(g, events, {"sleep", "wake"}):
        if pair := _ambiguous(g, steps):
            yield _sample("inconclusive", f"Missing sleep/wake order for {task}.", *pair)
            continue
        if len(steps) % 2 or any(g.nodes[k]["event"] != ("wake" if i % 2 else "sleep")
                                 for i, k in enumerate(steps)):
            yield _sample("inconclusive", f"Need complete sleep/wake pairs for {task}.", steps[-1])
            continue
        for start, wake in zip(steps[::2], steps[1::2]):
            other = intervening[start]
            if other and g.before(other, wake):
                yield _sample("observed", f"{g.nodes[other]['task']} ran on {start[0]} while {task} slept.",
                              start, other, wake)
            elif other and not g.before(wake, other):
                yield _sample("inconclusive", "Cannot order the other dispatch against wake.", start, other, wake)
            else:
                yield _sample("inconclusive", "No intervening dispatch. Runnable work is unknown.", start, wake)


_MONITORS = {"fifo": _fifo, "ownership": _ownership, "after_yield": _resume, "progress": _progress}
_PRIORITY = ("violated", "inconclusive", "not_exercised", "observed")


def replay(rule, stream):
    kind = rule["kind"]
    nodes, releases, acquires = index_events(stream["events"], schema(kind), stream["lost"])
    stats = dict(workers=len({key[0] for key in nodes}), handoffs=len(releases.keys() & acquires.keys()))
    if stream["lost"]:
        return dict(stats, state="inconclusive", reason=f"Capture reports {stream['lost']} lost events.")
    graph = HappensBefore(nodes, releases, acquires)
    unmatched = releases.keys() ^ acquires.keys()
    if unmatched:
        return dict(stats, state="inconclusive", reason=f"Unpaired handoff token {min(unmatched)}.")
    events = [key for key in graph.order if nodes[key]["event"] not in ("release", "acquire")]
    counts, witnesses = Counter(), {}
    for sample in _MONITORS[kind](graph, events):
        state = sample[0]
        counts[state] += 1
        if state not in witnesses:
            witnesses[state] = graph.witness(*sample)
    if not witnesses:
        witnesses["not_exercised"] = graph.witness(*_sample("not_exercised", "No qualifying events."))
    ordered = [witnesses[state] for state in _PRIORITY if state in witnesses]
    return dict(stats, state=ordered[0]["state"], counts=dict(counts), witnesses=ordered)
