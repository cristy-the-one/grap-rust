"""Induce guarded responses from interview answers over checked clock regions."""

from __future__ import annotations

from collections import defaultdict

from .state_inference import _INITIAL, _advance, _read
from .state_product import MAX_US


def _edge(row):
    return row["event"], row.get("after_us", 0), row["expect"]


def _table(model):
    return {(r["from"], r["event"], r.get("after_us", 0)): r for r in model["transitions"]}


def seeds(model, answers):
    """Stop at the first missing input. Never guess its successor state."""
    edges = _table(model)
    groups = defaultdict(list)
    skipped = []
    for number, rows in answers:
        state, entry = model["initial"], None
        for i, row in enumerate(rows):
            event, delay, value = _edge(row)
            edge = edges.get((state, event, delay))
            if edge is None:
                break
            if edge["expect"] != value:
                raise ValueError("answer contradicts a declared transition")
            entry = (state, event, delay)
            state = edge["to"]
        else:
            skipped.append(dict(round=number, reason="Already covered by the selected table."))
            continue
        if state in model["terminal"]:
            skipped.append(dict(round=number, reason="The answer continues past a terminal state."))
            continue
        lead = tuple(_edge(r) for r in rows[i:-1])
        event, delay, value = _edge(rows[-1])
        groups[state, lead, event, value].append(dict(round=number, delay=delay, entry=entry))
    return groups, skipped


def _memory(plan, node):
    """Recover a representative register from a capped age in the proof."""
    if plan["family"] == "stateless":
        return 0
    age = node["memory"]
    if age is None or plan["family"] == "bool":
        return age
    return node["us"] - age


def earliest_cutoffs(code, models, invariants):
    """Find the smallest cutoff preserving every required low observation.

    Updates never depend on the result. Below the original cutoff the stored
    age in a certified region is exact. Lowering a cutoff preserves every high.
    """
    lower = {e: 1 for e, o in code["outputs"].items()
             if o["kind"] == "threshold" and o["cutoff"] > 1 and o["low"] != o["high"]}
    if not lower:
        return {}
    for key, model in models.items():
        edges = defaultdict(list)
        for r in model["transitions"]:
            event, delay, result = _edge(r)
            if event in lower and code["outputs"][event]["low"] == result:
                edges[r["from"]].append((event, delay))
        for node in invariants[key]:
            stored = _memory(code, node)
            if stored is None:
                continue
            for event, delay in edges[node["state"]]:
                now = node["us"] + delay
                if now <= MAX_US:
                    lower[event] = max(lower[event], now - stored + 1)
    return {e: v for e, v in lower.items() if v < code["outputs"][e]["cutoff"]}


def _applies(scope, state, entry):
    if scope["kind"] == "any":
        return True
    if state != scope["state"]:
        return False
    return scope["kind"] == "state" or scope["entry"] == entry


def _overlap(model, scope, lead, event, excluded):
    """Withhold a generalization if it would prescribe an excluded input."""
    edges = _table(model)
    for cut in excluded:
        word = list(zip(cut["events"], cut["delays"]))
        state, entry = model["initial"], None
        for i, (name, delay) in enumerate(word):
            if state in model["terminal"]:
                break
            if _applies(scope, state, entry) and len(word) - i <= len(lead) + 1:
                suffix = [(e, t) for e, t, _ in lead] + [(event, None)]
                if all(e == f and (d is None or t is None or d == t)
                       for (e, d), (f, t) in zip(word[i:], suffix)):
                    return True
            entry = state, name, delay
            if entry not in edges:
                break
            state = edges[entry]["to"]
    return False


def _regions(plan, scope, edges):
    """An entry guard needs every predecessor, including merged destinations."""
    entry = scope.get("entry")
    for i, node in enumerate(plan["regions"]):
        state = node["state"]
        stored, now = _memory(plan, node), node["us"]
        if scope["kind"] == "entry" and entry is not None:
            source, event, delay = entry
            if state != source or now + delay > MAX_US:
                continue
            now += delay
            stored = _advance(_INITIAL[plan["family"]], stored, plan["actions"][event], now)
            yield i, edges[entry], stored, now
        elif scope["kind"] == "entry":
            if i == 0:
                yield i, None, stored, now
        elif scope["kind"] == "any" or scope["state"] == state:
            yield i, None, stored, now


