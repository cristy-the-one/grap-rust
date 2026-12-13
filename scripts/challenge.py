#!/usr/bin/env python3
"""Generate independent Rust tests from declared laws. Optionally run and measure them."""

import argparse
import json
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "mcp-server"))

import pygrap  # noqa: E402
from grap_mcp.evidence import hidden, timed  # noqa: E402
from grap_mcp.evidence.cargo_project import CargoProject  # noqa: E402
from grap_mcp.evidence.challenge import challenge  # noqa: E402
from grap_mcp.evidence.challenge_review import render_challenge  # noqa: E402
from grap_mcp.evidence.impact_campaign import save  # noqa: E402


def _print_adequacy(trial, evidence):
    print(f'    Specification adequacy  {trial["state"]}  up to {trial["depth"]} events  '
          f'{trial.get("reason", "")}'.rstrip())
    if trial["state"] not in ("confirmed", "no_difference"):
        return
    print(f'      {len(trial["ranks"])} certified controllers  {trial["cells"]} symbolic regions  '
          f'{trial["separated"]}/{trial["pairs"]} pairs distinguished')
    if trial["unresolved"]:
        print(f'      Unresolved within this search  {trial["unresolved"]}')
    if trial["state"] == "confirmed":
        print(f'      Minimum set of {len(trial["questions"])} first-disagreement questions within this search')
        original = trial["original"]
        if original["state"] == "measured":
            print(f'      Original returned {original["values"]}  matching designs on these questions {original["matches"]}')
        else:
            print(f'      Original comparison incomplete  {original["reason"]}')
        for q in trial["questions"]:
            print(f'      Q{q["probe"]}  {q["prompt"]}')
            for item in q["alternatives"]:
                print(f'        {item["value"]}  candidates {item["ranks"]}  {evidence / item["law"]}')
        if len(trial["questions"]) > 1:
            for answer in trial["answers"]:
                path = evidence / answer["law"] if "law" in answer else "suite limit reached"
                print(f'      Together  {answer["values"]}  candidates {answer["ranks"]}  {path}')


