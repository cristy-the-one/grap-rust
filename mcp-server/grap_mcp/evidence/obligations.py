"""Evaluate reviewable, source-pinned checks over Verification.trace results.

The plan supplies the engineering interpretation. The evaluator verifies the
source identities, assertion sites, configured inputs and observed outcomes.
It never imports test code or evaluates expressions supplied by the plan.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from pathlib import Path

from .verification import Verification


def _unique(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError(f"duplicate plan key {key!r}")
        result[key] = value
    return result


def _fields(row, required, optional=()):
    if not isinstance(row, dict) or set(row) - set(required) - set(optional) or set(required) - set(row):
        raise ValueError(f"expected plan fields {required} with optional {optional}")


def _text(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("expected non-empty text in plan")
    return value


def _digest(value):
    if not re.fullmatch("[0-9a-f]{64}", _text(value)):
        raise ValueError("expected lowercase SHA-256 in plan")


def _integers(values):
    if (not isinstance(values, list) or not values or any(type(v) is not int for v in values)
            or len(values) != len(set(values))):
        raise ValueError("expected distinct integers in a non-empty list")


def _validate_check(check, files):
    if not isinstance(check, dict):
        raise ValueError("expected a check object")
    if "test" not in check:
        kind = "review" if "review" in check else "proposal"
        _fields(check, ("id", "claim", kind))
        _text(check[kind])
        return
    _fields(check, ("id", "claim", "test", "assertions"), ("fixture", "values"))
    parts = _text(check["test"]).split("::")
    if len(parts) != 3 or parts[0] not in files or not all(parts):
        raise ValueError(f"unknown file alias or invalid test selector {check['test']}")
    _integers(check["assertions"])
    if min(check["assertions"]) < 1:
        raise ValueError("assertion lines must be positive")
    if "fixture" in check or "values" in check:
        _text(check.get("fixture"))
        _integers(check.get("values"))


def load_plan(path: Path):
    plan = json.loads(path.read_text("utf-8-sig"), object_pairs_hook=_unique)
    _fields(plan, ("version", "project", "files", "requirements"))
    if type(plan["version"]) is not int or plan["version"] != 1:
        raise ValueError("unsupported obligation plan version")
    _text(plan["project"])
    if not isinstance(plan["files"], dict) or not isinstance(plan["requirements"], dict) or not plan["requirements"]:
        raise ValueError("expected files and non-empty requirements maps")
    for alias, file in plan["files"].items():
        _text(alias)
        _fields(file, ("path", "sha256"))
        _text(file["path"])
        _digest(file["sha256"])
    for key, spec in plan["requirements"].items():
        _text(key)
        _fields(spec, ("text_sha256", "checks"))
        _digest(spec["text_sha256"])
        if not isinstance(spec["checks"], list) or not spec["checks"]:
            raise ValueError(f"no checks defined for {key}")
        ids = set()
        for check in spec["checks"]:
            _validate_check(check, plan["files"])
            _text(check["claim"])
            if _text(check["id"]) in ids:
                raise ValueError(f"duplicate check ID under {key}")
            ids.add(check["id"])
    return plan


def _observations(trace, family, check):
    """Preserve repetitions, but require all chosen inputs in one report."""
    wanted = set(check.get("values", []))
    evidence = []
    for report in trace["reports"]:
        cases = []
        passed = set()
        for case in report["cases"]:
            if case["family"] != family:
                continue
            arg = case["input"]
            if wanted and (arg is None or arg["fixture"] != check["fixture"] or arg["value"] not in wanted):
                continue
            cases.append({k: case[k] for k in ("case", "input", "source", "status", "link", "reason")})
            if case["status"] == "passed":
                passed.add(arg["value"] if arg else None)
        if cases:
            row = {k: report[k] for k in ("id", "attempt", "origin", "format", "url", "metadata", "evidence")}
            row.update(cases=cases, counts=dict(Counter(c["status"] for c in cases)),
                       missing_values=sorted(wanted - passed))
            evidence.append(row)
    return evidence


def _outcome(evidence):
    if not evidence:
        return "not_observed"
    if any(r["origin"] == "conflicting" for r in evidence):
        return "conflicting_origin"
    direct = [r for r in evidence if r["origin"] == "executed"]
    if not direct:
        return "no_execution"
    if any(c["link"] == "link_mismatch" for r in direct for c in r["cases"]):
        return "link_mismatch"
    statuses = {c["status"] for r in direct for c in r["cases"]}
    if statuses & {"failed", "error"}:
        return "mixed_results" if "passed" in statuses else "failed_check"
    if statuses != {"passed"}:
        return "inconclusive"
    if all(r["missing_values"] for r in direct):
        return "partial_inputs"
    return "sample_passed"


def _evaluate(verification, trace, files, check, stale):
    row = dict(check)
    if stale:
        return dict(row, state="stale_requirement")
    if "test" not in check:
        return dict(row, state="review" if "review" in row else "proposed")
    alias, selector = check["test"].split("::", 1)
    file = files[alias]
    family = file["path"] + "::" + selector
    digest = verification.test_digests.get(file["path"])
    row.update(family=family, expected_sha256=file["sha256"], actual_sha256=digest)
    if digest is None:
        return dict(row, state="missing_source")
    if digest != file["sha256"]:
        return dict(row, state="stale_test")
    definition = verification.test_families.get(family)
    if not definition or trace["requirement"]["id"] not in definition.requirements:
        return dict(row, state="missing_link")
    row["source"] = definition.source
    row["expected_return_code"] = definition.expected_return_code
    if not set(check["assertions"]).issubset(definition.assertions):
        return dict(row, state="unconfirmed_assertion")
    if "fixture" in check:
        params = [p for p in definition.parameters.values() if p["fixture"] == check["fixture"]]
        if not params:
            return dict(row, state="unknown_input")
        row["fixture_line"] = params[0]["line"]
        row["missing_from_definition"] = sorted(set(check["values"]) - {p["value"] for p in params})
    evidence = _observations(trace, family, check)
    state = _outcome(evidence)
    if row.get("missing_from_definition") and state in {"not_observed", "partial_inputs"}:
        state = "missing_case"
    return dict(row, state=state, observations=evidence)


def assess(verification: Verification, plan, *, requirement=None, run_id=None):
    """Unplanned and missing requirements remain visible in the denominator."""
    if plan["project"] != verification.project:
        raise ValueError("plan and archive projects differ")
    planned = plan["requirements"]
    keys = list(dict.fromkeys([*verification.starts, *planned]))
    if requirement is not None:
        if requirement not in keys:
            raise ValueError(f"unknown requirement {requirement}")
        keys = [requirement]
    if run_id is not None and not any(r["id"] == run_id for r in verification.runs.values()):
        raise ValueError(f"unknown run {run_id} at {verification.revision}")
    rows = []
    for key in keys:
        req = verification.requirements.get(key)
        spec = planned.get(key)
        row = dict(id=key, source=req["source"] if req else None, checks=[])
        if req is None or spec is None:
            row["state"] = "missing_requirement" if req is None else "unplanned"
        else:
            digest = hashlib.sha256(req["text"].encode("utf-8")).hexdigest()
            trace = verification.trace(key, run_id=run_id)
            stale = digest != spec["text_sha256"]
            checks = [_evaluate(verification, trace, plan["files"], check, stale)
                      for check in spec["checks"]]
            complete = all(c["state"] == "sample_passed" for c in checks)
            row.update(checks=checks, title=req["title"], text=req["text"], text_sha256=digest,
                       expected_text_sha256=spec["text_sha256"], trace_state=trace["evidence"],
                       state="samples_passed" if complete else "open")
        rows.append(row)
    return dict(project=verification.project, revision=verification.revision, run_id=run_id,
                obligations=rows, open_requirements=sum(r["state"] != "samples_passed" for r in rows),
                summary=dict(Counter(c["state"] for r in rows for c in r["checks"])))
