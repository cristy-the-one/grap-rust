"""Finite alternative answers with a shared bound on unreliable evidence sources."""

from bisect import bisect_left
from dataclasses import dataclass
from itertools import product
from math import prod

from . import decision_plan, paired


MAX_COMPLETIONS = 1024


def allowed(value, settings):
    labels = settings["outcomes"]
    if value is None:
        return labels
    if isinstance(value, dict):
        bounds = settings["upper_bounds"]
        start, end = (bisect_left(bounds, value[key]) for key in ("low", "high"))
        return labels[start:end + 1]
    return value if isinstance(value, list) else [value]


@dataclass(frozen=True)
class World:
    model: str | None
    answers: dict
    faults: int

    @property
    def cost(self):
        return self.faults.bit_count()


class Evidence:
    """One bit identifies a whole acquisition source, including correlated readings."""

    def __init__(self, spec, rows):
        settings = spec["uncertainty"]
        self.limit = settings.get("max_faults", 0)
        self.labels = settings["outcomes"]
        self.sources = list(dict.fromkeys(r["source"] for r in rows if r["answer"] is not None))
        ids = {s: 1 << i for i, s in enumerate(self.sources)}
        self.bad = {k: dict.fromkeys(self.labels, 0) for k in spec["cases"]}
        for row in rows:
            if row["answer"] is None:
                continue
            values = allowed(row["answer"], settings)
            for label in self.labels:
                if label not in values:
                    self.bad[row["case"]][label] |= ids[row["source"]]

    def reasons(self, mask):
        """Bound repeated source text in reports, preserving the complete set by bit index."""
        result = dict(faults=mask.bit_count(), sources=[])
        if result["faults"] > 8:
            result["source_mask"] = hex(mask)
        while mask and len(result["sources"]) < 8:
            bit = mask & -mask
            result["sources"].append(self.sources[bit.bit_length() - 1])
            mask ^= bit
        return result

    def plausible(self, key):
        return [v for v, mask in self.bad[key].items() if mask.bit_count() <= self.limit]

    def faults(self, answers):
        mask = 0
        for key, value in answers.items():
            mask |= self.bad[key][value]
        return mask

    def joint(self, base, edit):
        # Direct verification may rely only on evidence about these two cases.
        for a, first in self.bad[base].items():
            for b, second in self.bad[edit].items():
                if (first | second).bit_count() <= self.limit:
                    yield a, b

    def worlds(self, spec):
        """A missing entry allows every answer. A completion stays fixed across repeats."""
        keys = list(spec["cases"])
        count = 0
        for model, row in (spec.get("models") or {None: {}}).items():
            domains = [allowed(row.get(k), spec["uncertainty"]) for k in keys]
            count += prod(map(len, domains))
            if count > MAX_COMPLETIONS:
                raise ValueError(f"more than {MAX_COMPLETIONS} completions, narrow the missing answers")
            for values in product(*domains):
                answers = dict(zip(keys, values))
                yield World(model, answers, self.faults(answers))


def _verdict(possible, expected, relation, endpoints):
    if not possible:
        return ("pending" if relation or any(expected) else "unscored"), []
    grades = set()
    common = [0, 1, "relation"]
    for pair in possible:
        grade, errors = paired.evaluate(pair, expected, relation)
        grades.add(grade)
        common = [error for error in common if error in errors]
    # All pairs can fail without a single endpoint failing in every pair.
    verdict = next(iter(grades)) if len(grades) == 1 else "pending"
    return verdict, [endpoints[e] if isinstance(e, int) else e for e in common]


def _comparison(pair, cases, data, worlds, supported):
    base, edit = pair["base"], pair["edit"]
    expected = [cases[k].get("expected") for k in (base, edit)]
    direct = list(data.joint(base, edit))
    direct_effects = {paired.effect(*p) for p in direct}
    actual = [v[0] if len(v := data.plausible(k)) == 1 else None for k in (base, edit)]
    # Sorted by distinct sources contradicted. Each first occurrence is an exact threshold.
    witnesses, transitions = {}, {}
    for world in worlds:
        a, b = world.answers[base], world.answers[edit]
        effect = paired.effect(a, b)
        if effect not in witnesses:
            witnesses[effect] = dict(model=world.model, before=a, after=b, **data.reasons(world.faults))
        if world.cost <= data.limit:
            names = transitions.setdefault((a, b), [])
            if world.model is not None and world.model not in names:
                names.append(world.model)
    effects = {k for k, item in witnesses.items() if item["faults"] <= data.limit}
    if len(direct_effects) == 1:
        effect, basis = next(iter(direct_effects)), "bounded"
    elif len(effects) == 1:
        effect, basis = next(iter(effects)), "models" if supported else "bounded"
    else:
        effect, basis = ("depends", "models") if effects and supported else ("unknown", "none")
    verdict, errors = _verdict(direct, expected, pair.get("expect"), (base, edit))
    return dict(pair, effect=effect, basis=basis, observed=None, actual=actual, expected=expected,
                missing=[k for k, v in zip((base, edit), actual) if v is None], support=[],
                witnesses=witnesses, alternatives=[dict(before=a, after=b, models=names)
                                                    for (a, b), names in transitions.items()],
                verdict=verdict, errors=errors)


