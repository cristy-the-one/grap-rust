"""Factor the timed search into mode partitions, clock histories and response tables."""

from itertools import product

from . import timed


MAX_CLOCKS = 512
MAX_MODES = 128
MAX_WORK = 2_000_000


def _policies(rows, events, useful, *, mode):
    """Keep the cheapest writer for each distinct vector of observed modes or ages."""
    mutable = {rows[parent - 1][1] for parent, *_ in rows if parent}
    ops = timed.MODE_ACTIONS if mode else timed.CLOCK_ACTIONS
    choices = product(*(range(len(ops)) if e in mutable else [0] for e in events))
    seen = set()
    for order in sorted(choices, key=lambda a: (sum(bool(i) for i in a), a)):
        if not mode and 1 not in order:
            continue  # An optional clock cannot start without a stamp.
        actions = dict(zip(events, (ops[i] for i in order)))
        states = [False if mode else None]
        signature = []
        for parent, event, now, _ in rows:
            before = states[parent]
            if event in useful:
                signature.append(before if mode or before is None else now - before)
            op = actions[event]
            if op == "set":
                after = True
            elif op == "clear":
                after = states[0]
            elif op == "toggle":
                after = not before
            elif op == "stamp" or (op == "refresh" and before is not None):
                after = now
            else:
                after = before
            states.append(after)
        key = tuple(signature)
        if key not in seen:
            seen.add(key)
            yield actions, key


def _fit(indices, labels, ages, clock):
    """Fit the fewest constant regions, initially switching at the first new observation."""
    table = {}
    for i in indices:
        if table.setdefault(ages[i], labels[i]) != labels[i]:
            return None
    absent = table.pop(None, None)
    if not table:
        return None
    values, cuts = [], []
    for age in sorted(table):
        if not values or values[-1] != table[age]:
            if values:
                cuts.append(age)
            values.append(table[age])
    if len(cuts) > timed.MAX_CUTS:
        return None
    rule = dict(clock=clock, cuts=cuts, values=values)
    if clock != timed.START:
        rule["absent"] = values[0] if absent is None else absent
    return rule


def fit_responses(samples, states, clocks, mode, *, probe=None):
    """Fit the least segmented response on the clocks available in this program."""
    outputs = {}
    for event, observations in samples.items():
        labels = [v for _, _, v in observations]
        if len(set(labels)) == 1:
            outputs[event] = dict(kind="constant", value=labels[0])
            continue
        if event == probe:
            by_mode = {states[p][0]: value for p, _, value in observations}
            outputs[event] = dict(kind="regions", branches=[
                dict(clock=timed.START, cuts=[], values=[by_mode[v]]) for v in (False, True)])
            continue
        ages = {timed.START: [now for _, now, _ in observations]}
        for slot in (0, 1):
            if clocks[slot]:
                ages[slot] = [None if (stamp := states[p][slot + 1]) is None else now - stamp
                              for p, now, _ in observations]

        def fit(indices):
            rules = [_fit(indices, labels, values, slot) for slot, values in ages.items()]
            return min((r for r in rules if r), key=lambda r: len(r["cuts"]), default=None)

        rule = fit(range(len(labels)))
        branches = [rule] if rule else []
        if mode:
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


def _plan(events, constants, switches, fields, assignment):
    used = sorted({r["clock"] for r in assignment.values() if r["clock"] != timed.START})
    outputs = {e: dict(kind="constant", value=v) for e, v in constants.items()}
    for event in events:
        if event in outputs:
            continue
        rules = []
        for mode in (False, True):
            rule = assignment.get((event, mode))
            if rule is not None:
                if rule["clock"] != timed.START:
                    rule = dict(rule, clock=used.index(rule["clock"]))
                if rule not in rules:
                    rules.append(rule)
        outputs[event] = dict(kind="regions", branches=rules)
    gated = any(len(out.get("branches", ())) == 2 for out in outputs.values())
    actions = {}
    for event in events:
        updates = [fields[i][0][event] for i in used]
        actions[event] = dict(mode=switches[event] if gated else "keep", clocks=updates + ["keep"] * (2 - len(used)))
    return dict(family="timed", actions=actions, outputs=outputs)


