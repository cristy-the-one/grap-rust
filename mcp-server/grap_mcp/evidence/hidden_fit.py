"""Identify small deterministic Mealy machines from timed input/output prefixes.

A symbol is an event and a band of delays since the previous input. Add
boundaries only to separate observations that otherwise contradict each
other. The declared model states are never passed to this module.
"""

from bisect import bisect_right
from collections import Counter, defaultdict, deque
from itertools import product

from . import hidden


MAX_WORK = 2_000_000
MAX_NODES = 512
MAX_ALPHABETS = 128


class _Limit(Exception):
    pass


def _path(rows, index):
    steps = []
    while index:
        index, event, delay, output = rows[index - 1]
        steps.append((event, delay, output))
    return steps[::-1]


def _project(rows, bands):
    """Fold histories with identical symbols. Keep raw row IDs for witnesses."""
    trie = [{}]
    parents = [None]
    projected = [0]
    for i, (p, event, delay, output) in enumerate(rows, 1):
        parent = projected[p]
        symbol = event, bisect_right(bands[event], delay)
        if symbol not in trie[parent]:
            trie[parent][symbol] = output, len(trie), i
            parents.append((parent, symbol))
            trie.append({})
        value, child, first = trie[parent][symbol]
        if value != output:
            return None, (first, i)
        projected.append(child)
    return (trie, parents), None


def _refinements(rows, conflict, gaps):
    """At least one step of this conflicting pair must acquire a new boundary."""
    left, right = (_path(rows, i) for i in conflict)
    for (event, a, _), (_, b, _) in zip(left, right, strict=True):
        low, high = sorted((a, b))
        for lo, hi in gaps[event]:
            if low < hi <= high:
                yield event, lo, hi


def _distinctions(trie, nodes, info):
    """Propagate the shortest separating suffix back from unequal edge outputs."""
    conflicts = defaultdict(int)
    suffixes = {}
    for i in reversed(range(len(nodes))):
        a = nodes[i]
        for b in nodes[i + 1:]:
            info["work"] += 1
            if info["work"] > MAX_WORK:
                raise _Limit
            shortest = None
            for symbol in trie[a].keys() & trie[b].keys():
                x, u, _ = trie[a][symbol]
                y, v, _ = trie[b][symbol]
                if x != y:
                    word = (symbol,)
                elif tail := suffixes.get((min(u, v), max(u, v))):
                    word = (symbol, *tail)
                else:
                    continue
                if shortest is None or (len(word), word) < (len(shortest), shortest):
                    shortest = word
            if shortest:
                conflicts[a] |= 1 << b
                conflicts[b] |= 1 << a
                suffixes[a, b] = shortest

    # A clique is a checkable lower bound even when it is not maximum.
    clique = []
    mask = 0
    for node in nodes:
        if conflicts[node] & mask == mask:
            clique.append(node)
            mask |= 1 << node
            if len(clique) > hidden.MAX_STATES:
                break
    return conflicts, clique, suffixes


def _witnesses(rows, trie, clique, suffixes):
    """Recover real examples, without splicing histories across merged prefixes."""
    for i, left in enumerate(clique):
        for right in clique[i + 1:]:
            suffix = suffixes[left, right]
            paths = []
            for node in (left, right):
                for symbol in suffix:
                    _, node, index = trie[node][symbol]
                paths.append([dict(event=e, after_us=d, expect=v) for e, d, v in _path(rows, index)])
            yield dict(paths=paths, length=len(suffix))


def _assignments(nodes, parents, conflicts, n, info):
    """Enumerate canonical state partitions, enforcing deterministic successors.

    An edge from a given state on a symbol can have only one destination.
    Renaming a fresh state cannot change behavior, so introduce IDs in order
    of first use. A leaf has no observed continuation and needs no variable.
    """
    state = {0: 0}
    members = [0] * n
    members[0] = 1
    targets = {}

    def visit(i, count):
        if i == len(nodes):
            if count == n:
                yield state.copy()
            return
        node = nodes[i]
        parent, symbol = parents[node]
        key = state[parent], symbol
        forced = targets.get(key)
        for choice in [forced] if forced is not None else range(min(n, count + 1)):
            info["work"] += 1
            info["tried"] += 1
            if info["work"] > MAX_WORK:
                raise _Limit
            if members[choice] & conflicts[node]:
                continue
            if forced is None:
                targets[key] = choice
            state[node] = choice
            members[choice] |= 1 << node
            yield from visit(i + 1, max(count, choice + 1))
            members[choice] ^= 1 << node
            if forced is None:
                del targets[key]

    yield from visit(1, 1)


