#!/usr/bin/env python3
"""Check an identified controller against new trials in acquisition order."""

import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp-server"))

from grap_mcp.evidence import change_files, change_review, report_files  # noqa: E402


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--baseline", type=Path, help="frozen controller certificate")
    source.add_argument("--append", type=Path, help="verify a snapshot and extend its timeline")
    source.add_argument("--check", type=Path, help="reproduce a saved analysis and any new study")
    parser.add_argument("captures", nargs="*", type=Path, help="ordered CSV or JSONL recordings")
    parser.add_argument("--max-faults", type=int, help="0 to 3 faulty runs across the new recordings (default 0)")
    parser.add_argument("--learn-budget", type=int, help="start a new study using the common final interval")
    parser.add_argument("--max-states", type=int, help="override the state bound for the new study")
    parser.add_argument("--out", type=Path, help="fresh snapshot directory")
    parser.add_argument("--graph", action="store_true", help="export the native evidence graph")
    args = parser.parse_args(argv)
    try:
        if args.check:
            if (args.out or args.graph or args.captures or args.max_faults is not None
                    or args.learn_budget is not None or args.max_states is not None):
                parser.error("--check takes only the saved directory")
            _, report = change_files.check(args.check)
            print("Reproduced the change analysis from its journal.")
        else:
            if not args.captures or not args.out:
                parser.error("provide ordered captures and --out")
            if args.append and args.max_faults is not None:
                parser.error("--append keeps the original fault allowance")
            log = change_files.journal(args.baseline, args.append, args.captures, max_faults=args.max_faults,
                                       learn_budget=args.learn_budget, max_states=args.max_states)
            report = change_files.write(log, args.out, args.graph)
        report_files.print_review(change_review.summary(report), args.check or args.out)
        return 0
    except (OSError, ValueError, RecursionError, RuntimeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    sys.exit(main())