def _cost(plan):
    actions = list(plan["actions"].values())
    rules = [r for out in plan["outputs"].values() for r in out.get("branches", ())]
    writes = sum(int(a["mode"] != "keep") + sum(x != "keep" for x in a["clocks"]) for a in actions)
    clocks = len({r["clock"] for r in rules} - {timed.START})
    mode = any(a["mode"] != "keep" for a in actions)
    cuts = sum(len(r["cuts"]) for r in rules)
    return 2 * clocks + 2 * mode + cuts + len(rules), mode, clocks, writes, cuts


def search(rows, limit):
    observations = {}
    for _, event, _, value in rows:
        observations.setdefault(event, set()).add(value)
    events = sorted(observations)
    constants = {e: next(iter(v)) for e, v in observations.items() if len(v) == 1}
    useful = observations.keys() - constants.keys()
    samples = [(e, t, v) for _, e, t, v in rows if e in useful]
    labels = [v for _, _, v in samples]
    absolute = tuple(t for _, t, _ in samples)
    fields = {}
    truncated = False
    if useful:
        for i, item in enumerate(_policies(rows, events, useful, mode=False)):
            if i == MAX_CLOCKS:
                truncated = True
                break
            fields[i] = item
    modes = tried = fits = work = 0
    best = []

    def consider(assign):
        nonlocal fits
        fits += 1
        plan = _plan(events, constants, switches, fields, assign)
        if any(plan == prior for _, prior in best):
            return
        best.append((_cost(plan), plan))
        best.sort(key=lambda pair: pair[0])
        del best[limit:]

    for switches, mask in _policies(rows, events, useful, mode=True):
        if modes == MAX_MODES:
            truncated = True
            break
        modes += 1
        groups = {}
        for i, (event, _, _) in enumerate(samples):
            groups.setdefault((event, mask[i]), []).append(i)
        if modes > 1 and len(groups) == len(useful):
            continue
        # A constant branch needs no stored clock. Global time is also free.
        fixed, tasks = {}, {}
        for key, indices in groups.items():
            if len({labels[i] for i in indices}) == 1:
                fixed[key] = dict(clock=timed.START, cuts=[], values=[labels[indices[0]]])
            else:
                tasks[key] = indices
        absolute_fit = {k: _fit(idx, labels, absolute, timed.START) for k, idx in tasks.items()}
        required = {k for k in tasks if absolute_fit[k] is None}
        tried += 1
        if not required:
            consider({**fixed, **absolute_fit})
        if not tasks:
            continue
        columns = []
        for clock, (_, ages) in fields.items():
            work += len(samples)
            if work > MAX_WORK:
                break
            tried += 1
            fitted = {}
            for key, indices in tasks.items():
                rule = _fit(indices, labels, ages, clock)
                if rule is not None:
                    fitted[key] = rule
            if required <= fitted.keys():
                consider({**fixed, **absolute_fit, **fitted})
            elif fitted.keys() & required:
                columns.append(fitted)
        # Pair only writers that complement one another. Each output branch
        # reads one clock, so a pair covers the union of its fitted groups.
        for i, left in enumerate(columns):
            for right in columns[i + 1:]:
                work += 1
                if work > MAX_WORK:
                    break
                tried += 1
                if required <= left.keys() | right.keys():
                    consider({**fixed, **absolute_fit, **left, **right})
                    if left.keys() & right.keys():
                        tried += 1
                        consider({**fixed, **absolute_fit, **right, **left})
            if work > MAX_WORK:
                break
        if work > MAX_WORK:
            truncated = True
            break
    plans = []
    for rank, (_, plan) in enumerate(best, 1):
        plans.append(dict(plan, rank=rank, state="planned"))
    info = dict(clocks=len(fields), modes=modes, truncated=truncated, work=work)
    return dict(state="planned" if plans else "no_timed_fit", prefixes=len(rows), fits=fits,
                families=[dict(family="timed", tried=tried, fits=fits)], timed=info, candidates=plans)