def _complete(trie, states, bands):
    """Complete a partial transition table and disclose every default."""
    size = max(states.values()) + 1
    values, targets = {}, {}
    counts = defaultdict(Counter)
    for node, source in states.items():
        for symbol, (value, child, _) in trie[node].items():
            slot = source, symbol
            values[slot] = value
            counts[symbol][value] += 1
            if child in states:
                targets[slot] = states[child]
    outputs, actions, defaults = {}, {}, []
    for event, cuts in sorted(bands.items()):
        columns = range(len(cuts) + 1)
        responses, successors = [], []
        for source in range(size):
            known = [b for b in columns if (source, (event, b)) in values]
            result, next_ids = [], []
            for b in columns:
                key = source, (event, b)
                use = key
                if key not in targets:
                    nearest = min(known, key=lambda x: abs(x - b), default=None)
                    defaults.append(dict(state=source, event=event, band=b, copied_band=nearest))
                    use = source, (event, nearest)
                result.append(values[use] if use in values else counts[event, b].most_common(1)[0][0])
                next_ids.append(targets.get(use, source))
            responses.append(result)
            successors.append(next_ids)
        actions[event] = dict(cuts=cuts, next=successors)
        outputs[event] = dict(kind="states", values=responses)
    return dict(family="hidden", actions=actions, outputs=outputs, defaults=defaults)


def _points(axes, limit):
    width = 1
    for _, low, high in axes:
        width *= high - low + 1
    if width <= limit:
        return product(*(range(low, high + 1) for _, low, high in axes))
    # Sample both ends before interior values, without allocating a u64 range.
    corners = list(product(*((low, high) for _, low, high in axes)))
    order = [corners[0], corners[-1], *corners[1:-1]]
    for i in range(1, limit + 1):
        order.append(tuple(low + (high - low) * i // (limit + 1) for _, low, high in axes))
    # The diagonals of narrow rectangles can coincide. Fill remaining
    # slots in row order, including one extra point to flag sampling.
    for i in range(limit + 1):
        point = []
        for _, low, high in reversed(axes):
            i, offset = divmod(i, high - low + 1)
            point.append(low + offset)
        order.append(tuple(reversed(point)))
    return list(dict.fromkeys(order))[:limit + 1]


def _bands(events, axes, point):
    bands = {event: [] for event in events}
    for (event, _, _), threshold in zip(axes, point):
        bands[event].append(threshold)
    return bands


def search(prefixes, limit):
    rows, delays = [], defaultdict(set)
    for parent, event, now, label in prefixes:
        delay = now - (prefixes[parent - 1][2] if parent else 0)
        rows.append((parent, event, delay, label))
        delays[event].add(delay)
    gaps = {}
    for event, values in delays.items():
        ordered = sorted(values)
        gaps[event] = [(a + 1, b) for a, b in zip(ordered, ordered[1:])]

    info = dict(alphabets=0, work=0, tried=0, fits=0, truncated=False, sampled=False)
    candidates = []
    pending, seen = deque([()]), {()}
    best = None
    try:
        while pending:
            axes = pending.popleft()
            if best and len(axes) > best[0]:
                break
            if info["alphabets"] == MAX_ALPHABETS or info["work"] + len(rows) > MAX_WORK:
                raise _Limit
            info["alphabets"] += 1
            info["work"] += len(rows)
            bands = _bands(delays, axes, [hi for _, _, hi in axes])
            graph, conflict = _project(rows, bands)
            if conflict:
                if len(axes) < hidden.MAX_CUTS:
                    for cut in _refinements(rows, conflict, gaps):
                        more = tuple(sorted((*axes, cut)))
                        if more not in seen:
                            if len(seen) == MAX_ALPHABETS:
                                info["truncated"] = True
                                break
                            seen.add(more)
                            pending.append(more)
                continue
            trie, parents = graph
            nodes = [i for i, outgoing in enumerate(trie) if outgoing]
            if len(nodes) > MAX_NODES:
                raise _Limit
            conflicts, clique, suffixes = _distinctions(trie, nodes, info)
            bound = len(clique)
            witnesses = list(_witnesses(rows, trie, clique, suffixes))
            upper = best[1] if best else hidden.MAX_STATES
            for n in range(bound, min(len(nodes), upper) + 1):
                for states in _assignments(nodes, parents, conflicts, n, info):
                    if best != (len(axes), n):
                        best = len(axes), n
                        candidates.clear()
                        info.update(fits=0, sampled=False)
                    info["fits"] += 1
                    for point in _points(axes, limit):
                        if len(candidates) >= limit:
                            info["sampled"] = True
                            break
                        plan = _complete(trie, states, _bands(delays, axes, point))
                        candidates.append(dict(plan, states=n, lower_bound=bound, distinctions=witnesses,
                                               delay_intervals=[dict(event=e, low=a, high=b) for e, a, b in axes]))
                    if info["sampled"]:
                        break
                if best == (len(axes), n):
                    break
    except _Limit:
        info["truncated"] = True
    for rank, plan in enumerate(candidates, 1):
        plan.update(rank=rank, state="planned")
    return dict(state="planned" if candidates else "no_hidden_fit", prefixes=len(rows),
                fits=info["fits"], families=[dict(family="hidden", tried=info["tried"], fits=info["fits"])],
                hidden=info, candidates=candidates)
