"""Finite cases and controlled edits. Validate the whole question before using any answers."""

from itertools import combinations
from math import isfinite
import re

from . import paired


_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,63}")
MAX_CHECKS = 1024
MAX_SAMPLES = 4096


def _name(value):
    if not isinstance(value, str) or not _NAME.fullmatch(value):
        raise ValueError("use short identifiers starting with a letter")


def _text(value, label, size=256):
    if not isinstance(value, str) or not value.strip() or len(value) > size or not value.isprintable():
        raise ValueError(f"{label} must be a nonempty single line of up to {size} characters")


def _scalar(value):
    if type(value) is str:
        _text(value, "input")
    elif not (type(value) in (bool, int) or type(value) is float and isfinite(value)):
        raise ValueError("inputs must be finite scalar values")
    return type(value), value


def _inputs(cases):
    if not isinstance(cases, dict) or not 2 <= len(cases) <= 256:
        raise ValueError("provide 2 to 256 cases")
    seen, keys = set(), None
    for name, case in cases.items():
        _name(name)
        if not isinstance(case, dict) or set(case) - {"inputs", "cost", "expected"}:
            raise ValueError(f"invalid case {name}")
        inputs = case.get("inputs")
        if not isinstance(inputs, dict) or not 1 <= len(inputs) <= 64:
            raise ValueError(f"{name} needs 1 to 64 named inputs")
        if keys is None:
            keys = list(inputs)
            for key in keys:
                _name(key)
        if inputs.keys() != set(keys):
            raise ValueError("every case must use the same input fields")
        row = tuple(_scalar(inputs[key]) for key in keys)
        if row in seen:
            raise ValueError("cases need different inputs, record repeated observations against the same case")
        seen.add(row)
        cost = case.get("cost", 1)
        if cost is not None and (type(cost) is not int or not 1 <= cost <= 10**9):
            raise ValueError("measurement cost must be null or a positive integer up to one billion")
        if "expected" in case:
            _text(case["expected"], "expected answer")


def _pairs(spec, cases):
    automatic = "checks" not in spec
    if automatic:
        candidates = (dict(base=a, edit=b) for a, b in combinations(cases, 2))
    else:
        candidates = spec["checks"]
        if not isinstance(candidates, list):
            raise ValueError("checks must be a list")
    seen = set()
    for pair in candidates:
        if not isinstance(pair, dict) or set(pair) - {"expect"} != {"base", "edit"}:
            raise ValueError("checks need base, edit and optional expect")
        base, edit = pair["base"], pair["edit"]
        if not automatic:
            _name(base)
            _name(edit)
            if base not in cases or edit not in cases:
                raise ValueError("unknown case in check")
        a, b = cases[base]["inputs"], cases[edit]["inputs"]
        different = [k for k in a if type(a[k]) is not type(b[k]) or a[k] != b[k]]
        if len(different) != 1:
            if automatic:
                continue
            raise ValueError(f"{base} and {edit} must differ in exactly one input")
        key = frozenset((base, edit))
        if key in seen:
            raise ValueError("repeated or reversed check")
        seen.add(key)
        if len(seen) > MAX_CHECKS:
            raise ValueError(f"select at most {MAX_CHECKS} checks")
        if "expect" in pair:
            relation = paired.effect(cases[base].get("expected"), cases[edit].get("expected"))
            if pair["expect"] not in ("change", "hold") or relation not in ("unknown", pair["expect"]):
                raise ValueError("expect must be change or hold and agree with any expected answers")
        yield dict(pair, field=different[0], before=a[different[0]], after=b[different[0]])


def validate(spec, evidence):
    if not isinstance(spec, dict) or set(spec) - {"question", "cases", "models", "checks"}:
        raise ValueError("invalid decision specification")
    _text(spec.get("question"), "question", 1024)
    cases = spec.get("cases")
    _inputs(cases)
    models = spec.get("models", {})
    if not isinstance(models, dict) or len(models) > 64:
        raise ValueError("provide up to 64 named models")
    for name, answers in models.items():
        _name(name)
        if not isinstance(answers, dict) or answers.keys() != cases.keys():
            raise ValueError(f"{name} needs predictions for every case")
        for value in answers.values():
            _text(value, "predicted answer")
    if len(evidence) > MAX_SAMPLES:
        raise ValueError(f"provide at most {MAX_SAMPLES} observations")
    for row in evidence:
        if not isinstance(row, dict) or set(row) != {"case", "answer", "source"}:
            raise ValueError("each observation needs case, answer and source")
        _name(row["case"])
        if row["case"] not in cases:
            raise ValueError(f'unknown case {row["case"]}')
        _text(row["source"], "source", 1024)
        if row["answer"] is not None:
            _text(row["answer"], "observed answer")
    pairs = list(_pairs(spec, cases))
    if not pairs:
        raise ValueError("no single input change to examine")
    return pairs
