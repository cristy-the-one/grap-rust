#!/usr/bin/env python3
"""Generate and optionally execute tests against an instrumented local Rust controller."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "mcp-server"))

from grap_mcp.evidence.experiments import Experiment  # noqa: E402
from grap_mcp.evidence.experiment_review import render_experiment  # noqa: E402


def _write(path, content):
    with path.open("x", encoding="utf-8") as file:
        file.write(json.dumps(content, indent=2) + "\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="local single-file Rust binary")
    parser.add_argument("--profile", type=Path, required=True, help="local temporal or causal rules")
    parser.add_argument("--out", type=Path, required=True, help="new directory for inputs, traces and results")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", help="explore source switches for one check ID")
    mode.add_argument("--drive", help="drive the methods of one silence check by ID")
    mode.add_argument("--regress", type=Path, help="rerun a generated regression suite on this source")
    parser.add_argument("--events", type=Path, help="previous capture from the exact source revision")
    parser.add_argument("--budget", type=int, default=32, help="total process launches, including confirmations")
    parser.add_argument("--timeout", type=float, default=5, help="seconds per execution")
    parser.add_argument("--run", action="store_true", help="compile and run trusted Rust code with local permissions")
    parser.add_argument("--json", action="store_true", help="also print the full report")
    args = parser.parse_args(argv)
    if args.budget < 1 or not 0 < args.timeout < float("inf"):
        parser.error("budget and timeout must be positive finite values")
    try:
        job = Experiment(args.source, args.profile, HERE / "templates", drive=args.drive,
                         check=args.check, events=args.events, regress=args.regress)
        report = job.describe(args.budget)
        args.out.mkdir(parents=True, exist_ok=False)
        _write(args.out / "plan.json", report)
        with (args.out / "instrumented.rs").open("xb") as file:
            file.write(job.program)
        if args.run:
            result = job.execute(args.out, args.budget, args.timeout)
            report.update(result)
            tests = job.regressions(result)
            if tests:
                _write(args.out / "regressions.json", tests)
            _write(args.out / "report.json", report)
        with (args.out / "review.html").open("x", encoding="utf-8") as file:
            file.write(render_experiment(report))
    except (OSError, ValueError, ImportError, KeyError, TypeError, OverflowError, subprocess.TimeoutExpired) as exc:
        parser.error(str(exc))
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"{report['project']} @ {job.revision}")
        if args.run:
            inputs = report["unique_inputs"]
            executions = len(report["trials"])
            print(f"{inputs} input{'s' if inputs != 1 else ''}, "
                  f"{executions} execution{'s' if executions != 1 else ''}")
            print("  ".join(f"{n} {state}" for state, n in report["counts"].items()))
            for case in report["counterexamples"]:
                print(f"{case['check']}  {case['status']}  {' '.join(case['args']) or '(no arguments)'}")
            if report["budget_exhausted"]:
                print("Execution budget reached. Some inputs or confirmations remain untested.")
            if tests:
                print(f"Regression suite  {args.out / 'regressions.json'}")
        else:
            print(f"{len(report['seeds'])} planned inputs. No code compiled or executed.")
        print(f"Review  {args.out / 'review.html'}")
    return report.get("exit_code", 0)


if __name__ == "__main__":
    raise SystemExit(main())
