"""Exact change points for ordered trials with whole-trial measurement errors."""

from collections import defaultdict


def _conflicts(runs):
    """Bit i marks an earlier trial disagreeing anywhere on a shared input prefix."""
    seen, answers = defaultdict(int), defaultdict(int)
    for i, run in enumerate(runs):
        word, conflicts = (), 0
        for key, value in zip(run["inputs"], run["outputs"], strict=True):
            word += (key,)
            conflicts |= seen[word] ^ answers[word, value]
            seen[word] |= 1 << i
            answers[word, value] |= 1 << i
        yield conflicts


def _extend(covers, bit, neighbors, old_mask, old_limit, limit):
    """Keep the minimal sets of discarded sources covering every conflict.

    Each extension either drops the new trial or drops all its still present
    opponents. A superset can always be deferred until a later conflict.
    """
    options = set()
    for discarded in covers:
        if not neighbors & ~discarded:
            options.add(discarded)
            continue
        for candidate in (discarded | bit, discarded | neighbors):
            if (candidate & old_mask).bit_count() <= old_limit and (candidate & ~old_mask).bit_count() <= limit:
                options.add(candidate)
    minimal = []
    for option in sorted(options, key=int.bit_count):
        if not any(prev & option == prev for prev in minimal):
            minimal.append(option)
    return minimal


def _intervals(old, recent, old_limit, limit):
    """Price [start, end) once, with and without the calibration at the left."""
    m, n = len(old), len(recent)
    edges = list(_conflicts([*old, *recent]))
    old_mask = (1 << m) - 1
    covers = [0]
    for i in range(m):
        covers = _extend(covers, 1 << i, edges[i], old_mask, old_limit, limit)

    def price(mask):
        return (mask >> m).bit_count(), (mask & old_mask).bit_count(), mask

    anchored = {}
    for j in range(n + 1):
        if not covers:
            break
        anchored[j] = min(covers, key=price)
        if j < n:
            covers = _extend(covers, 1 << (m + j), edges[m + j], old_mask, old_limit, limit)

    edges = [mask >> m for mask in edges[m:]]
    costs = [dict() for _ in range(n)]
    for i in range(n):
        covers = [0]
        scope = ~((1 << i) - 1)
        for j in range(i, n):
            covers = _extend(covers, 1 << j, edges[j] & scope, 0, 0, limit)
            if not covers:
                break  # Extra trials cannot make an infeasible interval feasible.
            costs[i][j + 1] = min(covers, key=lambda x: (x.bit_count(), x))
    return anchored, costs


def _offer(best, loss, cuts):
    previous = best.get(loss)
    if previous is None or (len(cuts), cuts) < (len(previous), previous):
        best[loss] = cuts


def _paths(anchored, costs, m, limit):
    """Best prefix and suffix partition for each attainable exclusion count."""
    n = len(costs)
    left, right = [dict() for _ in range(n + 1)], [dict() for _ in range(n + 1)]
    for end, mask in anchored.items():
        left[end][(mask >> m).bit_count()] = ()
    for i, row in enumerate(costs):
        for j, mask in row.items():
            price = mask.bit_count()
            for loss, cuts in left[i].items():
                if loss + price <= limit:
                    _offer(left[j], loss + price, (*cuts, i))
    right[n][0] = ()
    for i in reversed(range(n)):
        for j, mask in costs[i].items():
            price = mask.bit_count()
            for loss, cuts in right[j].items():
                if loss + price <= limit:
                    _offer(right[i], loss + price, (i, *cuts))
    return left, right


def locate(old, recent, old_limit, limit, *, price_final=False):
    """Cut i is the gap after i new trials. Calibration forms one fixed era.

    Consistency on common prefixes is necessary and sufficient without a
    state bound. The remaining transcripts themselves form a prefix tree.
    Minimize changes first. Break witness ties by loss and then cut order.
    """
    m, n = len(old), len(recent)
    anchored, costs = _intervals(old, recent, old_limit, limit)
    left, right = _paths(anchored, costs, m, limit)
    count, _, cuts = min((len(path), loss, path) for loss, path in left[n].items())
    sensitivity = [min(len(path) for loss, path in left[n].items() if loss <= b) for b in range(limit + 1)]

    # Every optimal partition splits at a cut into two optimal subproblems.
    # Joining them at that gap needs no assumption about the other cuts.
    positions = [set() for _ in cuts]
    for i in range(n):
        for a, prefix in left[i].items():
            for b, suffix in right[i].items():
                if a + b <= limit and len(prefix) + len(suffix) == count:
                    positions[len(prefix)].add(i)

    excluded = anchored[cuts[0] if cuts else n]
    for start, end in zip(cuts, (*cuts[1:], n)):
        excluded |= costs[start][end] << m
    sources = [run["source"] for i, run in enumerate([*old, *recent]) if excluded & (1 << i)]
    result = dict(minimum_changes=count, sensitivity=sensitivity, boundaries=[sorted(s) for s in positions],
                  stationarity_rejected_at=len(anchored) if n not in anchored else None,
                  current_from=max(positions[-1]) + 1 if positions else 1,
                  example=dict(cuts=list(cuts), excluded=sources))
    if price_final and count:
        # A proposed final rule must also pay for inconsistent earlier runs.
        # Retain the cheapest prefix for each feasible final cut, independent
        # of the specific suffix chosen in the example above.
        result["prefix_costs"] = [
            dict(after=i, faults=min(loss for loss, path in left[i].items() if len(path) == count - 1))
            for i in sorted(positions[-1])]
    return result
