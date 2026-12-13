#!/usr/bin/env python3
"""Discover checks from requirements or trace a local evidence archive."""

from __future__ import annotations

import argparse
import json
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import BadZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp-server"))

from grap_mcp.evidence.bundle import Bundle  # noqa: E402
from grap_mcp.evidence.replay import load_rules, review_temporal  # noqa: E402
from grap_mcp.evidence.temporal_review import display_temporal, render_temporal  # noqa: E402
from grap_mcp.evidence.proposals import discover, draft_plan, standalone  # noqa: E402
from grap_mcp.evidence.review import render_comparisons, render_discovery, render_review  # noqa: E402
from grap_mcp.readers.arxml import ArxmlError  # noqa: E402


def inspect(bundle, args, pygrap):
    if not (args.requirement or args.signal or args.matrix or args.gaps or args.discover
            or args.contradictions or args.temporal):
        counts = Counter((a.project, a.revision) for a in bundle.artifacts)
        return dict(revisions=[dict(project=p, revision=r, files=n)
                               for (p, r), n in sorted(counts.items())])
    from grap_mcp.evidence.com import trace_signal
    from grap_mcp.evidence.obligations import assess, load_plan
    from grap_mcp.evidence.verification import Verification

    if not hasattr(pygrap, "PathStep"):
        raise ValueError("rebuild pygrap from this checkout to enable trace_paths")
    if args.temporal:
        rules = load_rules(args.profile or _TEMPORAL_PLAN, archive=True)
        project = args.project or rules["project"]
    elif args.gaps:
        plan = load_plan(args.profile or _DEFAULT_PLAN)
        project = args.project or plan["project"]
    else:
        project = args.project or ("a-comstack" if args.signal else "kyron")
    files = bundle.select(project, args.revision)
    with TemporaryDirectory() as directory:
        graph = (pygrap.ShardedGraph(directory, args.shards) if args.shards > 1
                 else pygrap.IndexedKnowledgeGraph(directory))
        if args.signal:
            return trace_signal(graph, files, args.signal, args.variant)
        verification = Verification(graph, files)
        if args.temporal:
            return review_temporal(rules, verification=verification, events=args.events,
                                   requirement=args.requirement, run_id=args.run)
        if args.contradictions:
            from grap_mcp.evidence.contradictions import contradictions
            return contradictions(verification, requirement=args.requirement, run_id=args.run)
        if args.discover:
            return discover(verification.requirements, project=project, revision=verification.revision,
                            verification=verification, requirement=args.requirement, run_id=args.run)
        if args.gaps:
            return assess(verification, plan, requirement=args.requirement, run_id=args.run)
        if args.matrix:
            data = verification.matrix(run_id=args.run, executed_only=args.executed_only)
            for run in data["runs"]:
                if "artifact" in run:
                    run["identical_xml"] = [
                        dict(revision=a.revision, run_id=a.run_id)
                        for a in bundle.artifacts if a.project == project and a.kind == "junit_xml"
                        and a.sha256 == run["artifact"]["sha256"]
                        and (a.revision, a.path) != (data["revision"], run["artifact"]["path"])
                    ]
            return data
        return verification.trace(args.requirement, run_id=args.run, executed_only=args.executed_only,
                                  parameter=args.parameter)


_DEFAULT_PLAN = Path(__file__).resolve().parents[1] / "examples" / "kyron-obligations.json"
_TEMPORAL_PLAN = _DEFAULT_PLAN.with_name("kyron-temporal.json")


def display_gaps(result):
    rows = result["obligations"]
    scope = result["run_id"] if result["run_id"] is not None else "all runs"
    print(f"Run scope  {scope}    Open requirements  {result['open_requirements']} of {len(rows)}")
    print("  ".join(f"{n} {state}" for state, n in sorted(result["summary"].items())))
    for row in rows:
        checks = row["checks"]
        supported = sum(c["state"] == "sample_passed" for c in checks)
        print(f"\n{row['id']}  {row['state']}  {supported}/{len(checks)} checks with passing samples")
        for check in checks:
            if len(rows) > 1 and check["state"] == "sample_passed":
                continue
            print(f"  {check['state']:21} {check['id']}   {check['claim']}")
            if action := check.get("proposal") or check.get("review"):
                print("    " + action)
            if absent := check.get("missing_from_definition"):
                print(f"    Missing from fixture {check['fixture']}  {absent}")
            if len(rows) == 1 and "family" in check:
                print(f"    {check['family']}  assertion lines {check['assertions']}")
            for report in check.get("observations", []):
                counts = ", ".join(f"{n} {s}" for s, n in sorted(report["counts"].items()))
                print(f"    {report['id']}/{report['attempt']}  {report['origin']}  {counts}")
                if report["missing_values"] and report["origin"] == "executed":
                    print(f"    Without a pass in this report  {report['missing_values']}")


