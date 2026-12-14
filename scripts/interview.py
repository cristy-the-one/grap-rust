#!/usr/bin/env python3
"""Interview an engineer about timed requirements, certifying fresh designs after each answer."""

import argparse
import json
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "mcp-server"))


from grap_mcp.evidence.cargo_project import CargoProject  # noqa: E402
from grap_mcp.evidence.deadline_review import interval, outlook, overview  # noqa: E402
from grap_mcp.evidence.deadlines import open_deadlines  # noqa: E402
from grap_mcp.evidence.induction import induce  # noqa: E402
from grap_mcp.evidence.induction_probes import boundaries  # noqa: E402
from grap_mcp.evidence.induction_review import describe  # noqa: E402
from grap_mcp.evidence.interview import decision_for, open_session  # noqa: E402
from grap_mcp.evidence.interview_review import exclusion, guard_lines, label, ranks, state_path, word  # noqa: E402
from grap_mcp.evidence.joint import open_joint  # noqa: E402
from grap_mcp.evidence.joint_recovery import expansion  # noqa: E402
from grap_mcp.evidence.joint_review import description, outlook as joint_outlook  # noqa: E402


def _designs(row):
    print(f'  Certified designs {len(row["designs"])}   Original {row["original"]}')
    if row["failures"]:
        print('  Failed laws  ' + ', '.join(row["failures"]))
    if delta := row["changes"]:
        print(f'  Rejected from last round  {ranks(delta["eliminated"])}')
        if delta["unconfirmed"]:
            print(f'  Compatible but unconfirmed  {ranks(delta["unconfirmed"])}')
        print(f'  Certified again  {len(delta["retained"])}   New this round  {ranks(delta["new"])}')
    if audit := row.get("audit"):
        if audit["necessary"] and audit["sufficient"]:
            print(f'  Smallest answer set for the {audit["total"]} designs seen so far  {audit["necessary"]}')


def _timing(row):
    ctx = row["context"]
    if ctx["mode"] == "joint":
        print(f'  Source round {ctx["origin"]}   Structures {len(row["structures"])}   Programs {row["remaining"]}')
        if search := row.get("recovery"):
            if search.get("expanded"):
                stage = "Conditional update search" if search.get("guarded") else "Expanded timing search"
                if search.get("composed"):
                    stage = "Paired transition search"
                if search.get("hidden"):
                    stage = "Hidden state search"
                print("  " + stage + (" (limit reached)" if search["truncated"] else ""))
                if search.get("sampled"):
                    print("  The build shortlist covers only a sample of fitting designs.")
            print(f'  Recovery after {search["answer"]} rejected {search["rejected"]} programs')
            print(f'  Initial policy fits {search["fits"]}   Designs tried {search["tried"]}   Certified {len(search["sources"])}')
            print(f'  {search["agreement"]["reason"]}')
        if row.get("state") == "conflict":
            print('  Add --recover --run to search for new controllers with all answers preserved.')
        if row.get("state") == "model_gap":
            print('  Add --expand --run to search with two clocks, multiple cutoffs and mode-dependent outputs.')
        if expansion(row) in ("guarded", "composed"):
            stage = "paired timed transitions" if expansion(row) == "composed" else "conditional updates"
            print(f'  Add --expand --run to search for {stage}.')
        plans = {p["structure"]: p for p in row.get("designs", [])}
        for family in row["structures"]:
            print(f'    {description(family, plans.get(family["rank"]))}')
        if forecast := joint_outlook(row):
            print(f'  {forecast}')
        if "basis" in row:
            print(f'  Smallest sufficient answer set for this population  {row["basis"]["answers"]}')
        return
    print(f'  Source round {ctx["origin"]}   Design #{ctx["design"]}   {overview(row)}')
    print(f'  Compatible cutoff assignments in this model  {row["remaining"]}')
    if forecast := outlook(row):
        print(f'  {forecast}')
    if "boundaries" in row:
        print(f'  Boundary answers  {row["boundaries"]["answers"]}')


