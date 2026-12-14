"""Choose a measurement using only the currently available evidence."""

from . import decision_plan, discovery_probes, paired
from .decision_uncertainty import Evidence, World


def _population(spec, assessment, generation):
    rows = assessment["observations"]
    if "uncertainty" not in spec:
        if not generation:
            return None, [World(k, spec["models"][k], 0) for k in assessment["survivors"]]
        labels = {a for table in spec["models"].values() for a in table.values()}
        labels.update(r["answer"] for r in rows if r["answer"] is not None)
        spec = dict(spec, uncertainty=dict(outcomes=sorted(labels)))
    data = Evidence(spec, rows)
    return data, [w for w in data.worlds(spec) if w.cost <= data.limit]


def _pick(plan, purpose):
    if plan["state"] != "optimal":
        return dict(state=plan["state"], purpose=purpose,
                    reason=plan.get("reason", "No permitted test separates the alternatives."))
    root = plan["steps"][0] if "steps" in plan else plan["tree"]
    choice = dict(case=root["case"], purpose=purpose, worst_cost=plan["worst_cost"])
    if "control" in plan:
        choice.update(control=plan["control"], field=plan["field"])
    return choice


def _direct(cases, keys):
    choices = [(cases[k].get("cost", 1), k) for k in keys if cases[k].get("cost", 1) is not None]
    if not choices:
        return dict(state="blocked", reason="The remaining cases are unavailable for measurement.")
    return dict(case=min(choices)[1], purpose="verify")


def _choose(spec, assessment, generation, challenges, data, live):
    cases = spec["cases"]
    if generation:
        options = [dict(c, survives=c["id"] in assessment["survivors"]) for c in generation["proposals"]]
        probes = discovery_probes.propose(cases, options, live, data, decision_plan.MAX_WORK)
        if "plan" in probes:
            return _pick(probes["plan"], "distinguish")
        # A proposed exception gets its own test after selection. Repeat an ambiguous
        # measurement on a fresh acquisition source until the direct evidence settles it.
        if challenges:
            key = challenges[0]["case"]
            if data.plausible(key) != [live[0].answers[key]]:
                return dict(case=key, purpose="challenge")
        elif trial := probes.get("challenge"):
            return dict(purpose="challenge", **{k: trial[k] for k in ("case", "control", "field") if k in trial})
        elif assessment["state"] == "resolved":
            return dict(state="unconfirmed", reason="No unused changed case is available to test this proposal.",
                        **probes)
    if assessment["state"] == "resolved":
        return dict(state="resolved", reason="The requested effects agree and all stated expectations passed.")
    if plan := assessment.get("plan"):
        if plan["state"] == "direct":
            return _direct(cases, plan["cases"])
        return _pick(plan, "distinguish")
    if plan := assessment.get("verification"):
        return _pick(plan, "verify")
    return _direct(cases, assessment["pending"])


def _experiments(cases, data, live):
    tests = {k: (case.get("cost", 1), [w.answers[k] for w in live])
             for k, case in cases.items() if case.get("cost", 1) is not None}
    remaining = [data.limit - w.cost if data else 0 for w in live]
    labels = data.labels if data else sorted({a for _, answers in tests.values() for a in answers})
    return tests, remaining, labels


def _within_budget(cases, assessment, generation, data, live, available, targets):
    if generation:
        targets = [[w.model] for w in live]
    elif targets is None:
        targets = [[paired.effect(w.answers[c["base"]], w.answers[c["edit"]]) for c in assessment["checks"]
                    if c["effect"] in ("unknown", "depends")] for w in live]
    plan = decision_plan.affordable(targets, *_experiments(cases, data, live), available)
    if plan["state"] == "partial":
        return dict(case=plan["case"], purpose="distinguish", partial=plan["partial"])
    return plan


def next_step(spec, assessment, generation, challenges, available, invented=()):
    """Keep the live predictions available if a boundary search needs a listed point."""
    data, live = _population(spec, assessment, generation)
    choice = _choose(spec, assessment, generation, challenges, data, live)
    cases = spec["cases"]
    # Once the original checks agree, distinguish only genuinely different
    # predictions over the new domain. Equivalent names need no experiment.
    targets = None
    if invented and not generation and choice.get("state") == "resolved" and len(live) > 1:
        targets = [tuple(w.answers[k] for k in invented) for w in live]
        if len(set(targets)) > 1:
            plan = decision_plan.solve_noisy(targets, *_experiments(cases, data, live))
            choice = _pick(plan, "distinguish")
    if choice.get("purpose") == "distinguish" and (choice.get("state") == "inseparable"
                                                  or choice.get("worst_cost", 0) > available):
        choice = _within_budget(cases, assessment, generation, data, live, available, targets)
    # A pending direct check can still be worthwhile when a diagnostic is too expensive.
    if assessment["pending"] and (choice.get("state") in ("budget", "inseparable")
                                  or "case" in choice and cases[choice["case"]].get("cost", 1) > available):
        direct = _direct(cases, assessment["pending"])
        if "case" in direct and cases[direct["case"]].get("cost", 1) <= available:
            choice = direct
    if "case" not in choice:
        return choice, live
    key = choice["case"]
    cost = cases[key].get("cost", 1)
    if cost > available:
        return dict(state="budget", reason="The next test exceeds the remaining budget.", case=key, cost=cost), live
    return dict(choice, state="waiting", cost=cost), live


def forecast(live, key):
    forecasts = {}
    for w in live:
        if w.model is None:
            continue
        answers = forecasts.setdefault(w.model, [])
        if w.answers[key] not in answers:
            answers.append(w.answers[key])
    return forecasts
