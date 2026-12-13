"""Synthesize paired timed transitions through an observable binary mode.

The mode chart constrains each clock locally. A joint execution then
resolves conditional writes, including cycles between the two clocks.
"""

from itertools import combinations, permutations, product

from . import timed, timed_fit
from .state_product import MAX_US


OFF, ON, EITHER = 1, 2, 3  # bit sets of possible pre/post modes
MAX_WORK = 3_000_000
MAX_POLICIES = 40_000
MAX_WRITES = 8


def _modes(rows, probe, active, enter, leave):
    """Propagate observed modes both up and down the prefix tree."""
    allowed = [EITHER] * (len(rows) + 1)
    allowed[0] = OFF
    for i in range(len(rows), 0, -1):
        parent, event, _, value = rows[i - 1]
        after = allowed[i]
        if not after:
            return None
        # A guard can leave the mode unchanged. The only other possible
        # successor is the target of that transition.
        if not ((event == enter and after & ON) or (event == leave and after & OFF)):
            allowed[parent] &= after
        if event == probe:
            allowed[parent] &= ON if value == active else OFF
    if not allowed[0]:
        return None
    for i, (parent, event, _, _) in enumerate(rows, 1):
        targets = ON if event == enter else OFF if event == leave else 0
        allowed[i] &= allowed[parent] | targets
        if not allowed[i]:
            return None
    return allowed


def _charts(rows, samples, mutable, info):
    # The probe itself may update the controller. It reports the *old* mode.
    probes = sorted(samples, key=lambda e: (-len(samples[e]), e))
    sites = [e for e in mutable if len(samples[e]) >= 2]
    for probe in probes:
        labels = sorted({v for _, _, v in samples[probe]})
        if len(labels) != 2:
            continue
        for enter, leave in permutations(sites, 2):
            for active in reversed(labels):
                if info["work"] + 2 * len(rows) > MAX_WORK:
                    info["truncated"] = True
                    return
                info["work"] += 2 * len(rows)
                allowed = _modes(rows, probe, active, enter, leave)
                if allowed:
                    yield probe, (enter, leave), allowed


def _effects(rows, allowed, pair, gate):
    """Determine mandatory, impossible and undecided writes from the chart."""
    effects = []
    for i, (parent, event, _, _) in enumerate(rows, 1):
        before, after = allowed[parent], allowed[i]
        if event in pair:
            target = ON if event == pair[0] else OFF
            take = None
            if not (after & target):
                take = False
            elif not (before & after):
                take = True
        elif gate and event == gate[0]:
            take = None if before == EITHER else before == (ON if gate[1] else OFF)
        else:
            take = True
        effects.append(take)
    return effects


def _columns(mutable, count):
    for sites in combinations(mutable, count):
        for ops in product(("stamp", "clear"), repeat=count):
            if "stamp" in ops:
                yield dict(zip(sites, ops))


def _feasible(rows, effects, clock, trigger, info):
    """Project necessary age constraints onto one clock, allowing unknown writes.

    A required take needs at least one possible live stamp. A required skip
    imposes no age constraint if the timer could be empty. This can admit
    spurious combinations, so no projection is accepted without joint replay.
    """
    if not any(e != trigger and op == "stamp" for e, op in clock.items()):
        return
    stamps = [{None}]
    ge_low = lt_low = 1
    ge_high = lt_high = MAX_US
    for (parent, event, now, _), take in zip(rows, effects):
        info["work"] += 1
        before = stamps[parent]
        if event == trigger and take is not None and (take or None not in before):
            live = before - {None}
            if not live:
                return
            oldest, youngest = now - min(live), now - max(live)
            if take:
                ge_high = min(ge_high, oldest)
                lt_low = max(lt_low, youngest + 1)
            else:
                ge_low = max(ge_low, youngest + 1)
                lt_high = min(lt_high, oldest)
            if ge_low > ge_high and lt_low > lt_high:
                return
        if event not in clock or take is False:
            stamps.append(before)
        else:
            written = {now if clock[event] == "stamp" else None}
            stamps.append(written if take else before | written)
    if ge_low <= ge_high:
        yield clock, "ge", (ge_low, ge_high)
    if lt_low <= lt_high:
        yield clock, "lt", (lt_low, lt_high)


def _policies(rows, mutable, pair, allowed, gate, cost, cache, info):
    """Join independently viable writers in increasing register-write count."""
    if info["work"] + len(rows) > MAX_WORK:
        info["truncated"] = True
        return
    info["work"] += len(rows)
    effects = _effects(rows, allowed, pair, gate)
    for count in range(1, cost):
        sides = []
        for trigger, size in zip(pair, (count, cost - count)):
            key = trigger, size
            if key not in cache:
                cache[key] = []
                for col in _columns(mutable, size):
                    if info["work"] + len(rows) > MAX_WORK:
                        info["truncated"] = True
                        return
                    cache[key].extend(_feasible(rows, effects, col, trigger, info))
            sides.append(cache[key])
        for a, b in product(*sides):
            if gate and gate[0] not in a[0] and gate[0] not in b[0]:
                continue
            if not any(e not in pair and op == "stamp" for col in (a[0], b[0]) for e, op in col.items()):
                continue  # Both timers would stay empty forever.
            yield tuple(zip(a, b))


def _actions(events, pair, writers, ops, gate):
    actions = {e: dict(mode="keep", clocks=[col.get(e, "keep") for col in writers]) for e in events}
    for slot, event in enumerate(pair):
        actions[event].update(mode=("set", "clear")[slot], guard=dict(kind="age", clock=slot, op=ops[slot]))
    if gate:
        actions[gate[0]]["guard"] = dict(kind="mode", value=gate[1])
    return actions


