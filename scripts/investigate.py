#!/usr/bin/env python3
"""Investigate a decision across multiple rounds using measurements from independent sources."""

import argparse
import csv
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp-server"))

from grap_mcp.evidence import investigation_files as files, investigation_review as review  # noqa: E402
from grap_mcp.evidence.report_files import print_review  # noqa: E402


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("question", type=Path, nargs="?", help="decision question JSON for a new study")
    parser.add_argument("--budget", type=int, help="maximum additional measurement cost")
    parser.add_argument("--invent", type=Path, help="input domains, model projections and integer boundary searches")
    parser.add_argument("--observations", type=Path, action="append", default=[], help="already known CSV, repeatable")
    parser.add_argument("--resume", type=Path, help="replay a previous snapshot before continuing")
    parser.add_argument("--add-budget", type=int, help="extend a stopped budget on resume")
    parser.add_argument("--reply", type=Path, help="filled copy of the pending record.csv")
    parser.add_argument("--supply", type=Path, action="append", default=[], help="CSV or input-keyed JSONL readings, repeatable")
    parser.add_argument("--graph", action="store_true", help="export a native evidence graph alongside the journal")
    output = parser.add_mutually_exclusive_group(required=True)
    output.add_argument("--out", type=Path, help="publish a fresh snapshot")
    output.add_argument("--check", type=Path, help="verify a snapshot from its journal")
    args = parser.parse_args(argv)
    try:
        if args.check or args.resume:
            if args.question or args.observations or args.budget is not None or args.invent:
                parser.error("initial inputs, --invent and --budget apply only to new investigations")
            if args.check and (args.graph or args.resume or args.reply or args.supply or args.add_budget is not None):
                parser.error("--check takes only the saved directory")
            session = files.resume(args.check or args.resume)
            if args.add_budget is not None:
                session.extend(args.add_budget)
        else:
            if not args.question or args.budget is None:
                parser.error("a new investigation needs a question and --budget")
            if args.reply or args.add_budget is not None:
                parser.error("--reply and --add-budget require --resume")
            session = files.start(args.question, args.observations, args.budget, invent=args.invent)
        if args.check:
            print("Reproduced the investigation from its journal.")
        else:
            files.continue_study(session, reply=args.reply, supply=args.supply)
            files.write(session, args.out, args.graph)
        report = session.report()
        print_review(review.summary(report), args.check or args.out)
        return 0 if report["state"] == "resolved" else 1
    except (OSError, ValueError, RecursionError, csv.Error, RuntimeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    sys.exit(main())
