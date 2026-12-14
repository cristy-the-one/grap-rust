"""Separate candidate predictions or find a new controlled test of a proposed exception."""

from .decision_cases import _scalar
from .decision_uncertainty import plan_measurements


def _control(key, cases, live, data):
    """Only reuse a measured one-field neighbor on which the candidates agree."""
    inputs = cases[key]["inputs"]

    def price(k):
        return cases[k].get("cost", 1) or float("inf"), k

    for other in sorted(cases, key=price):
        case = cases[other]
        changes = [k for k, v in inputs.items() if _scalar(v) != _scalar(case["inputs"][k])]
        plausible = data.plausible(other)
        if len(changes) == 1 and all(plausible == [w.answers[other]] for w in live):
            return dict(control=other, field=changes[0])
    return {}


def _applies(rule, inputs):
    for term in rule["conditions"]:
        key, op, value = term["field"], term["op"], term["value"]
        if op == "==" and _scalar(inputs[key]) != _scalar(value):
            return False
        if (op == "<=" and inputs[key] > value) or (op == ">" and inputs[key] <= value):
            return False
    return True


def _contrast(cases, rules):
    """Break a correlation only where two rules share a baseline and replacement."""
    first = {}
    for i, rule in enumerate(rules, 1):
        parent = rule["model"], rule["before"], rule["after"], tuple(rule["changed"])
        j = first.setdefault(parent, i)
        if i == j:
            continue
        other = rules[j - 1]
        base = rule["corrected"][0]
        inputs = cases[base]["inputs"]
        fields = sorted({t["field"] for r in (other, rule) for t in r["conditions"]})
        listed = {tuple(_scalar(c["inputs"][k]) for k in inputs) for c in cases.values()}
        for field in fields:
            for _, value in dict.fromkeys(_scalar(c["inputs"][field]) for c in cases.values()):
                revised = {**inputs, field: value}
                if _applies(rule, revised) == _applies(other, revised):
                    continue
                # A listed case where the baseline predicts a different answer is not a new test.
                if tuple(_scalar(v) for v in revised.values()) in listed:
                    continue
                predictions = {str(n): r["after"] if _applies(r, revised) else r["before"]
                               for n, r in ((j, other), (i, rule))}
                return dict(contrast=dict(base=base, field=field, inputs=revised, model=rule["model"],
                                          requires=rule["before"], predictions=predictions))
        break
    return {}


def propose(cases, candidates, live, data, budget):
    if not live:
        return {}
    if len(live) > 1:
        # Distinguish whole prediction tables, even when the requested checks agree.
        plan = plan_measurements(cases, [[w.model] for w in live], live, data, budget)
        if plan["state"] == "optimal":
            plan.update(_control(plan["steps"][0]["case"], cases, live, data))
            for step in plan["steps"]:
                if "effects" in step:
                    step["hypothesis"] = step.pop("effects")[0]
        elif plan["state"] == "inseparable":
            plan["hypotheses"] = plan.pop("models")
        return dict(plan=plan)

    candidate = next(c for c in candidates if c["survives"])
    result = _contrast(cases, candidate["rules"])
    departures = {k for rule in candidate["rules"] for k in rule["changed"]}
    fresh = [(cases[k].get("cost", 1), k) for k in departures
             if cases[k].get("cost", 1) is not None and not any(data.bad[k].values())]
    if fresh:
        cost, key = min(fresh)
        result["challenge"] = dict(case=key, answer=candidate["answers"][key], cost=cost,
                                   faults_to_refute=data.limit - live[0].cost + 1,
                                   **_control(key, cases, live, data))
    return result