def _executions(rows, allowed, actions, bounds, info):
    """Split only at a comparison reached on this path, using exact prior stamps.

    A deferred branch resumes at its split row. Depth-first traversal keeps
    every earlier entry of the shared prefix buffer intact.
    """
    states = [timed.INITIAL] * (len(rows) + 1)
    bits = {e: 1 << i for i, e in enumerate(e for e, a in actions.items() if "guard" in a)}
    required = sum(bits.values())
    pending = [(1, bounds, 0, 0)]
    while pending:
        if info["tried"] >= MAX_POLICIES:
            info["truncated"] = True
            return
        info["tried"] += 1
        start, bounds, taken, skipped = pending.pop()
        for i in range(start, len(states)):
            if info["work"] >= MAX_WORK:
                info["truncated"] = True
                return
            info["work"] += 1
            parent, event, now, _ = rows[i - 1]
            prior, action = states[parent], actions[event]
            take = True
            if guard := action.get("guard"):
                if guard["kind"] == "mode":
                    take = prior[0] == guard["value"]
                else:
                    slot = guard["clock"]
                    stamp = prior[slot + 1]
                    take = False
                    if stamp is not None:
                        age = now - stamp
                        low, high = bounds[slot]
                        if low <= age < high:
                            info["splits"] += 1
                            later = list(bounds)
                            later[slot] = (age + 1, high)
                            pending.append((i, tuple(later), taken, skipped))
                            earlier = list(bounds)
                            earlier[slot] = (low, age)
                            bounds = tuple(earlier)
                        take = (age >= low) == (guard["op"] == "ge")
                if take:
                    taken |= bits[event]
                else:
                    skipped |= bits[event]
            current = timed.write_registers(prior, action, now) if take else prior
            if not (allowed[i] & (ON if current[0] else OFF)):
                break
            states[i] = current
        else:
            if taken == skipped == required:
                yield bounds, states.copy()


def _points(bounds, limit):
    """Cover small rectangles fully. For large ones sample opposite corners first."""
    (a, b), (c, d) = bounds
    if (b - a + 1) * (d - c + 1) <= limit:
        return list(product(range(a, b + 1), range(c, d + 1)))
    # An unbounded side has no observed upper endpoint.
    b, d = (a if b == MAX_US else b), (c if d == MAX_US else d)
    points = dict.fromkeys([(a, c), (b, d), (a, d), (b, c), ((a + b) // 2, (c + d) // 2)])
    # Fill remaining build slots without materializing either axis, even at u64::MAX.
    width = d - c + 1
    for i in range(min(limit, (b - a + 1) * width)):
        points[a + i // width, c + i % width] = None
    return list(points)[:limit]


def _plans(actions, pair, probe, bounds, outputs, limit):
    for point in _points(bounds, limit):
        writes = actions.copy()
        for event, threshold in zip(pair, point):
            writes[event] = dict(actions[event], guard=dict(actions[event]["guard"], us=threshold))
        yield dict(family="timed", actions=writes, outputs=outputs, mode_probe=probe,
                   guard_intervals_us={e: list(side) for e, side in zip(pair, bounds)})


def search(rows, limit):
    samples = {}
    for parent, event, now, value in rows:
        samples.setdefault(event, []).append((parent, now, value))
    mutable = sorted({rows[p - 1][1] for p, *_ in rows if p})
    events = sorted(samples)
    info = dict(tried=0, fits=0, work=0, splits=0, writes=0, sampled=False, truncated=False)
    charts = list(_charts(rows, samples, mutable, info))
    info["charts"] = len(charts)
    candidates = []

    def result():
        plans = [dict(p, rank=i, state="planned") for i, p in enumerate(candidates, 1)]
        return dict(state="planned" if plans else "no_composed_fit", prefixes=len(rows),
                    fits=info["fits"], families=[dict(family="composed", tried=info["tried"], fits=info["fits"])],
                    composed=info, candidates=plans)

    if info["truncated"] or not charts:
        return result()

    # Charge an additional unit for a mode-gated clock update. Each chart
    # already has one set and one clear action, with a different age test.
    searches = []
    for probe, pair, allowed in charts:
        gates = [(e, v) for e in mutable if e not in pair and len(samples[e]) >= 2 for v in (False, True)]
        searches.extend((probe, pair, allowed, gate, {}) for gate in [None, *gates])

    for cost in range(4, MAX_WRITES + 2):
        for probe, pair, allowed, gate, cache in searches:
            writes = cost - int(gate is not None)
            if not 4 <= writes <= MAX_WRITES:
                continue
            info["writes"] = max(info["writes"], writes)
            for cols, ops, box in _policies(rows, mutable, pair, allowed, gate, writes - 2, cache, info):
                actions = _actions(events, pair, cols, ops, gate)
                for bounds, states in _executions(rows, allowed, actions, box, info):
                    outputs = timed_fit.fit_responses(samples, states, cols, True, probe=probe)
                    if not outputs:
                        continue
                    info["fits"] += 1
                    (a, b), (c, d) = bounds
                    if (b - a + 1) * (d - c + 1) > limit:
                        info["sampled"] = True
                    for plan in _plans(actions, pair, probe, bounds, outputs, limit):
                        if any(p["actions"] == plan["actions"] and p["outputs"] == outputs for p in candidates):
                            continue
                        if len(candidates) == limit:
                            info["sampled"] = True
                            break
                        candidates.append(plan)
                if info["truncated"]:
                    return result()
            if info["truncated"]:
                return result()
        if candidates:
            break
    return result()
