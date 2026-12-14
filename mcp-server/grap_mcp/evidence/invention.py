"""Compile feasible input combinations without manufacturing observations or changing the question."""

from hashlib import sha256
from itertools import product
import json
from math import prod

from . import decision_cases
from .decision_cases import _scalar


MAX_COMBINATIONS = 4096


def identity(inputs, fields=None):
    return tuple(_scalar(inputs[key]) for key in (sorted(inputs) if fields is None else fields))


def identifier(inputs):
    raw = json.dumps(inputs, sort_keys=True, allow_nan=False).encode()
    return "probe_" + sha256(raw).hexdigest()[:16]


def price(value):
    if type(value) is not int or not 1 <= value <= 10**9:
        raise ValueError("experiment cost must be a positive integer up to one billion")
    return value


def excluded(inputs, rules):
    return any(all(_scalar(inputs[k]) == _scalar(v) for k, v in rule.items()) for rule in rules)


def _projections(spec, project, fields):
    """Reuse a model's label only when the declared dependency has an unambiguous lookup."""
    models = spec.get("models", {})
    if not models or not isinstance(project, dict) or project.keys() != models.keys():
        raise ValueError("project must declare the input dependencies of every model")
    for model, names in project.items():
        if (not isinstance(names, list) or not all(isinstance(k, str) and k in fields for k in names)
                or len(set(names)) != len(names)):
            raise ValueError(f"invalid projection for {model}")
        lookup = {}
        for key, case in spec["cases"].items():
            answer = models[model].get(key)
            if isinstance(answer, list) and len(answer) == 1:
                answer = answer[0]
            if not isinstance(answer, str):
                raise ValueError(f"project requires a fixed prediction for {model} at {key}")
            point = identity(case["inputs"], names)
            if lookup.setdefault(point, answer) != answer:
                raise ValueError(f"projection for {model} contradicts its listed answers")
        yield model, (names, lookup)


def _combinations(cases, vary, fields):
    if not isinstance(vary, dict) or not vary or vary.keys() - fields:
        raise ValueError("vary must name existing input fields")
    for key, values in vary.items():
        if (not isinstance(values, list) or not 1 <= len(values) <= 256
                or len({_scalar(v) for v in values}) != len(values)):
            raise ValueError(f"vary needs 1 to 256 distinct values for {key}")
    unchanged = sorted(fields - vary.keys())
    anchors = {}
    for case in cases.values():
        inputs = case["inputs"]
        anchors.setdefault(identity(inputs, unchanged), inputs)
    if len(anchors) * prod(len(values) for values in vary.values()) > MAX_COMBINATIONS:
        raise ValueError(f"more than {MAX_COMBINATIONS} input combinations, narrow the domains")
    for inputs in anchors.values():
        for values in product(*vary.values()):
            yield {**inputs, **dict(zip(vary, values, strict=True))}


def prepare(spec, profile, initial=()):
    """Preserve the original comparisons, including those implicit in a sparse catalog."""
    if not isinstance(profile, dict) or profile.keys() - {"vary", "project", "cost", "exclude", "boundaries"}:
        raise ValueError("invalid experiment profile")
    checks = decision_cases.validate(spec, initial, before_expansion="vary" in profile)
    if not profile.get("boundaries") and "vary" not in profile:
        raise ValueError("supply vary or boundaries for experiment invention")
    fields = set(next(iter(spec["cases"].values()))["inputs"])
    rules = profile.get("exclude", [])
    if not isinstance(rules, list) or len(rules) > 64:
        raise ValueError("exclude needs at most 64 input patterns")
    for rule in rules:
        if not isinstance(rule, dict) or not rule or rule.keys() - fields:
            raise ValueError("exclude needs nonempty patterns over known fields")
        for value in rule.values():
            _scalar(value)
    cases = {k: (dict(c, cost=None) if excluded(c["inputs"], rules) else c) for k, c in spec["cases"].items()}
    active = dict(spec, cases=cases)
    # If there were no controlled edits at all, the expanded catalog must
    # supply the first one. Otherwise keep automatic comparisons unchanged.
    if checks and "checks" not in spec:
        active["checks"] = [dict(base=c["base"], edit=c["edit"]) for c in checks]
    info = dict(added=0, excluded=0, uncovered=0, existing=0)
    if "vary" not in profile:
        if "project" in profile or "cost" in profile:
            raise ValueError("project and cost apply to vary")
        return active, info
    cost = price(profile.get("cost"))
    projections = dict(_projections(spec, profile.get("project"), fields))
    models = active["models"] = {m: dict(values) for m, values in spec["models"].items()}
    known = {identity(c["inputs"]) for c in cases.values()}
    for inputs in _combinations(spec["cases"], profile["vary"], fields):
        if identity(inputs) in known:
            info["existing"] += 1
            continue
        if excluded(inputs, rules):
            info["excluded"] += 1
            continue
        predictions = {model: lookup.get(identity(inputs, names)) for model, (names, lookup) in projections.items()}
        if None in predictions.values():
            info["uncovered"] += 1
            continue
        key = identifier(inputs)
        if key in cases:
            raise ValueError(f"experiment identifier collision at {key}")
        if len(cases) == 256:
            raise ValueError("more than 256 total cases, narrow the experiment domains")
        cases[key] = dict(inputs=inputs, cost=cost)
        for model, answer in predictions.items():
            models[model][key] = answer
        info["added"] += 1
    return active, info


def describe(choice, spec, readings, original):
    """Explain a new point using only pre-trial readings and forecasts."""
    inputs = spec["cases"][choice["case"]]["inputs"]
    measured = {r["case"] for r in readings if r["answer"] is not None}
    options = []
    for key in measured:
        before = spec["cases"][key]["inputs"]
        changed = sorted(k for k in inputs if _scalar(inputs[k]) != _scalar(before[k]))
        if changed:
            options.append((len(changed), key, changed))
    details = {}
    if options:
        _, key, keys = min(options, key=lambda x: (x[1] != choice.get("control", x[1]), *x))
        details.update(reference=key, edits={k: dict(before=spec["cases"][key]["inputs"][k], after=inputs[k])
                                             for k in keys})
    predictions = list(choice["forecast"].items())
    models = spec["models"]
    separated = [(a, b) for i, (a, answers) in enumerate(predictions)
                 for b, other in predictions[:i] if set(answers).isdisjoint(other)]
    details["separated_pairs"] = len(separated)
    details["previously_tied"] = sum(all(models[a][k] == models[b][k] for k in original)
                                     for a, b in separated)
    return details
