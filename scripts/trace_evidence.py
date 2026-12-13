#!/usr/bin/env python3
"""Verify a local evidence archive and trace requirements or COM configuration."""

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

import pygrap  # noqa: E402

from grap_mcp.evidence.bundle import Bundle  # noqa: E402
from grap_mcp.evidence.com import trace_signal  # noqa: E402
from grap_mcp.evidence.verification import Verification  # noqa: E402
from grap_mcp.readers.arxml import ArxmlError  # noqa: E402


def inspect(bundle, args):
    if not (args.requirement or args.signal or args.matrix):
        counts = Counter((a.project, a.revision) for a in bundle.artifacts)
        return dict(revisions=[dict(project=p, revision=r, files=n)
                               for (p, r), n in sorted(counts.items())])
    if not hasattr(pygrap, "PathStep"):
        raise ValueError("rebuild pygrap from this checkout to enable trace_paths")
    project = args.project or ("a-comstack" if args.signal else "kyron")
    files = bundle.select(project, args.revision)
    with TemporaryDirectory() as directory:
        graph = (pygrap.ShardedGraph(directory, args.shards) if args.shards > 1
                 else pygrap.IndexedKnowledgeGraph(directory))
        if args.signal:
            return trace_signal(graph, files, args.signal, args.variant)
        verification = Verification(graph, files)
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


def display(result):
    print(f"Verified {result['verified_files']} files   Reference only {result['references_only']}")
    if "revisions" in result:
        for item in result["revisions"]:
            print(f"{item['project']:20} {item['revision']}  {item['files']:3} files")
        return
    print(f"{result['project']} @ {result['revision']}   {result.get('evidence', '')}".rstrip())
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


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help="ZIP containing manifest.jsonl and raw/")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--matrix", action="store_true", help="summarize links for every requirement")
    modes.add_argument("--requirement", help="exact requirement ID")
    modes.add_argument("--signal", help="COM signal short name or absolute ECUC path")
    parser.add_argument("--project", help="defaults to kyron for requirements, a-comstack for signals")
    parser.add_argument("--revision", default="", help="unambiguous revision prefix")
    parser.add_argument("--variant", help="exact project-relative ARXML file")
    parser.add_argument("--run", type=int, help="restrict observations to one Actions run")
    parser.add_argument("--executed-only", action="store_true", help="only reports with execution evidence")
    parser.add_argument("--parameter", type=int, help="raw integer pytest parameter before transformation")
    parser.add_argument("--shards", type=int, default=1, help="1 for a local graph, 2-64 for a cluster")
    parser.add_argument("--json", action="store_true", help="all matched cases and source locators")
    args = parser.parse_args(argv)
    if not args.signal and args.variant:
        parser.error("--variant requires --signal")
    if not args.requirement and args.parameter is not None:
        parser.error("--parameter requires --requirement")
    if not (args.requirement or args.matrix) and (args.run is not None or args.executed_only):
        parser.error("run filters require --requirement or --matrix")
    if not (args.requirement or args.signal or args.matrix) and (args.project or args.revision):
        parser.error("choose --matrix, --requirement or --signal to select a project revision")
    if not 1 <= args.shards <= 64:
        parser.error("--shards must be between 1 and 64")
    try:
        bundle = Bundle.load(args.archive)
        result = inspect(bundle, args)
    except (OSError, ValueError, BadZipFile, KeyError, TypeError, SyntaxError,
            ET.ParseError, ArxmlError, pygrap.GraphError) as exc:
        parser.error(str(exc))
    result.update(verified_files=len(bundle.artifacts), references_only=len(bundle.references_only))
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        display(result)


if __name__ == "__main__":
    main()
