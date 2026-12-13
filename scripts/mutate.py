#!/usr/bin/env python3
"""Measure a temporal check against single edits to a trusted local Rust controller."""

import argparse
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "mcp-server"))

from grap_mcp.evidence.mutations import Campaign  # noqa: E402
from grap_mcp.evidence.mutation_review import render_mutations  # noqa: E402


def _save(path, data):
    with path.open("x", encoding="utf-8") as file:
        json.dump(data, file, indent=2)
        file.write("\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="local single-file Rust binary")
    parser.add_argument("--profile", type=Path, required=True, help="local temporal or causal rule profile")
    parser.add_argument("--out", type=Path, required=True, help="new directory for the plan, trials and review")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", help="measure main alone against this check ID")
    mode.add_argument("--drive", help="also measure generated histories for this silence check ID")
    mode.add_argument("--regress", type=Path, help="also measure a saved single-check regression suite")
    parser.add_argument("--limit", type=int, default=16, help="maximum number of mutants to build (default 16)")
    parser.add_argument("--timeout", type=float, default=5, help="seconds per execution (default 5)")
    parser.add_argument("--run", action="store_true", help="compile and run trusted Rust code with local permissions")
    parser.add_argument("--json", action="store_true", help="print the complete plan or report")
    args = parser.parse_args(argv)
    if args.limit < 1 or not 0 < args.timeout < float("inf"):
        parser.error("limit and timeout must be positive finite values")
    try:
        job = Campaign(args.source, args.profile, HERE / "templates", check=args.check, drive=args.drive,
                       regress=args.regress)
        report = job.describe(args.limit)
        args.out.mkdir(parents=True, exist_ok=False)
        _save(args.out / "plan.json", report)
        if args.run:
            report = job.execute(args.out, args.limit, args.timeout)
            _save(args.out / "report.json", report)
            if suite := job.regressions(report):
                _save(args.out / "regressions.json", suite)
        with (args.out / "review.html").open("x", encoding="utf-8") as file:
            file.write(render_mutations(report))
    except (OSError, ValueError, ImportError, KeyError, TypeError, OverflowError) as exc:
        parser.error(str(exc))
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        n = len(report["mutants"])
        print(f"{report['project']}   {job.key}   {n} of {report['available']} edits")
        if not args.run:
            print(f"Up to {report['max_executions']} executions planned. No code compiled or run.")
        elif "blocked" in report:
            print(report["blocked"])
        else:
            print(f"Detected by main  {report['main_counts'].get('killed', 0)}/{n}"
                  f"    All inputs  {report['counts'].get('killed', 0)}/{n}")
            for m in report["mutants"]:
                print(f"{m['id']}  {m['state']:<11}  {report['source']}:{m['line']}  {m['operator']}")
            if report["exit_code"] == 2:
                print("Incomplete comparison. Check the execution evidence and the mutant limit.")
            if report.get("selection"):
                print(f"Regression suite  {args.out / 'regressions.json'}")
        print(f"Review  {args.out / 'review.html'}")
    return report.get("exit_code", 0)


if __name__ == "__main__":
    raise SystemExit(main())