def _show(session):
    row = session.current
    print(f'\nRound {row["number"]}  {row["function"]}  {row["state"]}')
    mode = row["context"].get("mode")
    if mode:
        _timing(row)
    else:
        _designs(row)
    print(f'  Review  {session.root / row["folder"] / "index.html"}')
    if row["state"] != "asking":
        print("  " + row["reason"])
        if core := row.get("recovery", row).get("core"):
            print(f'  {len(core["histories"])} of {core["total"]} histories rule out the supported controllers.')
            for case in core["histories"][:12]:
                path = " -> ".join(f'{s["event"]}@{s["us"]}={s["expect"]}' for s in case["steps"])
                print(f'    {case["law"]} case {case["case"]}   {path}')
        return
    q = row["question"]
    print(f'\n  From startup  {word(q)} (us)')
    if q["history"]:
        prefix = ", ".join(f'{r["event"]}={r["expect"]}' for r in q["history"])
        print(f'  Entering an output also accepts the earlier results  {prefix}')
    if mode == "deadlines":
        print(f'  Clock reference {q["stored_us"]} us   Elapsed {q["age_us"]} us')
    if traces := q.get("state_trace"):
        print("  Predicted hidden states from startup")
        for trace in traces:
            print(f'    #{trace["rank"]}  {trace["timing"]}  {state_path(trace)}  '
                  f'{q["event"]} returns {trace["result"]} and moves to S{trace["target"]}')
    if entries := q.get("guard_trace"):
        print("  Conditional updates predicted by the models")
        for line in guard_lines(entries):
            print("    " + line)
    print(f'  What should {q["event"]} return after {q["after_us"]} us?')
    for choice in q["choices"]:
        suffix = ""
        if mode == "deadlines":
            suffix = f'   cutoff {interval(choice["range_us"])} us   {choice["remaining"]} remaining'
        if mode == "joint":
            surviving = ranks([s["rank"] for s in choice["structures"]])
            suffix = f'   {choice["remaining"]} remaining across {surviving}'
        print(f'    {label(choice)}{suffix}')
    print(f'    exclude  {exclusion(q)}')
    unit = {"deadlines": "cutoff assignment", "joint": "program"}.get(mode, "current design")
    count = q["worst_case"]
    bound = f"Each predicted output leaves one {unit}." if count == 1 else f"At most {count} {unit}s fit one value."
    print(f'  Any signed 32-bit output is allowed. {bound}')
    print(f'  To answer once, add --run --answer {row["key"]}=VALUE')