def display_discovery(result):
    rows = result["discovery"]
    print(f"Requirements  {len(rows)}    Candidate checks for review  {sum(result['summary'].values())}")
    if result["run_id"] is not None:
        print(f"Run {result['run_id']}")
    if result["probe_summary"]:
        print("Probes  " + ", ".join(f"{n} {s}" for s, n in result["probe_summary"].items()))
    for row in rows:
        title = "" if row["title"] == row["id"] else "  " + row["title"]
        print(f"\n{row['id']}{title}  ({len(row['checks'])} checks)")
        for check in row["checks"]:
            boundary = check.get("boundary")
            if not boundary and len(rows) > 1:
                continue
            print(f"  {check['claim']}")
            print("  " + (check.get("proposal") or check["review"]))
            if boundary:
                print("  " + boundary["rationale"])
                for p in boundary["probes"]:
                    print(f"    {p['value']:>12}   matches={p['matches']!s:5}   {p['state']:20} {p['reason']}")
            elif guard := check.get("guard"):
                print(f"  Guard  {guard['keyword']} {guard['text']}")
                for scenario in guard.get("scenarios", []):
                    print(f"    {scenario['values']}   applies={scenario['triggers']}")


def display_comparisons(result):
    summary = result["summary"]
    print(f"Compared {summary['compared']} requirements  |  Abstained {summary['abstained']}  |  "
          f"{summary['conflicts']} potential conflicts across {summary['values']} values")
    print(f"Executed results {summary['executed']}  |  Explicit outcomes {summary['recorded']}  |  "
          f"Inputs with failed tests {summary['failed_values']}")
    for row in result["comparisons"]:
        guard = row["guard"]
        print(f"\n{row['id']}  {guard['source']['path']}:{guard['assert_line']}")
        print(f"  {row['rule']['expression']}  /  {guard['owner']}::{guard['method']}")
        for p in row["inputs"]:
            if not (p["conflicts"] or p["failed_test"] or p["probe"]):
                continue
            codes = ", ".join(sorted({t["code"] for t in p["tests"]})) or "-"
            print(f"  {p['value']:12}   rule={p['expected'] or '?':6}   guard={p['entry']:6}   "
                  f"assertion={codes}   Rust test calls={len(p['rust_tests'])}")
            for kind in p["conflicts"]:
                print(f"    ! {kind.replace('_', ' ')}")
            for obs in p["observations"]:
                code = f"  return_code={obs['return_code']}" if obs["return_code"] is not None else ""
                print(f"    {obs['run']}/{obs['attempt']}  {obs['origin']}  {obs['count']} {obs['status']}{code}")
        if row["unbound_tests"]:
            print(f"  Could not bind {len(row['unbound_tests'])} linked test definitions")
    if not result["comparisons"]:
        for r in result["abstentions"]:
            print(f"  {r['id']}  {r['reason']}")
    for err in result["parse_errors"]:
        print(f"  Rust parse error  {err['source']['path']}  {err['reason']}")


