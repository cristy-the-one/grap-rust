"""Invent timed experiments that separate competing edits to a controller."""

from heapq import heappop, heappush

from . import decision_plan
from .identification_inputs import MAX_LENGTH


MAX_WORK = 250_000


def _partition(values):
    labels = {}
    return tuple(labels.setdefault(value, len(labels)) for value in values)


def groups(machines, preparations):
    """Refine the disjoint union of Mealy machines until all future outputs agree."""
    models = list(machines.values())
    size = len(models[0].rows)
    keys = tuple(models[0].rows[0])
    colors = (0,) * (size * len(models))
    while True:
        updated = _partition(tuple((row[k]["output"], colors[i * size + row[k]["to"]]) for k in keys)
                             for i, machine in enumerate(models) for row in machine.rows)
        if updated == colors:
            break
        colors = updated
    classes = {}
    for i, (name, machine) in enumerate(machines.items()):
        starts = [machine.start if p["state"] is None else p["state"] for p in preparations.values()]
        signature = tuple(colors[i * size + state] for state in starts)
        classes.setdefault(signature, []).append(name)
    return list(classes.values())


def _experiments(models, preparations, menu):
    """Keep the cheapest run for each possible partition of complete transcripts.

    A search node tracks current states and which answers have agreed so far.
    Future inputs can only refine that partition. In price order, an earlier
    visit dominates another only if it also leaves as many steps available.
    """
    queue, depth, best = [], {}, {}
    same = (0,) * len(models)
    for name, setup in preparations.items():
        starts = tuple(m.start if setup["state"] is None else setup["state"] for m in models)
        heappush(queue, (setup["cost"], 0, name, (), starts, same))
    work = 0
    while queue:
        cost, length, name, word, states, partition = heappop(queue)
        if length >= depth.get((states, partition), MAX_LENGTH):
            continue
        depth[states, partition] = length
        work += len(models) * len(menu)
        if work > MAX_WORK:
            return None
        for key, action in menu.items():
            edges = [m.rows[s][key] for m, s in zip(models, states, strict=True)]
            answers = _partition((label, e["output"]) for label, e in zip(partition, edges, strict=True))
            trial = cost + action["cost"], length + 1, name, (*word, key)
            if answers != same and (answers not in best or trial < best[answers]):
                best[answers] = trial
            if max(answers) + 1 < len(models) and length + 1 < MAX_LENGTH:
                heappush(queue, (*trial, tuple(e["to"] for e in edges), answers))
    return {(length, name, word): (cost, split)
            for split, (cost, length, name, word) in best.items()}


def choose(models, remaining, preparations, menu, funds):
    """Minimize worst total cost. Treat any unexpected transcript as one fault."""
    tests = _experiments(models, preparations, menu)
    if tests is None:
        return dict(state="limited", reason="The timed sequence search reached its work limit.")
    targets = [(i,) for i in range(len(models))]
    # Each test labels its own distinct responses from 0. The final label is
    # always available for readings that match none of the predicted vectors.
    labels = range(len(models) + 1)
    plan = decision_plan.solve_noisy(targets, tests, remaining, labels)
    if plan["state"] != "optimal":
        return dict(state="limited", reason="The adaptive experiment search reached its work limit.")
    key = plan["steps"][0]["case"]
    info = dict(worst_cost=plan["worst_cost"])
    if plan["worst_cost"] > funds:
        partial = decision_plan.affordable(targets, tests, remaining, labels, funds)
        if partial["state"] == "partial":
            key = partial["case"]
            info.update(partial=partial["partial"])
    _, name, word = key
    return dict(preparation=name, inputs=list(word), cost=tests[key][0], **info)


def contrast(left, right, preparations, menu):
    """A pair needs at most 8 × 8 states before the first difference."""
    options = _experiments([left, right], preparations, menu)
    if options:
        (_, name, word), (cost, _) = next(iter(options.items()))
        return dict(preparation=name, inputs=list(word), cost=cost)


def suggestion(machines, menu):
    """Ask about access to a state only if setting it directly would help."""
    size = len(next(iter(machines.values())).rows)
    states = {str(i): dict(state=i, cost=0) for i in range(size)}
    alternatives = groups(machines, states)
    if len(alternatives) == 1:
        return None
    left, right = alternatives[0][0], alternatives[1][0]
    if trial := contrast(machines[left], machines[right], states, menu):
        state = int(trial["preparation"])
        return dict(state=state, inputs=trial["inputs"], input_cost=trial["cost"],
                    predictions={k: machines[k].forecast(trial["inputs"], state) for k in (left, right)})
