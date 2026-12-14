"""Find a shortest single experiment by refining indistinguishable histories on each tick."""

from collections import deque
from itertools import combinations

from . import adequacy_search, hidden
from .state_product import MAX_US


MAX_MODELS = 8
MAX_NODES = 50_000


def _step(groups, tables, event):
    """Only controllers still tied on every output need their states tracked."""
    remaining = []
    for group in groups:
        parts = ([], [])
        for i, state in group:
            program = tables[i]
            out = program["outputs"][event]["values"][state][0]
            dest = program["actions"][event]["next"][state][0]
            parts[out].append((i, dest))
        remaining.extend(tuple(part) for part in parts if len(part) > 1)
    return tuple(sorted(remaining))


def _pairs(groups):
    return sum(len(group) * (len(group) - 1) // 2 for group in groups)


def _replay(word, tables, clock, remaining):
    """Replay the chosen word with the concrete trace interpreter, including resolved models."""
    states = [hidden.INITIAL] * len(tables)
    signatures = set()
    steps = []
    for i, event in enumerate(word):
        now = clock["phase_us"] + i * clock["period_us"]
        predicted, phases = {}, {}
        for j, plan in enumerate(tables):
            key = f'M{plan["rank"]}'
            predicted[key] = hidden.read(plan, states[j], event, now)
            states[j] = hidden.advance(states[j], plan["actions"][event], now)
            phases[key] = states[j][0]
        steps.append(dict(tick=i + 1, us=now, event=event, predicted=predicted, phases=phases))
    if steps:
        for key in steps[0]["predicted"]:
            signatures.add(tuple(step["predicted"][key] for step in steps))
        if len(signatures) != len(tables) - sum(len(group) - 1 for group in remaining):
            raise ValueError("the experiment failed independent controller replay")
    return steps


def _readings(steps, keys):
    """Choose a minimum set of response readings for this particular input sequence."""
    pairs = list(combinations(keys, 2))
    masks, ticks, goal = [], [], 0
    for step in steps:
        values = step["predicted"]
        mask = sum(1 << i for i, (a, b) in enumerate(pairs) if values[a] != values[b])
        if mask and mask not in masks:
            ticks.append(step["tick"])
            masks.append(mask)
            goal |= mask
    return [ticks[i] for i in adequacy_search._minimum(masks, goal)]


def _controls(steps, keys, reads):
    """With distinguishing readings fixed, cover the low/high evidence still missing."""
    missing = [(key, bit) for key in keys for bit in (0, 1)
               if not any(steps[i - 1]["predicted"][key] == bit for i in reads)]
    masks, goal = [], 0
    for row in steps:
        mask = sum(1 << i for i, (key, bit) in enumerate(missing) if row["predicted"][key] == bit)
        masks.append(mask)
        goal |= mask
    extra = [i + 1 for i in adequacy_search._minimum(masks, goal)]
    absent = [dict(rule=key, level=bit) for i, (key, bit) in enumerate(missing) if not goal & (1 << i)]
    return extra, absent


def shortest(rules, clock, compile_rule):
    """BFS over the product of controller states and the partition by observed output words."""
    size = len(rules)
    result = dict(state="unneeded", explored=0, pairs=size * (size - 1) // 2, separated=0, steps=[],
                  read_ticks=[], control_ticks=[], missing_levels=[])
    if size < 2:
        return result
    if size > MAX_MODELS:
        return dict(result, state="too_many", limit=MAX_MODELS)
    tables = [compile_rule(rule, clock) for rule in rules]
    initial = (tuple((i, 0) for i in range(size)),)
    parents = {initial: None}
    queue = deque([(initial, 0)])
    best = initial
    status = "partial"
    while queue:
        groups, depth = queue.popleft()
        if clock["phase_us"] + depth * clock["period_us"] > MAX_US:
            break
        for event in clock["events"]:
            dest = _step(groups, tables, event)
            if dest in parents:
                continue
            if len(parents) >= MAX_NODES:
                status = "limited"
                queue.clear()
                break
            parents[dest] = (groups, event)
            if _pairs(dest) < _pairs(best):
                best = dest
            if not dest:
                status = "shortest"
                queue.clear()
                break
            queue.append((dest, depth + 1))
    word = []
    node = best
    while parents[node] is not None:
        node, event = parents[node]
        word.append(event)
    steps = _replay(reversed(word), tables, clock, best)
    keys = [r["id"] for r in rules]
    reads = _readings(steps, keys)
    controls, missing = _controls(steps, keys, reads)
    return dict(result, state=status, explored=len(parents), separated=result["pairs"] - _pairs(best),
                steps=steps, read_ticks=reads, control_ticks=controls, missing_levels=missing)


def observations(steps, runs):
    """Credit only measured responses along a certain, reset-aligned experimental prefix."""
    results = [[] for _ in steps]
    for run in runs:
        for i, (step, tick) in enumerate(zip(steps, run["ticks"])):
            if tick["events"] != [step["event"]]:
                break
            results[i].extend(dict(row, run=run["id"]) for row in tick["responses"])
    return results