def display(result):
    if "verified_files" in result:
        print(f"Verified {result['verified_files']} files   Reference only {result['references_only']}")
    if "revisions" in result:
        for item in result["revisions"]:
            print(f"{item['project']:20} {item['revision']}  {item['files']:3} files")
        return
    print(f"{result['project']} @ {result['revision']}   {result.get('evidence', '')}".rstrip())
    if "temporal" in result:
        display_temporal(result)
        return
    if "comparisons" in result:
        display_comparisons(result)
        return
    if "discovery" in result:
        display_discovery(result)
        return
    if "obligations" in result:
        display_gaps(result)
        return
    if "matrix" in result:
        for run in result["runs"]:
            print(f"{run['id']}/{run['attempt']}  {run['format']}  {run['origin']}"
                  f"  {run['unlinked_cases']} cases without links")
            for other in run.get("identical_xml", []):
                print(f"  identical XML in {other['revision'][:10]} run {other['run_id']}")
        print(f"\n{'Requirement':58} {'Code':>4} {'Tests':>5}  Evidence")
        for row in result["matrix"]:
            print(f"{row['id']:58} {row['code']:4} {row['tests']:5}  {row['evidence']}")
            for run in row["reports"]:
                if run["origin"] == "executed" and set(run["counts"]) != {"passed"}:
                    outcomes = ", ".join(f"{n} {s}" for s, n in sorted(run["counts"].items()))
                    print(f"  {run['id']}  {outcomes}")
        print("\n" + ", ".join(f"{n} {s}" for s, n in result["summary"].items()))
        return
    if "signal" in result:
        print(f"{result['signal']}   {result['configs_checked']} configurations checked")
        for match in result["matches"]:
            source = match["source"]
            print(f"\n{source['path']}   schema {match['release']}   {source['container']}")
            for pdu in match["ipdus"]:
                print(f"  {pdu['direction']}  {pdu['id']}  groups {', '.join(pdu['groups']) or '?'}")
            for name, value in match["parameters"].items():
                if "Timeout" in name or "UpdateBit" in name:
                    print(f"  {name} = {value}")
            for base in match["time_bases"]:
                print(f"  {base['id']}  {base['parameters']}")
            if match["absent"]:
                print("  Absent in container  " + ", ".join(match["absent"]))
        return
    req = result["requirement"]
    print(f"{req['id']}   {req['title']}\n{req['source']['path']}:{req['source']['line']}")
    for source in result["implementation_references"]:
        print(f"  req-Id  {source['path']}:{source['line']}")
    for test in result["definitions"]:
        print(f"  {test['relation']}  {test['family']}  line {test['source']['line']}")
    print("Matching paths after each step (definition, observation, run)", result["widths"])
    print("Matching JUnit paths (observation, run)", result["junit_widths"])
    for run in result["reports"]:
        counts = ", ".join(f"{n} {s}" for s, n in sorted(run["counts"].items()))
        print(f"\n{run['id']}/{run['attempt']}  {run['event']}  {run['format']}  {run['origin']}  {counts}")
        if run["distinct_inputs"]:
            print(f"  {run['distinct_inputs']} distinct resolved (test, parameter) pairs")
        if run["unresolved_inputs"]:
            print(f"  {run['unresolved_inputs']} observations without a decoded integer input")
        if len(run["cases"]) <= 10:
            for case in run["cases"]:
                p = case["input"]
                value = f"{p['fixture']}={p['value']}" if p else "input unknown"
                name = case["case"].split("::", 1)[-1]
                print(f"  {name}  {value}  expected {case['expected_return_code'] or '?'}"
                      f"  {case['status']}  link={case['link']}")
                if case["reason"]:
                    print("    " + case["reason"])
        if any(c["link"] == "link_mismatch" for c in run["cases"]):
            print("  WARNING  JUnit and test definition cite different requirement IDs")