def plan_measurements(cases, targets, live, data, budget):
    """Distinguish the requested targets under the fault allowance remaining in each world."""
    tests = {k: (case.get("cost", 1), [w.answers[k] for w in live])
             for k, case in cases.items() if case.get("cost", 1) is not None}
    remaining = [data.limit - w.cost for w in live]
    plan = decision_plan.solve_noisy(targets, tests, remaining, data.labels, budget=budget)
    if plan["state"] == "inseparable":
        a, b = [live[i] for i in plan.pop("pair")]
        if a.model is not None:
            plan["models"] = [a.model, b.model]
        plan["missing"] = [k for k in cases if a.answers[k] != b.answers[k]]
    return plan


def _plan(cases, checks, live, data, budget):
    unsettled = {i: r for i, r in enumerate(checks, 1) if r["effect"] in ("unknown", "depends")}
    targets = [[paired.effect(w.answers[r["base"]], w.answers[r["edit"]]) for r in unsettled.values()]
               for w in live]
    return dict(plan_measurements(cases, targets, live, data, budget), checks=list(unsettled))


def _verification(cases, checks, pending, data, budget):
    """Settle one outstanding requirement without relying on hypotheses or other cases."""
    for i, row in enumerate(checks, 1):
        if row["verdict"] == "pending" and ("expect" in row or all(row["expected"])):
            keys = [row["base"], row["edit"]]
            direct = list(data.joint(*keys))
            targets = [[paired.evaluate(pair, row["expected"], row.get("expect"))[0]] for pair in direct]
            scope = dict(check=i)
            break
    else:
        key = next(k for k in pending if "expected" in cases[k])
        keys = [key]
        direct = [(v,) for v in data.plausible(key)]
        targets = [["passed" if v == cases[key]["expected"] else "failed"] for v, in direct]
        scope = {}
    live = []
    for values in direct:
        answers = dict(zip(keys, values, strict=True))
        live.append(World(None, answers, data.faults(answers)))
    plan = plan_measurements({k: cases[k] for k in keys}, targets, live, data, budget)
    for node in plan.get("steps", []):
        if "effects" in node:
            node["verdict"] = node.pop("effects")[0]
    return dict(plan, cases=keys, **scope)


def assess(spec, pairs, evidence, budget):
    data = Evidence(spec, evidence)
    cases, models = spec["cases"], spec.get("models", {})
    worlds = sorted(data.worlds(spec), key=lambda w: w.cost)
    live = [w for w in worlds if w.cost <= data.limit]
    closest = {}
    for world in worlds:
        if world.model is not None and world.model not in closest:
            closest[world.model] = world
    survivors = [name for name in models if closest[name].cost <= data.limit]
    excluded = {name: [k for k, v in w.answers.items() if data.bad[k][v]]
                for name, w in closest.items() if w.cost > data.limit}
    checks = [_comparison(p, cases, data, worlds, bool(models)) for p in pairs]
    pending = dict.fromkeys(k for row in checks if row["verdict"] == "pending"
                            for k in row["missing"] if "expect" in row or "expected" in cases[k])
    failed = []
    for key, case in cases.items():
        if "expected" in case:
            possible = data.plausible(key)
            if possible and case["expected"] not in possible:
                failed.append(key)
            elif len(possible) != 1:
                pending[key] = None
    uncertainty = dict(max_faults=data.limit, completions=len(worlds), remaining=len(live),
                       minimum_faults=worlds[0].cost, sources=data.sources,
                       models={k: data.reasons(w.faults) for k, w in closest.items()})
    result = dict(state="resolved", observations=evidence, checks=checks, survivors=survivors,
                  excluded=excluded, pending=list(pending), failed_cases=failed, uncertainty=uncertainty)
    if not live:
        nearest = worlds[0]
        result.update(state="conflict", conflict=dict(kind="fault_budget", model=nearest.model,
                                                      **data.reasons(nearest.faults)))
        return result
    if any(row["effect"] in ("unknown", "depends") for row in checks):
        result["state"] = "open"
        result["plan"] = _plan(cases, checks, live, data, budget)
    elif pending:
        result["state"] = "pending"
    if failed or any(row["verdict"] == "failed" for row in checks):
        result["state"] = "failed"
    if pending and result["state"] != "failed":
        result["verification"] = _verification(cases, checks, pending, data, budget)
    return result
