#!/usr/bin/env python3
"""Compare controlled changes, check observations and plan the next measurement."""

import argparse
import csv
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp-server"))

from grap_mcp.evidence import decision_files, decision_review  # noqa: E402


def _artifacts(report):
    yield "report.json", json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    yield "review.html", decision_review.render(report)
    yield "record.csv", decision_files.worksheet(report)
    if candidates := report.get("discovery", {}).get("candidates"):
        # All fitted tables are exported, including any subsequently refuted by holdout data.
        question = dict(report["spec"], models={c["id"]: c["answers"] for c in candidates})
        yield "hypotheses.json", json.dumps(question, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    if study := report.get("workloads"):
        from grap_mcp.evidence import workload_study
        yield "workloads.csv", workload_study.export(study)
        if "choice" in study:
            yield "robust-design.json", json.dumps(study["choice"]["settings"], indent=2, allow_nan=False) + "\n"


def _publish(folder, dest):
    # Newly created graph files can briefly block a directory rename on Windows.
    for delay in (0.02, 0.05, 0.1, 0.2):
        try:
            folder.rename(dest)
            return
        except PermissionError as exc:
            if getattr(exc, "winerror", None) not in (5, 32) or dest.exists():
                raise
            time.sleep(delay)
    folder.rename(dest)


def _write(report, dest, graph):
    if dest.exists():
        raise ValueError(f"use a new directory or --check {dest}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=dest.parent) as temp:
        folder = Path(temp) / "result"
        folder.mkdir()
        for name, value in _artifacts(report):
            (folder / name).write_bytes(value.encode())
        if graph:
            try:
                import pygrap
            except ImportError as exc:
                raise ValueError("--graph needs pygrap from this checkout") from exc
            from grap_mcp.evidence import decision_graph
            index = decision_graph.record(pygrap.IndexedKnowledgeGraph(str(folder / "graph")), report)
            (folder / "graph-index.json").write_bytes((json.dumps(index, indent=2) + "\n").encode())
        _publish(folder, dest)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("question", type=Path, help="decision cases, optional hypotheses and expectations")
    parser.add_argument("--designs", action="store_true", help="use a completed architecture search report as input")
    parser.add_argument("--scenario", action="append", nargs=2, metavar=("NAME", "REPORT"), default=[],
                        help="require feasibility under another reported workload with --designs, repeatable")
    parser.add_argument("--graph", action="store_true", help="also save the evidence graph with --out")
    parser.add_argument("--observations", type=Path, action="append", default=[], help="filled CSV, repeatable")
    parser.add_argument("--explain", action="store_true", help="seek missing conditions when no model fits")
    parser.add_argument("--holdout", type=Path, action="append", default=[],
                        help="test proposed explanations on fresh readings after fitting, repeatable")
    output = parser.add_mutually_exclusive_group(required=True)
    output.add_argument("--out", type=Path, help="create a fresh report directory")
    output.add_argument("--check", type=Path, help="recompute an existing report from the same inputs")
    args = parser.parse_args(argv)
    if args.graph and not args.out:
        parser.error("--graph needs --out")
    try:
        report = decision_files.read(args.question, args.observations, designs=args.designs, scenarios=args.scenario,
                                     explain=args.explain, holdout=args.holdout)
        if args.out:
            _write(report, args.out, args.graph)
        else:
            optional = {"workloads.csv", "robust-design.json", "hypotheses.json"}
            for name, value in _artifacts(report):
                optional.discard(name)
                if (args.check / name).read_bytes() != value.encode():
                    raise ValueError(f"{name} differs from the recomputed result")
            for name in sorted(optional):
                if (args.check / name).exists():
                    raise ValueError(f"unexpected {name}")
            print("Reproduced the decision report and worksheet.")
        print(decision_review.summary(report))
        print("Review ", (args.out or args.check) / "review.html")
    except (OSError, ValueError, RecursionError, csv.Error) as exc:
        parser.error(str(exc))
    return 0 if report["state"] == "resolved" else 1


if __name__ == "__main__":
    sys.exit(main())
