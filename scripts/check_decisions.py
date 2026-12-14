#!/usr/bin/env python3
"""Compare controlled changes, check observations and plan the next measurement."""

import argparse
import csv
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp-server"))

from grap_mcp.evidence import decision_files, decision_review  # noqa: E402


def _artifacts(report):
    yield "report.json", json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    yield "review.html", decision_review.render(report)
    yield "record.csv", decision_files.worksheet(report)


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
        folder.rename(dest)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("question", type=Path, help="decision cases, optional hypotheses and expectations")
    parser.add_argument("--designs", action="store_true", help="use a completed architecture search report as input")
    parser.add_argument("--graph", action="store_true", help="also save the evidence graph with --out")
    parser.add_argument("--observations", type=Path, action="append", default=[], help="filled CSV, repeatable")
    output = parser.add_mutually_exclusive_group(required=True)
    output.add_argument("--out", type=Path, help="create a fresh report directory")
    output.add_argument("--check", type=Path, help="recompute an existing report from the same inputs")
    args = parser.parse_args(argv)
    if args.graph and not args.out:
        parser.error("--graph needs --out")
    try:
        report = decision_files.read(args.question, args.observations, designs=args.designs)
        if args.out:
            _write(report, args.out, args.graph)
        else:
            for name, value in _artifacts(report):
                if (args.check / name).read_bytes() != value.encode():
                    raise ValueError(f"{name} differs from the recomputed result")
            print("Reproduced the decision report and worksheet.")
        print(decision_review.summary(report))
        print("Review ", (args.out or args.check) / "review.html")
    except (OSError, ValueError, RecursionError, csv.Error) as exc:
        parser.error(str(exc))
    return 0 if report["state"] == "resolved" else 1


if __name__ == "__main__":
    sys.exit(main())