def _print_comparison(comparison, evidence):
    print(f'    Comparison  {comparison["state"]}  {comparison.get("reason", "")}'.rstrip())
    for question in comparison.get("questions", []):
        print(f'      Outside model  {question["prompt"]}')
        for item in question["alternatives"]:
            print(f'        {item["value"]}  candidates {item["ranks"]}  '
                  f'{evidence / item["law"]}')
    if "clarification" in comparison:
        print("      " + comparison["clarification"])
    trial = comparison.get("generalization")
    if not trial:
        return
    print(f'    Generalization  {trial["state"]}  {trial.get("reason", "")}'.rstrip())
    if "reason" in trial:
        return
    for rule in trial["rules"]:
        when = "sampled delays" if rule["scope"] == "state" else f'{rule["delays_us"][0]} us'
        fits = [v["rank"] for v in rule["evaluations"] if v["state"] == "fits"]
        print(f'      {rule["state"]} / {rule["event"]} = {rule["expect"]}  {when}  '
              f'{rule["tested"]}/{rule["total"]} tested  {rule["verdict"]}  fits {fits}')
        if "common_witness" in rule:
            probe = trial["probes"][rule["common_witness"] - 1]
            word = " -> ".join(f'{s["event"]}@{s["us"]}' for s in [*probe["history"], probe])
            outputs = sorted({row["actual"] for row in probe["responses"]})
            print(f'        All resets failed  {word}  observed {outputs}')
        if "law" in rule:
            print(f'        Hypothesis  {evidence / rule["law"]}')
        elif "export_issue" in rule:
            print(f'        {rule["export_issue"]}')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path, help="Cargo library checkout")
    parser.add_argument("--profile", required=True, type=Path, help="function and test links by requirement")
    parser.add_argument("--laws", required=True, type=Path, help="typed laws and finite input domains")
    parser.add_argument("--out", required=True, type=Path, help="new directory for generated tests and evidence")
    parser.add_argument("--run", action="store_true", help="build and run trusted Rust code in a temporary copy")
    parser.add_argument("--mutate", action="append", default=[], metavar="FUNCTION",
                        help="also measure detections on edits in src/file.rs::function (repeatable)")
    parser.add_argument("--limit", type=int, default=16, help="maximum number of edits")
    parser.add_argument("--shrink-limit", type=int, default=32,
                        help="maximum shorter histories to try per failing state machine (1-512)")
    parser.add_argument("--diagnose", action="store_true",
                        help="trace retained state and test individual resets in isolated copies with --run")
    parser.add_argument("--diagnosis-limit", type=int, default=8,
                        help="maximum reset candidates per failing state machine (1-32)")
    parser.add_argument("--distinguish", action="store_true",
                        help="include diagnosis and compare verified resets on inputs outside the model with --run")
    parser.add_argument("--probe-limit", type=int, default=32,
                        help="maximum exploratory inputs per failing law with --distinguish (1-128)")
    parser.add_argument("--generalize", action="store_true",
                        help="include --distinguish and test possible answers across histories and time boundaries")
    parser.add_argument("--generalize-limit", type=int, default=128,
                        help="maximum additional history and delay combinations per failing law (1-512)")
    parser.add_argument("--synthesize", action="store_true",
                        help="infer smaller controllers from the supplied laws and verify them with --run")
    parser.add_argument("--synthesis-limit", type=int,
                        help="maximum implementations per method (1-8, default 2 or 8 with adequacy or timed searches)")
    parser.add_argument("--hidden", action="store_true",
                        help="include --prove and infer hidden states and inter-event delay bands")
    parser.add_argument("--composed", action="store_true",
                        help="include --prove and infer two timed transitions into and out of an observed mode")
    parser.add_argument("--guarded", action="store_true",
                        help="include --prove and infer a conditional update using mode, elapsed time or clock order")
    parser.add_argument("--timed", action="store_true",
                        help="include --prove and infer up to two clocks, a mode bit and multiple cutoffs")
    parser.add_argument("--prove", action="store_true",
                        help="include synthesis and require a checked invariant over every modeled history with --run")
    parser.add_argument("--proof-limit", type=int, default=4096,
                        help="maximum reachable states per candidate across its laws (1-65536)")
    parser.add_argument("--adequacy", action="store_true",
                        help="include --prove and find a minimum set of questions separating certified designs")
    parser.add_argument("--adequacy-depth", type=int, default=4,
                        help="maximum events per adequacy question including the final observation (1-5)")
    parser.add_argument("--timeout", type=float, default=10, help="seconds per test execution")
    parser.add_argument("--json", action="store_true", help="print the complete challenge report")
    args = parser.parse_args(argv)
    if not 0 < args.timeout < float("inf") or args.limit < 1:
        parser.error("timeout and edit limit must be positive and finite")
    try:
        template = None
        if args.run and args.mutate:
            template = (HERE / "templates" / "impact_runtime.rs").read_text("utf-8")
        result = challenge(CargoProject(args.project), args.profile, args.laws, args.out, run=args.run,
                           mutate=args.mutate, template=template, limit=args.limit, timeout=args.timeout,
                           shrink_limit=args.shrink_limit, diagnose=args.diagnose, diagnosis_limit=args.diagnosis_limit,
                           distinguish=args.distinguish, probe_limit=args.probe_limit,
                           generalize=args.generalize, generalize_limit=args.generalize_limit,
                           synthesize=args.synthesize, synthesis_limit=args.synthesis_limit,
                           prove=args.prove, proof_limit=args.proof_limit, expanded=args.timed, guarded=args.guarded,
                           composed=args.composed, hidden=args.hidden,
                           adequacy=args.adequacy, adequacy_depth=args.adequacy_depth)
        save(args.out / "challenge.json", result)
        with (args.out / "review.html").open("x", encoding="utf-8", newline="") as file:
            file.write(render_challenge(result))
    except (OSError, ValueError, ImportError, TypeError, KeyError, subprocess.TimeoutExpired, pygrap.GraphError) as exc:
        parser.error(str(exc))
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(result["state"].upper(), result["project"])
        for key, law in result["laws"].items():
            print(f'  {key}  {len(law["cases"])} planned cases  {law["state"]}')
            if example := law.get("witness"):
                print(f'    Case {example["number"]}  {example["observed"]}')
                if "failure" not in example:
                    print(f'    {example["inputs"]}')
            if reduced := law.get("reduction"):
                print(f'    {reduced["status"]}  {reduced["original"]} to {len(reduced["steps"])} events')
                print("    " + " -> ".join(f'{s["event"]}@{s["us"]}' for s in reduced["steps"]))
            if diag := law.get("diagnosis"):
                print(f'    Diagnosis  {diag["state"]}  {diag.get("reason", "")}'.rstrip())
                for plan in diag.get("candidates", []):
                    print(f'      {plan["rank"]}. {diag["path"]}:{plan["line"]}  {plan["event"]}  '
                          f'{plan["field"]} = {plan["initial"]}  {plan["state"]}')
                    if "patch" in plan:
                        print(f'         First change at step {plan["first_difference"]}  '
                              f'{args.out / "evidence" / plan["patch"]}')
                if comparison := diag.get("comparison"):
                    _print_comparison(comparison, args.out / "evidence")
        if "regression" in result:
            print(f'Replay laws  {args.out / result["regression"]["rules"]}')
        for data in result.get("synthesis", []):
            print(f'  Synthesis  {data["function"]}  {data["state"]}  {data.get("reason", "")}'.rstrip())
            for family in data.get("families", []):
                if family["family"] == "hidden":
                    info = data["hidden"]
                    print(f'    Hidden states  {info["alphabets"]} delay partitions  {info["tried"]} state choices')
                    if info["truncated"] or info["sampled"]:
                        print("    The search or build limit was reached. Other designs may fit.")
                    continue
                print(f'    {family["family"]}  {family["fits"]}/{family["tried"]} policies fit')
            if data.get("timed", {}).get("truncated"):
                print("    Timed search reached a limit. Additional designs may fit.")
            if data.get("guarded", {}).get("truncated"):
                print("    Guard search reached a limit. Additional designs may fit.")
            if info := data.get("composed"):
                print(f'    Paired transitions  {info["charts"]} mode assignments  {info["splits"]} timing splits')
                if info["truncated"]:
                    print("    Composition reached a limit. Additional designs may fit.")
                if info["sampled"]:
                    print("    The build shortlist covers only a sample of fitting designs.")
            for plan in data["candidates"]:
                print(f'    #{plan["rank"]}  {plan["family"]}  {plan["state"]}  {plan.get("reason", "")}'.rstrip())
                if plan["family"] == "hidden":
                    print(f'      {hidden.describe(plan)}  lower bound {plan["lower_bound"]}  '
                          f'{len(plan["distinctions"])} distinguishing pairs  {len(plan["defaults"])} defaults')
                for event, op in plan["actions"].items():
                    if isinstance(op, dict) and "guard" in op:
                        print(f'      {event}  {timed.describe_action(op)}')
                if pair := plan.get("guard_interval_us"):
                    print(f'      Guard range on training histories  {pair[0]}–{pair[1]} µs')
                for event, (low, high) in plan.get("guard_intervals_us", {}).items():
                    print(f'      {event} range on this execution  {low}-{high} µs')
                if proof := plan.get("proof"):
                    for key, counts in proof["models"].items():
                        print(f'      {key}  {counts["state"]}  {counts["states"]} states  {counts["checks"]} checks')
                    if "certificate" in proof:
                        print(f'      Certificate  {args.out / "evidence" / proof["certificate"]}')
                    if proof["state"] == "counterexample":
                        ex = proof["counterexample"]
                        last = ex["steps"][-1]
                        print(f'      {last["event"]}@{last["us"]} us  expected {last["expect"]}, got {ex["actual"]}'
                              f'  {plan["remaining_fits"]} policies fit after refinement')
                        print(f'      Replay  {args.out / "evidence" / ex["source"]}')
                if "patch" in plan:
                    print(f'      {args.out / "evidence" / plan["patch"]}')
            if "adequacy" in data:
                _print_adequacy(data["adequacy"], args.out / "evidence")
            trial = data.get("comparison", {})
            if trial.get("state") == "distinguished":
                probe = trial["probes"][0]
                word = " -> ".join(f'{r["event"]}@{r["us"]}' for r in [*probe["history"], probe])
                values = ", ".join(f'#{r["rank"]} returned {r["actual"]}' for r in probe["responses"])
                print(f'    Outside model  {word}  {values}')
                for option in trial["question"]["alternatives"]:
                    print(f'      If {option["value"]}  {args.out / "evidence" / option["law"]}')
        if rows := result["measurements"]:
            for name in ("first", "additional", "shared", "existing", "missed"):
                print(f'  {name}  {sum(r["state"] == name for r in rows)}')
        for issue in result.get("issues", []):
            print(f'  {issue}')
        print(f'Review  {args.out / "review.html"}')
    return result["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())
