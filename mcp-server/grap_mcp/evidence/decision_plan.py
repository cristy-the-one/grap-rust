"""Choose measurements by their worst total cost until the requested decisions agree."""


MAX_WORK = 250_000


class _Limit(Exception):
    pass


def _partition(labels):
    groups = {}
    for i, label in enumerate(labels):
        groups[label] = groups.get(label, 0) | 1 << i
    return groups


def solve(targets, tests, *, budget=MAX_WORK):
    """Minimax over subsets of alternatives. Each test has a cost and one answer per model."""
    names = list(targets)
    partitions = _partition(tuple(targets[name]) for name in names)
    full = (1 << len(names)) - 1
    probes = {key: (cost, _partition(answers[name] for name in names))
              for key, (cost, answers) in tests.items()}
    policy = {}
    work = 0

    def choose(group):
        nonlocal work
        if group in policy:
            return policy[group]
        if any(group & bucket == group for bucket in partitions.values()):
            return 0, None
        best = None
        for key, (cost, buckets) in probes.items():
            work += len(buckets)
            if work > budget:
                raise _Limit
            parts = [group & mask for mask in buckets.values() if group & mask]
            if len(parts) < 2:
                continue
            worst = cost + max(choose(part)[0] for part in parts)
            option = worst, cost, key
            if best is None or option < best:
                best = option
        policy[group] = best[0], best[2]
        return policy[group]

    def render(group):
        remaining = [name for i, name in enumerate(names) if group & (1 << i)]
        _, key = choose(group)
        if key is None:
            return dict(models=remaining, effects=targets[remaining[0]])
        cost, buckets = probes[key]
        return dict(models=remaining, case=key, cost=cost,
                    branches={answer: render(group & mask) for answer, mask in buckets.items() if group & mask})

    # Even all affordable tests together cannot split two identical answer vectors.
    previous = {}
    for name in names:
        signature = tuple(answers[name] for _, answers in tests.values())
        other = previous.setdefault(signature, name)
        if targets[name] != targets[other]:
            return dict(state="inseparable", models=[other, name])
    try:
        worst, _ = choose(full)
    except _Limit:
        return dict(state="limited", budget=budget)
    return dict(state="optimal", worst_cost=worst, tree=render(full), work=work)


def _experiments(tests, remaining):
    """Keep the cheapest representative of each partition and initialize fault allowances."""
    groups = {}
    for key, (cost, answers) in tests.items():
        masks = _partition(answers)
        if len(masks) > 1:
            signature = tuple(sorted(masks.values()))
            option = cost, key, masks
            if signature not in groups or option[:2] < groups[signature][:2]:
                groups[signature] = option
    probes = sorted(groups.values())
    start = [0] * (max(remaining) + 1)
    for i, left in enumerate(remaining):
        start[left] |= 1 << i
    return probes, tuple(start)


def _branches(state, masks, labels):
    for label in labels:
        match = masks.get(label, 0)
        child = tuple((current & match) | (more & ~match)
                      for current, more in zip(state, (*state[1:], 0)))
        if any(child):
            yield label, child


def affordable(targets, tests, remaining, labels, funds, *, budget=MAX_WORK):
    """Minimize worst residual disagreement within a hard spending limit.

    Compare pairs of completions with different targets. Each completion counts
    once plus its remaining fault allowance, so corroboration can make progress
    even when the first reading alone cannot eliminate any completion.
    """
    if len(targets) * (max(remaining) + 1) > 256:
        return dict(state="limited", reason="Too many alternatives for an exact adaptive plan.")
    partitions = tuple(_partition(tuple(row) for row in targets).values())
    probes, start = _experiments(tests, remaining)
    cache, work = {}, 0

    def disagreement(state):
        sizes = [sum((i + 1) * (group & layer).bit_count() for i, layer in enumerate(state))
                 for group in partitions]
        return (sum(sizes)**2 - sum(n*n for n in sizes)) // 2

    def choose(state, left):
        nonlocal work
        if (state, left) in cache:
            return cache[state, left]
        work += len(partitions)
        if work > budget:
            raise _Limit
        best = disagreement(state), 0, None
        live = sum(state)
        for cost, key, masks in probes:
            if cost > left or not best[0]:
                break
            work += len(labels)
            if work > budget:
                raise _Limit
            if any(live & mask == live for mask in masks.values()):
                continue
            worst = 0
            for _, child in _branches(state, masks, labels):
                worst = max(worst, choose(child, left - cost)[0])
                if worst >= best[0]:
                    break
            if worst < best[0]:
                best = worst, cost, key
        cache[state, left] = best
        return best

    try:
        worst, cost, key = choose(start, funds)
    except _Limit:
        return dict(state="limited", reason="Budgeted experiment search reached its work limit.")
    if key is None:
        return dict(state="budget" if probes else "inseparable",
                    reason="No affordable measurement can reduce the remaining disagreement.")
    return dict(state="partial", case=key, cost=cost, work=work,
                partial=dict(before=disagreement(start), worst_remaining=worst))


def solve_noisy(targets, tests, remaining, labels, *, budget=MAX_WORK):
    """Minimize worst total cost with repeatable tests and fresh, possibly faulty sources.

    Layer i holds the completions that can still tolerate i bad readings.
    A mismatched answer spends one unit. Every informative question strictly
    decreases the sum of remaining lives, even when no alternative is eliminated.
    """
    partitions = tuple(_partition(tuple(row) for row in targets).values())
    previous = {}
    for i, target in enumerate(targets):
        signature = tuple(answers[i] for _, answers in tests.values())
        other = previous.setdefault(signature, i)
        if targets[other] != target:
            return dict(state="inseparable", pair=[other, i])

    if len(targets) * (max(remaining) + 1) > 256:
        return dict(state="limited", reason="Too many alternatives for an exact adaptive plan.")
    probes, start = _experiments(tests, remaining)
    policy, work = {}, 0

    def choose(state):
        nonlocal work
        if state in policy:
            return policy[state][0]
        live = sum(state)
        if any(live & group == live for group in partitions):
            policy[state] = (0, None)
            return 0
        best = None
        for cost, key, masks in probes:
            if best and cost >= best[0]:
                break
            work += len(labels)
            if work > budget:
                raise _Limit
            if any(live & mask == live for mask in masks.values()):
                continue
            worst = cost
            for _, child in _branches(state, masks, labels):
                worst = max(worst, cost + choose(child))
                if best and worst >= best[0]:
                    break
            if best is None or worst < best[0]:
                best = worst, key, cost, masks
        policy[state] = best
        return best[0]

    indices, steps = {}, []

    def export(state):
        if state in indices:
            return indices[state]
        if len(steps) >= 4096:
            raise _Limit
        index = indices[state] = len(steps)
        live = sum(state)
        choice = policy[state]
        node = dict(remaining=live.bit_count(), worst_cost=choice[0])
        steps.append(node)
        if choice[1] is None:
            node["effects"] = targets[(live & -live).bit_length() - 1]
        else:
            _, key, cost, masks = choice
            node.update(case=key, cost=cost,
                        branches={label: export(child) for label, child in _branches(state, masks, labels)})
        return index

    try:
        optimum = choose(start)
        export(start)
    except _Limit:
        return dict(state="limited", reason="The adaptive search reached its work or output limit.")
    return dict(state="optimal", worst_cost=optimum, steps=steps, work=work)
