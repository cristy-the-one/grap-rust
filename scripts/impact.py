#!/usr/bin/env python3
"""Trace changed Rust functions to requirements and measure their selected Cargo tests."""

import argparse
import json
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "mcp-server"))

import pygrap  # noqa: E402
from grap_mcp.evidence.cargo_impact import plan, record_assessments, selected_profile  # noqa: E402
from grap_mcp.evidence.cargo_project import CargoProject  # noqa: E402
from grap_mcp.evidence.cargo_runner import execute  # noqa: E402
from grap_mcp.evidence.impact_archive import read_campaign  # noqa: E402
from grap_mcp.evidence.impact_history import compare, describe, record_history, regression_scope  # noqa: E402
from grap_mcp.evidence.impact_review import render_impact  # noqa: E402


def _save(path, data):
    with path.open("x", encoding="utf-8") as file:
        json.dump(data, file, indent=2)
        file.write("\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path, help="directory with Cargo.toml and src/lib.rs")
    parser.add_argument("--profile", required=True, type=Path, help="local requirement and test links")
    parser.add_argument("--out", required=True, type=Path, help="new directory for the graph and evidence")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--at", action="append", metavar="PATH:LINE", help="select a function by line (repeatable)")
    mode.add_argument("--base", help="compare current library functions with this Git commit")
    mode.add_argument("--baseline", type=Path, help="recheck the scope of a saved impact run for lost detections")
    parser.add_argument("--baseline-sha256", help="require this SHA-256 of the baseline report.json")
    parser.add_argument("--file", action="append", default=[], help="restrict --base to a source file (repeatable)")
    parser.add_argument("--limit", type=int, default=16, help="maximum number of expression edits (default 16)")
    parser.add_argument("--timeout", type=float, default=10, help="seconds per test execution")
    parser.add_argument("--run", action="store_true", help="run trusted Cargo code, build scripts and tests locally")
    parser.add_argument("--json", action="store_true", help="print the plan or report as JSON")
    args = parser.parse_args(argv)
    if not args.base and args.file:
        parser.error("--file only applies to --base")
    if args.baseline_sha256 is not None and not args.baseline:
        parser.error("--baseline-sha256 requires --baseline")
    if args.limit < 1 or not 0 < args.timeout < float("inf"):
        parser.error("limit and timeout must be positive finite values")
    try:
        project = CargoProject(args.project)
        previous = None
        if args.baseline:
            previous = read_campaign(args.baseline, args.baseline_sha256)
            changes = regression_scope(previous, project)
        else:
            changes = project.at(args.at) if args.at else project.since(args.base, args.file)
        args.out.mkdir(parents=True, exist_ok=False)
        report = plan(project, args.profile, changes, args.out / "graph", args.limit)
        _save(args.out / "plan.json", report)
        if args.run:
            template = (HERE / "templates" / "impact_runtime.rs").read_text("utf-8")
            report.update(execute(project, report, template, args.out, args.timeout))
            if not report.get("blocked"):
                record_assessments(report, args.out / "graph")
            if previous:
                report["regression"] = compare(previous, report)
                report["impact_exit_code"] = report["exit_code"]
                report["exit_code"] = report["regression"]["exit_code"]
                record_history(report, args.out / "graph")
            if selected := selected_profile(report):
                _save(args.out / "selected-profile.json", selected)
                report["selected"] = sorted({t for req in selected["requirements"] for t in req["tests"]})
            _save(args.out / "report.json", report)
        with (args.out / "review.html").open("x", encoding="utf-8") as file:
            file.write(render_impact(report))
    except (OSError, ValueError, ImportError, TypeError, KeyError, subprocess.TimeoutExpired, pygrap.GraphError) as exc:
        parser.error(str(exc))
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"{project.package}   {len(changes['functions'])} functions   {len(report['requirements'])} requirements"
              f"   {len(report['tests'])} tests   {len(report['edits'])} edits")
        for gap in report["gaps"]:
            print("  " + gap)
        if not args.run:
            print("Preview only. No Cargo build or test execution.")
        if report.get("blocked"):
            print(report["blocked"])
        for row in report.get("results", []):
            print(f"{row['requirement']}   M{row['edit']}   {row['state']}   {len(row['detectors'])} detectors")
        if "regression" in report:
            print(*describe(report["regression"]), sep="\n")
        if report.get("selected"):
            print(f"{len(report['selected'])} tests retained in {args.out / 'selected-profile.json'}")
        print(f"Review  {args.out / 'review.html'}")
    return report.get("exit_code", 0)


if __name__ == "__main__":
    raise SystemExit(main())
