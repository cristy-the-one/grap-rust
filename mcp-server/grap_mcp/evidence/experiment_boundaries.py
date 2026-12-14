"""Narrow a directly observed change on an integer grid. No monotonicity assumption."""

from .decision_cases import _scalar
from .decision_uncertainty import Evidence
from .invention import identifier, price


def validate(spec, profile):
    items = profile.get("boundaries", [])
    if not isinstance(items, list) or len(items) > 16:
        raise ValueError("use at most 16 boundaries")
    seen = set()
    for item in items:
        if not isinstance(item, dict) or set(item) - {"step"} != {"base", "edit", "cost"}:
            raise ValueError("a boundary needs base, edit, cost and optionally step")
        keys = item["base"], item["edit"]
        if not all(isinstance(k, str) and k in spec["cases"] for k in keys) or frozenset(keys) in seen:
            raise ValueError("boundary endpoints must be listed and each pair unique")
        seen.add(frozenset(keys))
        a, b = [spec["cases"][k]["inputs"] for k in keys]
        fields = [k for k in a if _scalar(a[k]) != _scalar(b[k])]
        if len(fields) != 1 or any(type(c[fields[0]]) is not int for c in (a, b)):
            raise ValueError("boundary endpoints must differ in one integer field")
        field, step = fields[0], item.get("step", 1)
        if type(step) is not int or step <= 0 or (b[field] - a[field]) % step:
            raise ValueError("a positive integer step must divide the boundary span")
        price(item["cost"])


def _answers(spec, assessment, cases, extra):
    """Model predictions cannot supply a bracket endpoint."""
    rows = assessment["observations"] + extra
    if "uncertainty" not in spec:
        return {r["case"]: r["answer"] for r in rows if r["answer"] is not None}
    data = Evidence(dict(spec, cases=cases), rows)
    # Off-catalog acquisitions have fresh, disjoint sources. Even the best explanation
    # must spend these faults in addition to those required on the original cases.
    minimum = assessment["uncertainty"]["minimum_faults"]
    for key in cases.keys() - spec["cases"].keys():
        minimum += min(mask.bit_count() for mask in data.bad[key].values())
    if minimum > data.limit:
        return None
    return {key: values[0] for key in cases if len(values := data.plausible(key)) == 1}


def _line(item, cases, exclude, answers, available):
    a, b = [cases[item[k]]["inputs"] for k in ("base", "edit")]
    field = next(k for k in a if _scalar(a[k]) != _scalar(b[k]))
    first, last = sorted((a[field], b[field]))
    step = item.get("step", 1)
    result = dict(base=item["base"], edit=item["edit"], field=field, step=step)

    def matches(inputs):
        return all(_scalar(a[k]) == _scalar(v) for k, v in inputs.items() if k != field)

    known = {}
    for key, case in cases.items():
        inputs = case["inputs"]
        x = inputs[field]
        if type(x) is int and first <= x <= last and (x - first) % step == 0 and matches(inputs):
            known[x] = key

    evidence = [dict(value=x, case=k, answer=answers[k]) for x, k in sorted(known.items()) if k in answers]
    edges = [(l, r) for l, r in zip(evidence, evidence[1:]) if l["answer"] != r["answer"]]
    if not edges:
        missing = [k for k in (item["base"], item["edit"]) if k not in answers]
        if not missing:
            return dict(result, state="unbracketed"), None
        options = [(cases[k].get("cost", 1), k) for k in missing if cases[k].get("cost", 1) is not None]
        if len(options) < len(missing):
            return dict(result, state="blocked"), None
        cost, key = min(options)
        return dict(result, state="endpoint"), dict(case=key, cost=cost, inputs=cases[key]["inputs"])

    bans = [r for r in exclude if matches(r)]
    forbidden = None if any(field not in r for r in bans) else {_scalar(r[field]) for r in bans}
    fallback = None
    for low, high in sorted(edges, key=lambda pair: pair[1]["value"] - pair[0]["value"]):
        bracket, trial = _narrow(low, high, result, known, forbidden, cases, item, available)
        if bracket["state"] == "located" or trial and trial["cost"] <= available:
            return bracket, trial
        if fallback is None or trial and not fallback[1]:
            fallback = bracket, trial
    return fallback


def _narrow(low, high, line, known, forbidden, cases, item, available):
    field, step = line["field"], line["step"]
    start, end = low["value"], high["value"]
    result = dict(line, low=low, high=high, intervals=(end - start) // step)
    if end - start == step:
        return dict(result, state="located"), None
    if forbidden is None:
        return dict(result, state="blocked"), None

    # Visit existing points and at most two new points near the midpoint. Each
    # skipped point has a specific exclusion or listed case, even over huge spans.
    options = []
    for x, key in known.items():
        cost = cases[key].get("cost", 1)
        if start < x < end and cost is not None:
            options.append((max(x - start, end - x), cost, x, key))
    mid = start + result["intervals"] // 2 * step
    for x, delta in ((mid, -step), (mid + step, step)):
        while start < x < end:
            if x not in known and _scalar(x) not in forbidden:
                options.append((max(x - start, end - x), item["cost"], x, None))
                break
            x += delta
    if not options:
        return dict(result, state="blocked"), None
    feasible = [option for option in options if option[1] <= available]
    span, cost, x, key = min(feasible or options)
    inputs = {**cases[item["base"]]["inputs"], field: x}
    if not key:
        key = identifier(inputs)
        if key in cases:
            raise ValueError("boundary experiment identifier collision")
    result.update(state="narrow", worst_intervals=span // step)
    return result, dict(case=key, cost=cost, inputs=inputs, control=low["case"], field=field)


def plan(spec, profile, assessment, history, available):
    cases = dict(spec["cases"])
    extra = []
    for h in history:
        if h.get("direct_only"):
            cases[h["case"]] = dict(inputs=h["request"]["inputs"], cost=h["cost"])
            extra.append(h["reading"])
    answers = _answers(spec, assessment, cases, extra)
    if answers is None:
        return [], dict(state="conflict", reason="The boundary readings exceed the shared fault allowance.")
    results, choices = [], []
    for item in profile["boundaries"]:
        result, trial = _line(item, cases, profile.get("exclude", []), answers, available)
        results.append(result)
        if trial:
            choices.append(dict(trial, boundary=result, purpose="locate",
                                direct_only=trial["case"] not in spec["cases"]))
    if choices:
        choice = min(choices, key=lambda t: t["cost"])
        if choice["cost"] > available:
            return results, dict(state="budget", case=choice["case"], cost=choice["cost"],
                                 reason="The next boundary test exceeds the remaining budget.")
        return results, dict(choice, state="waiting")
    if any(r["state"] == "blocked" for r in results):
        return results, dict(state="blocked", reason="No permitted measurement can narrow this interval further.")
    if any(r["state"] == "unbracketed" for r in results):
        return results, dict(state="unbracketed", reason="The measured points agree. An intervening change is still possible.")
    return results, dict(state="resolved", reason="Each requested interval contains adjacent readings with different answers.")
