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
