"""Infer sparse conditional register updates from labelled event prefixes."""

from itertools import combinations, product

from . import timed, timed_fit


MAX_WRITES = 4
MAX_WORK = 2_000_000
MAX_POLICIES = 40_000


def _writers(events, mutable, count):
    """Enumerate by write count. Exchanging the two clock names adds no behavior."""
    slots = list(product(mutable, (0, 1, 2)))
    for chosen in combinations(slots, count):
        registers = {i for _, i in chosen}
        if 1 in registers and 0 not in registers:
            continue
        options = [timed.MODE_ACTIONS[1:] if i == 2 else timed.CLOCK_ACTIONS[1:] for _, i in chosen]
        for ops in product(*options):
            columns = [tuple((e, op) for (e, j), op in zip(chosen, ops) if i == j) for i in range(3)]
            if columns[1] and columns[0] >= columns[1]:
                continue
            if any(col and not any(op == "stamp" for _, op in col) for col in columns[:2]):
                continue
            if columns[2] and all(op == "clear" for _, op in columns[2]):
                continue
            actions = {e: dict(mode="keep", clocks=["keep", "keep"]) for e in events}
            for (event, i), op in zip(chosen, ops):
                if i == 2:
                    actions[event]["mode"] = op
                else:
                    actions[event]["clocks"][i] = op
            yield actions, columns


def _guards(event, columns, action):
    if columns[2]:
        for value in (True, False):
            yield dict(kind="mode", value=value)
    # A clock tested before the write must have a way to become live.
    live = [i for i in (0, 1) if any(e != event and op == "stamp" for e, op in columns[i])]
    # A comparison with a clock already requires it to be live. Refresh
    # and stamp are identical in that case, so keep only stamp.
    if len(live) == 2 and "refresh" not in action["clocks"]:
        for i, op in product(live, ("gt", "ge")):
            yield dict(kind="order", clock=i, op=op)
    for i, op in product(live, ("ge", "lt")):
        if action["clocks"][i] != "refresh":
            yield dict(kind="age", clock=i, op=op, us=1)


def _simulate(rows, actions, event, guard):
    """Find the entire interval giving this execution, including feedback.

    All comparisons on this path stay unchanged until the first observed
    age at or above the trial threshold is crossed. Then replay from reset.
    """
    states, outcomes, last = [timed.INITIAL], set(), None
    for parent, name, now, _ in rows:
        prior = states[parent]
        if name == event:
            if guard["kind"] == "age":
                stamp = prior[guard["clock"] + 1]
                if stamp is not None and now - stamp >= guard["us"]:
                    last = min(last, now - stamp) if last is not None else now - stamp
            take = timed.enabled(guard, prior, now)
            outcomes.add(take)
            if not take:
                states.append(prior)
                continue
        states.append(timed.write_registers(prior, actions[name], now))
    return states if len(outcomes) == 2 else None, last


def _responses(samples, states, columns):
    """Fit the least segmented response on the clocks available in this program."""
    outputs = {}
    for event, observations in samples.items():
        labels = [v for _, _, v in observations]
        if len(set(labels)) == 1:
            outputs[event] = dict(kind="constant", value=labels[0])
            continue
        ages = {timed.START: [now for _, now, _ in observations]}
        for slot in (0, 1):
            if columns[slot]:
                ages[slot] = [None if (stamp := states[p][slot + 1]) is None else now - stamp
                              for p, now, _ in observations]

        def fit(indices):
            rules = [timed_fit._fit(indices, labels, values, slot) for slot, values in ages.items()]
            return min((r for r in rules if r), key=lambda r: len(r["cuts"]), default=None)

        rule = fit(range(len(labels)))
        branches = [rule] if rule else []
        if columns[2]:
            groups = [[], []]
            for i, (p, _, _) in enumerate(observations):
                groups[states[p][0]].append(i)
            if all(groups):
                pair = [fit(indices) for indices in groups]
                if all(pair) and (not rule or sum(len(r["cuts"]) for r in pair) + 1 < len(rule["cuts"])):
                    branches = pair
        if not branches:
            return None
        outputs[event] = dict(kind="regions", branches=branches)
    return outputs


def _live(outputs, action, guard, columns):
    """Keep only writes that can influence an observation or its enabling condition."""
    used = {r["clock"] for out in outputs.values() for r in out.get("branches", ())}
    if any(len(out.get("branches", ())) == 2 for out in outputs.values()):
        used.add(2)
    if not any(i in used and op != "keep" for i, op in enumerate([*action["clocks"], action["mode"]])):
        return False
    if guard["kind"] == "order":
        used.update((0, 1))
    else:
        used.add(guard.get("clock", 2))
    return all(not col or i in used for i, col in enumerate(columns))


def _thresholds(guard, last, limit):
    if last is None:
        return [guard]
    low = guard["us"]
    # Guard constants change future state. Each sampled value is a distinct
    # program and has to pass its own proof, even inside a training gap.
    if last - low + 1 <= limit:
        values = range(low, last + 1)
    else:
        values = (low, last)
    return [dict(guard, us=t) for t in values]


def search(rows, limit):
    samples = {}
    for parent, event, now, value in rows:
        samples.setdefault(event, []).append((parent, now, value))
    events = sorted(samples)
    mutable = sorted({rows[p - 1][1] for p, *_ in rows if p})
    candidates = []
    info = dict(tried=0, fits=0, work=0, truncated=False, writes=0)

    def result():
        plans = [dict(plan, rank=i, state="planned") for i, (_, plan) in enumerate(candidates, 1)]
        return dict(state="planned" if plans else "no_guarded_fit", prefixes=len(rows),
                    fits=info["fits"], families=[dict(family="guarded", tried=info["tried"], fits=info["fits"])],
                    guarded=info, candidates=plans)

    for count in range(1, MAX_WRITES + 1):
        info["writes"] = count
        for actions, columns in _writers(events, mutable, count):
            for event in mutable:
                action = actions[event]
                if len(samples[event]) < 2 or (action["mode"] == "keep" and action["clocks"] == ["keep", "keep"]):
                    continue
                for guard in _guards(event, columns, action):
                    while True:
                        if info["work"] + len(rows) > MAX_WORK or info["tried"] == MAX_POLICIES:
                            info["truncated"] = True
                            return result()
                        info["work"] += len(rows)
                        info["tried"] += 1
                        states, last = _simulate(rows, actions, event, guard)
                        outputs = _responses(samples, states, columns) if states else None
                        if outputs and _live(outputs, action, guard, columns):
                            info["fits"] += 1
                            for choice in _thresholds(guard, last, limit):
                                writes = dict(actions)
                                writes[event] = dict(action, guard=choice)
                                plan = dict(family="timed", actions=writes, outputs=outputs)
                                if guard["kind"] == "age":
                                    plan["guard_interval_us"] = [guard["us"], last if last is not None else 2**64 - 1]
                                candidates.append(((count, timed_fit._cost(plan)), plan))
                                candidates.sort(key=lambda pair: pair[0])
                                del candidates[limit:]
                        if last is None or last == 2**64 - 1:
                            break
                        guard = dict(guard, us=last + 1)
        if len(candidates) == limit:
            break
    return result()