def _bad_range(plan, stored, now, lead, event, value):
    """One pre-update threshold gives at most one interval of wrong answers."""
    horizon = MAX_US - now - sum(delay for _, delay, _ in lead)
    if horizon < 0:
        return -1, None
    for name, delay, expected in lead:
        now += delay
        if _read(plan, stored, name, now) != expected:
            return horizon, (0, horizon)
        stored = _advance(_INITIAL[plan["family"]], stored, plan["actions"][name], now)
    out = plan["outputs"][event]
    if out["kind"] != "threshold" or stored is None or out["low"] == out["high"]:
        return horizon, None if _read(plan, stored, event, now) == value else (0, horizon)
    start = max(0, out["cutoff"] - (now - stored))
    if value == out["low"]:
        return horizon, (start, horizon) if start <= horizon else None
    if value == out["high"]:
        return horizon, (0, min(horizon, start - 1)) if start else None
    return horizon, (0, horizon)


def _path(plan, model, index, extra):
    rows = [extra] if extra else []
    while index:
        index, edge = plan["regions"][index]["via"]
        rows.append(model["transitions"][edge])
    return [_edge(r) for r in reversed(rows)]


def _witness(plan, model, index, extra, lead, event, delay, value):
    """Reconstruct a real history and stop at its first disagreeing output."""
    prefix = _path(plan, model, index, extra)
    stored = initial = _INITIAL[plan["family"]]
    history, now = [], 0
    for name, delta, expected in [*prefix, *lead, (event, delay, value)]:
        now += delta
        actual = _read(plan, stored, name, now)
        if actual != expected:
            if len(history) < len(prefix) or now > MAX_US:
                raise ValueError("invalid counterexample in a certified prefix")
            return dict(history=history, event=name, us=now, after_us=delta, expected=expected,
                        actual=actual, rank=plan["rank"])
        history.append(dict(event=name, us=now, after_us=delta, expect=expected))
        stored = _advance(initial, stored, plan["actions"][name], now)
    raise ValueError("the proposed counterexample did not reproduce")


def _complement(invalid, horizon):
    start = 0
    for lo, hi in sorted(invalid):
        if start < lo:
            yield start, lo - 1
        start = max(start, hi + 1)
    if start <= horizon:
        yield start, horizon


def _check(model, plans, scope, lead, event, value, excluded):
    if _overlap(model, scope, lead, event, excluded):
        return dict(scope=scope, state="excluded", intervals=[])
    invalid = set()
    horizon, count, witness = -1, 0, None
    edges = _table(model)
    for plan in plans:
        for index, extra, stored, now in _regions(plan, scope, edges):
            end, bad = _bad_range(plan, stored, now, lead, event, value)
            if end < 0:
                continue
            horizon = max(end, horizon)
            count += 1
            if bad is not None:
                invalid.add(bad)
                score = (scope["kind"] == "any" and "variant_of" in plan, now + bad[0], now, plan["rank"], index)
                if witness is None or score < witness[0]:
                    witness = score, plan, index, extra, bad[0]
    if not count:
        raise ValueError("no feasible anchor for an interview response")
    result = dict(scope=scope, regions=count, horizon=horizon, state="holds",
                  intervals=list(_complement(invalid, horizon)))
    if witness:
        _, plan, index, extra, delay = witness
        result.update(state="refuted", witness=_witness(plan, model, index, extra, lead, event, delay, value))
    return result


def induce(model, plans, answers, excluded):
    """Try all states, the observed state, then the specific entry into it."""
    groups, skipped = seeds(model, answers)
    rules, claims = [], []
    for (state, lead, event, value), origins in groups.items():
        def attempt(scope, examples, narrow):
            trial = _check(model, plans, scope, lead, event, value, excluded)
            number = len(claims) + 1
            trial.update(number=number, lead=lead, event=event, expect=value,
                         rounds=[s["round"] for s in examples])
            claims.append(trial)
            pending = list(examples)
            if trial["state"] == "holds" or narrow:
                for lo, hi in trial["intervals"]:
                    support = [s for s in examples if lo <= s["delay"] <= hi]
                    if support:
                        rules.append(dict(number=len(rules) + 1, claim=number, scope=scope, lead=lead,
                                          event=event, expect=value, lo=lo, hi=hi, horizon=trial["horizon"],
                                          rounds=[s["round"] for s in support]))
                        pending = [s for s in pending if s not in support]
            return pending

        left = attempt(dict(kind="any"), origins, False)
        if left:
            left = attempt(dict(kind="state", state=state), left, True)
        for entry in dict.fromkeys(s["entry"] for s in left):
            examples = [s for s in left if s["entry"] == entry]
            for seed in attempt(dict(kind="entry", state=state, entry=entry), examples, True):
                skipped.append(dict(round=seed["round"], reason="No common rule within the tested guards."))
    return dict(claims=claims, rules=rules, skipped=skipped)
