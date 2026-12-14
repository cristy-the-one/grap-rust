#!/usr/bin/env python3
"""Investigate a decision, identify a controller or explain a change in its behavior."""

import argparse
import csv
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp-server"))

from grap_mcp.evidence import change_files, explanation, identification, identification_files, identification_proof  # noqa: E402
from grap_mcp.evidence import investigation_files as files  # noqa: E402
from grap_mcp.evidence.report_files import print_review  # noqa: E402


def _start(args, parser):
    if args.budget is None or sum(map(bool, (args.question, args.identify, args.explain))) != 1:
        parser.error("use one decision question, --identify or --explain with --budget")
    if args.reply or args.add_budget is not None or args.raise_bound is not None:
        parser.error("--reply, --raise-bound and --add-budget require --resume")
    if args.invent and not args.question:
        parser.error("--invent needs a decision question")
    if args.explain:
        if args.observations:
            parser.error("--explain reads observations from the change snapshot")
        log, _ = change_files.check(args.explain)
        fixtures = files.read_json(args.fixtures) if args.fixtures else None
        if args.fixtures and fixtures is None:
            parser.error("--fixtures needs a nonempty object")
        return explanation.Session(log["baseline"], log["runs"], max_faults=log["max_faults"],
                                   budget=args.budget, fixtures=fixtures)
    if args.fixtures:
        parser.error("--fixtures needs a change explanation")
    if args.identify:
        return identification_files.start(files.read_json(args.identify), args.observations, args.budget)
    return files.start(args.question, args.observations, args.budget, invent=args.invent)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("question", type=Path, nargs="?", help="decision question JSON for a new study")
    parser.add_argument("--budget", type=int, help="maximum additional measurement cost")
    parser.add_argument("--invent", type=Path, help="input domains, model projections and integer boundary searches")
    parser.add_argument("--identify", type=Path, help="learn a controller or test imperfect resets with a timed input profile")
    parser.add_argument("--explain", type=Path, help="diagnose the final change in a track_changes.py snapshot")
    parser.add_argument("--fixtures", type=Path, help="independent state preparations available for diagnosis")
    parser.add_argument("--supply-as", help="preparation used for the supplied recordings (default: default)")
    parser.add_argument("--observations", type=Path, action="append", default=[], help="existing observations, repeatable")
    parser.add_argument("--resume", type=Path, help="replay a previous snapshot before continuing")
    parser.add_argument("--add-budget", type=int, help="extend a stopped budget on resume")
    parser.add_argument("--raise-bound", type=int, help="challenge an identified or disproved state bound on resume")
    parser.add_argument("--reply", type=Path, help="filled copy of the pending record.csv")
    parser.add_argument("--supply", type=Path, action="append", default=[], help="CSV or input-keyed JSONL readings, repeatable")
    parser.add_argument("--graph", action="store_true", help="export a native evidence graph alongside the journal")
    output = parser.add_mutually_exclusive_group(required=True)
    output.add_argument("--out", type=Path, help="publish a fresh snapshot")
    output.add_argument("--check", type=Path, help="verify a snapshot from its journal")
    output.add_argument("--verify-model", type=Path, help="independently check a controller certificate")
    args = parser.parse_args(argv)
    try:
        if args.check or args.resume or args.verify_model:
            if args.question or args.observations or args.budget is not None or args.invent or args.identify or args.explain:
                parser.error("initial inputs, --invent, --identify, --explain and --budget apply only to new investigations")
            if (args.check or args.verify_model) and (args.graph or args.resume or args.reply or args.supply
                                                     or args.fixtures or args.supply_as is not None
                                                     or args.add_budget is not None or args.raise_bound is not None):
                parser.error("verification takes only the saved directory or certificate")
            if args.verify_model:
                counts = identification_proof.verify(files.read_json(args.verify_model))
                unit = "state" if counts["states"] == 1 else "states"
                print(f'Verified {counts["states"]} {unit} under a bound of {counts["max_states"]} '
                      f'using {counts["prefixes"]} measured prefixes.')
                if "fault_limit" in counts and "effects" not in counts:
                    print(f'Excluded runs  {len(counts["excluded_sources"])}  fault limit {counts["fault_limit"]}')
                for key, effect in counts.get("effects", {}).items():
                    print(f'{key}  {effect}  excluded runs {len(counts["excluded_sources"])}  '
                          f'fault limit {counts["fault_limit"]}')
                return 0
            session = files.resume(args.check or args.resume)
            if args.fixtures:
                if not isinstance(session, explanation.Session):
                    parser.error("--fixtures needs a change explanation")
                session.add_fixtures(files.read_json(args.fixtures))
            if args.raise_bound is not None:
                if not isinstance(session, identification.Session):
                    parser.error("--raise-bound needs an identification journal")
                session.raise_bound(args.raise_bound)
            if args.add_budget is not None:
                session.extend(args.add_budget)
        else:
            session = _start(args, parser)
        if args.supply_as is not None and (not isinstance(session, explanation.Session) or not args.supply or
                                           args.supply_as not in session.report()["preparations"]):
            parser.error("--supply-as needs --supply and a declared preparation in a change explanation")
        if args.check:
            print("Reproduced the investigation from its journal.")
        else:
            files.continue_study(session, reply=args.reply, supply=args.supply, preparation=args.supply_as or "default")
            files.write(session, args.out, args.graph)
        report = session.report()
        print_review(files.summary(session, report), args.check or args.out)
        return 0 if report["state"] in ("resolved", "identified", "retention_detected", "isolated") else 1
    except (OSError, ValueError, RecursionError, csv.Error, RuntimeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    sys.exit(main())
