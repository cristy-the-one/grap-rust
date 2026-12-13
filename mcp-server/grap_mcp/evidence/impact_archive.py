"""Recheck a saved Cargo campaign without building or running any project code."""

from __future__ import annotations

import json
import re

from .cargo_project import digest, snapshot_digest
from .cargo_runner import _verdict, comparisons, line_shift, pair_state, score
from .replay import _text, _unique


def _check(condition, detail):
    if not condition:
        raise ValueError(f"invalid impact evidence: {detail}")


def _read(folder, relative):
    # Only open paths derived from the fixed layout and our own counters.
    path = folder / relative
    _check(path.resolve(strict=True) == path and path.is_file(), f"linked or invalid {relative}")
    return path.read_bytes()


def _hash(value):
    return bool(re.fullmatch(r"[a-f0-9]{64}", value))


def _validate_plan(plan, report):
    _check(plan["version"] == 1 and _text(plan["project"]), "unsupported plan")
    _check(all(report[k] == v for k, v in plan.items() if k != "nodes"), "plan and report disagree")
    _check(not plan["gaps"] and not report.get("blocked") and plan["available"] == len(plan["edits"]),
           "incomplete campaign")
    files = plan["files"]
    _check(all(_hash(v) for v in files.values()) and snapshot_digest(files) == plan["revision"],
           "source revision")
    _check(_hash(plan["profile"]["sha256"]) and _hash(report["lock_sha256"]), "profile or lock hash")
    if "Cargo.lock" in files:
        _check(files["Cargo.lock"] == report["lock_sha256"], "lockfile changed")
    tests = plan["tests"]
    targets = {case["target"] for case in tests.values()}
    for phase in ("original", "probed"):
        builds = report["builds"][phase]
        _check(builds.keys() == targets and all(_hash(h) for h in builds.values()), f"{phase} build")
        _check(report[phase].keys() == tests.keys(), f"{phase} test list")
    for name, case in tests.items():
        _check(name == case["id"] == f'{case["target"]}::{case["name"]}' and case["path"] in files,
               "test identity")
        if "assertion_lines" in case:
            lines = sorted({pos[0] for pos in case["assertions"]})
            _check([site["line"] for site in case["assertion_lines"]] == lines and
                   all(len(_text(site["text"])) <= 280 for site in case["assertion_lines"]), "assertion excerpts")
    functions = set(plan["changes"]["functions"])
    _check(functions == {e["function"] for e in plan["edits"]}
           == {r["chain"][-1] for r in plan["routes"]}, "missing functions")
    for i, edit in enumerate(plan["edits"], 1):
        _check(edit["id"] == i and edit["path"] in files and _hash(edit["file_sha256"]), "edit identity")
        for field in ("function", "operator", "before", "after"):
            _text(edit[field])
    paths = set()
    for i, route in enumerate(plan["routes"], 1):
        key = _text(route["requirement"])
        req = plan["requirements"][key]
        chain = tuple(_text(s) for s in route["chain"])
        _check(route["id"] == i and (key, chain) not in paths and key == req["id"] and _text(req["claim"])
               and chain[0] in req["functions"] and route["tests"]
               and route["tests"] == sorted(set(req["tests"])) and set(req["tests"]) <= tests.keys(),
               f"invalid route {i}")
        paths.add((key, chain))


def _pair(folder, prefix, case, record, active, shift, markers):
    trials = record["trials"]
    _check(len(trials) == 2, f"missing trials for {prefix}")
    for n, trial in enumerate(trials, 1):
        path = f"{prefix}/{n}/test.txt"
        _check(trial["log"] == path, f"unexpected log path for {prefix}")
        raw = _read(folder, path)
        _check(digest(raw) == trial["sha256"], f"log hash for {path}")
        hits = trial["hits"]
        _check(hits == sorted(set(hits)) and set(hits) <= markers, f"probe markers for {path}")
        text = raw.decode("utf-8", "replace").replace("\r\n", "\n")
        verdict = _verdict(case, trial["exit_code"], text, shift)
        expected = dict(verdict, hits=hits, exit_code=trial["exit_code"], log=path, sha256=digest(raw))
        _check(trial == expected, f"test verdict for {path}")
    state = pair_state(trials, active)
    _check(state == record["state"] and (state in ("survived", "detected") if active else state == "passed"),
           f"unstable or inconsistent trials for {prefix}")


def _audit(folder, plan, report):
    _validate_plan(plan, report)
    matrix = list(comparisons(plan))
    _check(len(matrix) == len(report["comparisons"]), "missing or extra comparisons")
    markers = {f'{row["edit"]}-{row["route"]}' for row in matrix}
    shifts = {}
    for i, (name, case) in enumerate(sorted(plan["tests"].items()), 1):
        shifts[name] = line_shift(plan, case)
        _pair(folder, f"original-{i}", case, report["original"][name], "", 0, set())
        _pair(folder, f"probed-{i}", case, report["probed"][name], "", shifts[name], markers)
    for i, (expected, row) in enumerate(zip(matrix, report["comparisons"]), 1):
        _check(all(row[k] == v for k, v in expected.items()), f"comparison {i} identity")
        name = row["test"]
        active = f'{row["edit"]}-{row["route"]}'
        if active in report["probed"][name]["trials"][0]["hits"]:
            _pair(folder, f"comparison-{i}", plan["tests"][name], row, active, shifts[name], markers)
        else:
            _check(row["state"] == "unreached" and row["trials"] == [], f"unreached comparison {i}")
    results, code = score(plan, report["comparisons"])
    _check(code != 2 and code == report.get("impact_exit_code", report["exit_code"])
           and results == report["results"], "inconsistent campaign score")


def read_campaign(folder, expected_sha256=None):
    """Check internal consistency. Only an external pin can authenticate the report."""
    folder = folder.resolve(strict=True)
    raw = _read(folder, "report.json")
    sha = digest(raw)
    if expected_sha256 is not None:
        _check(sha == expected_sha256.lower(), "report SHA-256 differs from the supplied baseline pin")
    plan = json.loads(_read(folder, "plan.json"), object_pairs_hook=_unique)
    report = json.loads(raw, object_pairs_hook=_unique)
    try:
        _audit(folder, plan, report)
    except (AttributeError, IndexError, KeyError, TypeError) as exc:
        raise ValueError(f"malformed impact evidence in {folder}: {exc}") from exc
    return dict(report, report_sha256=sha)