def _induce(session, args):
    result = induce(session, args.induce, number=args.round, run=args.run, timeout=args.timeout)
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(f'Round {result["round"]}  {result["state"]}  {len(result["designs"])} designs')
        if "reason" in result:
            print(result["reason"])
        for rule in result["rules"]:
            print(f'  R{rule["number"]}  {rule["state"]}  {describe(result, rule)}')
        verb = "returned" if result["state"] == "measured" else "predicts"
        for claim in result["claims"]:
            if w := claim.get("witness"):
                print(f'  H{claim["number"]} refuted  {word(w)}  design #{w["rank"]} '
                      f'{verb} {w["actual"]}, expected {w["expected"]}')
        shown = set()
        for c in result["comparisons"]:
            if c["state"] == "incomplete":
                print(f'  Incomplete timing comparison for designs {c["ranks"]}')
            for n in boundaries(c):
                if n in shown:
                    continue
                probe = result["probes"][n - 1]
                print(f'  Open timing decision  {word(probe)}  designs {c["ranks"]} '
                      f'give {c["predicted"]}  {c["state"]}')
                shown.add(n)
        print(f'Review  {args.induce / "index.html"}')
    return 2 if result["state"] == "incomplete" else 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("--profile", type=Path, required=True, help="original requirement links")
    parser.add_argument("--laws", type=Path, required=True, help="original laws, unchanged throughout")
    parser.add_argument("--session", type=Path, required=True, help="directory for numbered rounds")
    parser.add_argument("--law", help="library law to interview when several are supplied")
    parser.add_argument("--run", action="store_true", help="allow Cargo to build and execute this trusted project")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--interactive", action="store_true", help="ask one question at a time until paused")
    mode.add_argument("--answer", metavar="KEY=VALUE", help="answer one pending question with an i32 or exclude")
    mode.add_argument("--induce", type=Path, metavar="OUT",
                      help="challenge general rules from saved answers in a new directory")
    parser.add_argument("--deadlines", type=Path, metavar="OUT",
                        help="continue a certified design in a separate deadline interview")
    parser.add_argument("--joint", type=Path, metavar="OUT",
                        help="combine all certified structures and their timings in a separate interview")
    parser.add_argument("--recover", action="store_true",
                        help="resynthesize after a joint answer eliminates every remaining program")
    parser.add_argument("--expand", action="store_true",
                        help="include --recover and try timed, guarded and paired transitions in sequence")
    parser.add_argument("--hidden", action="store_true",
                        help="learn a finite controller from distinguishing event sequences")
    parser.add_argument("--composed", action="store_true",
                        help="infer two timed transitions into and out of an observed mode in the source session")
    parser.add_argument("--timed", action="store_true",
                        help="use multiple timing regions, independent clocks and a mode bit in the source session")
    parser.add_argument("--guarded", action="store_true",
                        help="use conditional register updates in the source session")
    parser.add_argument("--design", type=int, help="certified rank in the source round for --deadlines")
    parser.add_argument("--round", type=int, help="source round for --induce, --deadlines or --joint")
    parser.add_argument("--why", default="", help="record a reason for --answer")
    parser.add_argument("--json", action="store_true", help="print the current round as JSON")
    parser.add_argument("--depth", type=int, default=4, help="events per question (1-5)")
    parser.add_argument("--limit", type=int, default=8, help="candidate builds per round (1-8)")
    parser.add_argument("--proof-limit", type=int, default=4096, help="proof states per candidate (1-65536)")
    parser.add_argument("--timeout", type=float, default=10, help="seconds per test execution")
    args = parser.parse_args(argv)
    if not 0 < args.timeout < float("inf"):
        parser.error("timeout must be positive and finite")
    if args.interactive and args.json:
        parser.error("--interactive requires text output")
    if args.recover and not args.joint:
        parser.error("--recover needs --joint")
    if args.expand and not args.joint:
        parser.error("--expand needs --joint")
    if args.hidden and (args.induce or args.deadlines):
        parser.error("use --joint to investigate hidden states")
    if (args.timed or args.guarded or args.composed) and (args.induce or args.deadlines):
        parser.error("use --joint to investigate multi-region timing")
    if (args.interactive or args.answer is not None or args.recover or args.expand) and not args.run:
        parser.error("building a round requires --run")
    if args.why and not args.answer:
        parser.error("--why needs --answer")
    if args.round is not None and not (args.induce or args.deadlines or args.joint):
        parser.error("--round needs --induce, --deadlines or --joint")
    if args.joint and (args.induce or args.deadlines):
        parser.error("--joint cannot be combined with --induce or --deadlines")
    if args.induce and args.deadlines:
        parser.error("choose either --induce or --deadlines")
    if args.design is not None and not args.deadlines:
        parser.error("--design needs --deadlines")
    try:
        session = open_session(CargoProject(args.project), args.profile, args.laws, args.session,
                               law=args.law, limit=args.limit, depth=args.depth, proof_limit=args.proof_limit,
                               expanded=args.timed, guarded=args.guarded, composed=args.composed, hidden=args.hidden)
        if args.induce:
            return _induce(session, args)
        if args.deadlines or args.joint:
            if args.joint:
                session = open_joint(session, args.joint, number=args.round)
            else:
                session = open_deadlines(session, args.deadlines, number=args.round, rank=args.design)
            if not session.current and not args.run:
                preview = session.preview()
                if args.json:
                    print(json.dumps(preview, indent=2))
                else:
                    _timing(preview)
                    if "question" in preview:
                        print(f'  Predicted question  {word(preview["question"])}   Use --run to verify.')
                    else:
                        print(preview["reason"])
                return 2 if preview["state"] == "incomplete" else 0
        if not session.current and not args.run:
            preview = session.preview()
            check = preview["agreement"]
            if args.json:
                print(json.dumps(preview, indent=2))
            else:
                print(check["reason"])
                if "witness" in check:
                    print("  " + " -> ".join(f'{r["event"]}@{r["us"]}' for r in check["witness"]["history"]))
                print(f'Use --run to build the first round for {session.context["law"]}.')
            return 2 if check["state"] == "incomplete" else 0
        if not session.current or args.answer is not None:
            session.advance(args.answer, args.why, timeout=args.timeout)
        while True:
            if (args.recover or args.expand) and session.can_recover:
                session.recover(timeout=args.timeout)
            while args.expand and session.can_expand:
                session.expand(timeout=args.timeout)
            if args.json:
                print(json.dumps(session.current, indent=2))
                break
            _show(session)
            if not args.interactive or session.current["state"] != "asking":
                break
            try:
                reply = input("\nOutput or exclude [optional | reason], Enter to pause > ")
            except EOFError:
                break
            value, _, why = reply.partition("|")
            if not value.strip():
                break
            key = session.current["key"]
            answer = f"{key}={value.strip()}"
            try:
                decision_for(session.current, answer, why)
            except ValueError as exc:
                print(exc)
                continue
            session.advance(answer, why, timeout=args.timeout)
        return 2 if session.current["state"] == "incomplete" else 0
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
