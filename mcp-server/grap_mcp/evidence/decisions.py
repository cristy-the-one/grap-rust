"""Compare single edits within each surviving explanation, keeping evidence separate."""

from . import decision_cases, decision_plan, paired
from .paired import effect as _effect


def _support(clauses):
    """Keep enough readings to rule out each opposing explanation. Drop redundant ones."""
    constraints = [set(group) for group in clauses]
    keep = set().union(*constraints)
    for key in sorted(keep, reverse=True):
        if all(len(group) > 1 for group in constraints if key in group):
            keep.remove(key)
            for group in constraints:
                group.discard(key)
    return sorted(keep)


def _comparison(check, models, excluded, readings, cases):
    base, edit = check["base"], check["edit"]
    transitions = {}
    for name, answers in models.items():
        if name not in excluded:
            transitions.setdefault((answers[base], answers[edit]), []).append(name)
    alternatives = [dict(before=a, after=b, models=names) for (a, b), names in transitions.items()]
    effects = {_effect(a, b) for a, b in transitions}
    effect = next(iter(effects)) if len(effects) == 1 else "depends" if effects else "unknown"
    missing = [k for k in (base, edit) if k not in readings]
    observed = None if missing else _effect(readings[base], readings[edit])
    support = []
    if observed:
        support = [base, edit]
    elif effect in ("change", "hold"):
        support = _support(keys for name, keys in excluded.items()
                           if _effect(models[name][base], models[name][edit]) != effect)
    endpoints = base, edit
    expected = [cases[k].get("expected") for k in endpoints]
    actual = [readings.get(k) for k in endpoints]
    verdict, errors = paired.evaluate(actual, expected, check.get("expect"))
    return dict(check, effect=observed or effect, alternatives=alternatives, support=support,
                basis="observed" if observed else "models" if transitions else "none",
                observed=observed, missing=missing, verdict=verdict, actual=actual, expected=expected,
                errors=[endpoints[i] if isinstance(i, int) else i for i in errors])


def _interactions(cases, checks):
    """Find one matched rectangle per pair of fields. Align even reversed edits."""
    inputs = {k: row["inputs"] for k, row in cases.items()}
    fields = list(next(iter(inputs.values())))
    values = {k: tuple((type(row[f]), row[f]) for f in fields) for k, row in inputs.items()}
    for i, context in enumerate(fields):
        examples, found = {}, set()
        for row in checks:
            field, effect = row["field"], row["effect"]
            if field == context or field in found or effect not in ("change", "hold"):
                continue
            a, b = row["base"], row["edit"]
            x, y = values[a], values[b]
            key = field, frozenset((x[:i] + x[i+1:], y[:i] + y[i+1:]))
            if key not in examples:
                examples[key] = effect, a, b
                continue
            previous, p, q = examples[key]
            if previous == effect:
                continue
            if x[fields.index(field)] != values[p][fields.index(field)]:
                a, b = b, a
            found.add(field)
            yield dict(field=field, context=context, **{previous: [p, q], effect: [a, b]})


def _plan(cases, checks, models, survivors, readings, budget):
    if not models:
        missing = dict.fromkeys(k for row in checks for k in row["missing"])
        available = [k for k in missing if cases[k].get("cost", 1) is not None]
        return dict(state="direct", cases=available, blocked=[k for k in missing if k not in available],
                    cost=sum(cases[k].get("cost", 1) for k in available))
    targets = {name: [_effect(models[name][pair["base"]], models[name][pair["edit"]]) for pair in checks]
               for name in survivors}
    tests = {}
    for key, case in cases.items():
        cost = case.get("cost", 1)
        if cost is not None and key not in readings:
            answers = {name: models[name][key] for name in survivors}
            if len(set(answers.values())) > 1:
                tests[key] = cost, answers
    plan = decision_plan.solve(targets, tests, budget=budget)
    if plan["state"] == "inseparable":
        left, right = plan["models"]
        plan["missing"] = [k for k in cases if models[left][k] != models[right][k]]
    return plan


def analyze(spec, evidence=(), *, budget=decision_plan.MAX_WORK, explain=False, holdout=()):
    """Deduce changes only when all alternatives agree on the relationship."""
    evidence, holdout = list(evidence), list(holdout)
    if holdout and not explain:
        raise ValueError("holdout readings require explanation discovery")
    all_rows = evidence + holdout
    pairs = decision_cases.validate(spec, all_rows)
    result = _assess(spec, pairs, all_rows, budget)
    if explain:
        from . import decision_discovery
        result["discovery"] = decision_discovery.search(spec, evidence, holdout, budget)
    return result


def _assess(spec, pairs, evidence, budget):
    if "uncertainty" in spec:
        from . import decision_uncertainty
        result = decision_uncertainty.assess(spec, pairs, evidence, budget)
        result["interactions"] = list(_interactions(spec["cases"], result["checks"]))
        return result
    answers_by_case = {}
    for row in evidence:
        if row["answer"] is not None:
            answers_by_case.setdefault(row["case"], set()).add(row["answer"])
    disputed = sorted(k for k, values in answers_by_case.items() if len(values) > 1)
    readings = {key: next(iter(values)) for key, values in answers_by_case.items() if len(values) == 1}
    models = spec.get("models", {})
    excluded = {}
    for name, answers in models.items():
        misses = [key for key, values in answers_by_case.items() if values != {answers[key]}]
        if misses:
            excluded[name] = misses
    survivors = [name for name in models if name not in excluded]
    checks = [_comparison(pair, models, excluded, readings, spec["cases"]) for pair in pairs]
    state = "open" if any(r["effect"] in ("depends", "unknown") for r in checks) else "resolved"
    expected = {key: case["expected"] for key, case in spec["cases"].items() if "expected" in case}
    failed = [k for k, value in expected.items() if k in readings and readings[k] != value]
    pending = dict.fromkeys(k for row in checks if row["verdict"] == "pending" for k in row["missing"])
    pending.update(dict.fromkeys(k for k in expected if k not in readings))
    result = dict(state=state, checks=checks, survivors=survivors, excluded=excluded,
                  pending=list(pending), failed_cases=failed,
                  observations=evidence, interactions=list(_interactions(spec["cases"], checks)))
    if disputed:
        result.update(state="conflict", conflict=dict(kind="readings", cases=disputed))
    elif models and not survivors:
        result.update(state="conflict", conflict=dict(kind="no_model", cases=_support(excluded.values())))
    else:
        if state == "open":
            result["plan"] = _plan(spec["cases"], checks, models, survivors, readings, budget)
        if failed or any(c["verdict"] == "failed" for c in checks):
            result["state"] = "failed"
        elif pending and state == "resolved":
            result["state"] = "pending"
    return result