def analyze(args):
    if args.temporal and args.archive.suffix.lower() == ".json":
        if not args.profile:
            raise ValueError("use --profile to supply the checks for local replay")
        if args.run is not None or args.project or args.revision or args.shards != 1 or args.events:
            raise ValueError("local replay takes a profile and optional requirement, without archive selectors")
        return review_temporal(load_rules(args.profile, archive=False), events=args.archive,
                               requirement=args.requirement)
    if args.discover and args.archive.suffix.lower() in {".txt", ".rst", ".reqif"}:
        if args.run is not None or args.revision or args.shards != 1:
            raise ValueError("run, revision and shard selection require an evidence ZIP")
        records = standalone(args.archive)
        digest = next(iter(records.values()))["source"]["sha256"] if records else ""
        return discover(records, project=args.project or args.archive.stem, revision=digest,
                        requirement=args.requirement)
    bundle = Bundle.load(args.archive)
    import pygrap
    try:
        result = inspect(bundle, args, pygrap)
    except pygrap.GraphError as exc:
        raise ValueError(str(exc)) from exc
    result.update(verified_files=len(bundle.artifacts), references_only=len(bundle.references_only))
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help="evidence ZIP, --temporal event JSON or --discover document")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--matrix", action="store_true", help="summarize links for every requirement")
    modes.add_argument("--requirement", help="exact requirement ID")
    modes.add_argument("--signal", help="COM signal short name or absolute ECUC path")
    reviews = parser.add_mutually_exclusive_group()
    reviews.add_argument("--gaps", action="store_true", help="check the obligation plan, optionally for one requirement")
    reviews.add_argument("--discover", action="store_true", help="derive candidate checks from requirement text")
    reviews.add_argument("--contradictions", action="store_true", help="compare numeric rules, Rust guards, tests and runs")
    reviews.add_argument("--temporal", action="store_true", help="audit temporal evidence or replay timestamped events")
    parser.add_argument("--events", type=Path, help="external event JSON to match to a --temporal archive")
    parser.add_argument("--fail-on-violation", action="store_true",
                        help="exit 1 for a violation, 2 for incomplete --temporal evidence")
    parser.add_argument("--fail-on-conflict", action="store_true",
                        help="exit 1 for any conflicting input with --contradictions")
    parser.add_argument("--draft-plan", type=Path, help="export --discover proposals as a new JSON plan")
    parser.add_argument("--profile", type=Path, help="JSON rules for --gaps or --temporal")
    parser.add_argument("--fail-on-gap", action="store_true", help="exit 1 for any open requirement with --gaps")
    parser.add_argument("--project", help="defaults to kyron for requirements, a-comstack for signals")
    parser.add_argument("--revision", default="", help="unambiguous revision prefix")
    parser.add_argument("--variant", help="exact project-relative ARXML file")
    parser.add_argument("--run", type=int, help="restrict observations to one Actions run")
    parser.add_argument("--executed-only", action="store_true", help="only reports with execution evidence")
    parser.add_argument("--parameter", type=int, help="raw integer pytest parameter before transformation")
    parser.add_argument("--shards", type=int, default=1, help="1 for a local graph, 2-64 for a cluster")
    outputs = parser.add_mutually_exclusive_group()
    outputs.add_argument("--json", action="store_true", help="all matched cases and source locators")
    outputs.add_argument("--html", type=Path, help="write a new offline review")
    args = parser.parse_args(argv)
    review = args.gaps or args.discover or args.contradictions or args.temporal
    if review and (args.signal or args.matrix or args.parameter is not None or args.executed_only):
        parser.error("reviews accept --requirement and --run and retain all selected evidence")
    if args.fail_on_conflict and not args.contradictions:
        parser.error("--fail-on-conflict requires --contradictions")
    if not args.temporal and (args.events or args.fail_on_violation):
        parser.error("--events and --fail-on-violation require --temporal")
    if args.profile and not (args.gaps or args.temporal):
        parser.error("--profile requires --gaps or --temporal")
    if not args.gaps and args.fail_on_gap:
        parser.error("--fail-on-gap requires --gaps")
    if not args.discover and args.draft_plan:
        parser.error("--draft-plan requires --discover")
    if not review and args.html:
        parser.error("--html requires a review mode")
    if not args.signal and args.variant:
        parser.error("--variant requires --signal")
    if not args.requirement and args.parameter is not None:
        parser.error("--parameter requires --requirement")
    if not (args.requirement or args.matrix or review) and (args.run is not None or args.executed_only):
        parser.error("run filters require --requirement, --matrix or a review mode")
    if not (args.requirement or args.signal or args.matrix or review) and (args.project or args.revision):
        parser.error("select an analysis mode to choose a project revision")
    if not 1 <= args.shards <= 64:
        parser.error("--shards must be between 1 and 64")
    try:
        if args.draft_plan and args.html and args.draft_plan.resolve() == args.html.resolve():
            parser.error("choose distinct paths for the draft and the review")
        for path in (args.html, args.draft_plan):
            if path and path.exists():
                parser.error(f"output already exists: {path}")
        result = analyze(args)
        if args.draft_plan:
            with args.draft_plan.open("x", encoding="utf-8") as output:
                json.dump(draft_plan(result), output, indent=2, ensure_ascii=False)
                output.write("\n")
        if args.html:
            if args.temporal:
                render = render_temporal
            elif args.contradictions:
                render = render_comparisons
            else:
                render = render_discovery if args.discover else render_review
            with args.html.open("x", encoding="utf-8") as output:
                output.write("\n".join(render(result)))
    except (OSError, ImportError, ValueError, BadZipFile, KeyError, TypeError, SyntaxError,
            ET.ParseError, ArxmlError) as exc:
        parser.error(str(exc))
    if args.html:
        if args.temporal:
            print(f"Wrote {args.html}   " + ", ".join(f"{n} {s}" for s, n in result["summary"].items()))
        elif args.contradictions:
            print(f"Wrote {args.html}   Conflicting inputs  {result['summary']['conflicts']}")
        elif args.discover:
            print(f"Wrote {args.html} with {len(result['discovery'])} requirements for review")
        else:
            print(f"Wrote {args.html} with {result['open_requirements']} open requirements")
    elif args.json:
        print(json.dumps(result, indent=2))
    else:
        display(result)
    if args.fail_on_gap and result["open_requirements"]:
        raise SystemExit(1)
    if args.fail_on_violation:
        if result["summary"].get("violated"):
            raise SystemExit(1)
        if set(result["summary"]) != {"observed"}:
            raise SystemExit(2)
    if args.fail_on_conflict:
        if result["summary"]["conflicts"]:
            raise SystemExit(1)
        if not result["comparisons"] or result["parse_errors"]:
            raise SystemExit(2)


if __name__ == "__main__":
    main()
