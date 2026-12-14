#!/usr/bin/env python3
"""Learn controllers or compare delayed and stateful DBC signal rules on separate recordings."""

import argparse
import csv
from io import StringIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp-server"))

from grap_mcp.evidence import recordings, state_rust, trace_learning, trace_review  # noqa: E402


def _signal_review(report):
    if report["format"] == "grap-signal-clock-v1":
        from grap_mcp.evidence import clock_review
        return clock_review
    if report["format"] == "grap-signal-delays-v1":
        from grap_mcp.evidence import signal_review
        return signal_review
    if report["format"] == "grap-signal-memory-v1":
        from grap_mcp.evidence import memory_review
        return memory_review


def _experiments(data, *, blind=False):
    stream = StringIO()
    writer = csv.writer(stream, lineterminator="\n")
    if blind:
        writer.writerow(["run", "us", "event", "output"])
    else:
        writer.writerow(["run", "step", "us", "event", *(f"predicted_{n}" for n in data["ranks"])])
    for i, probe in enumerate(data["probes"], 1):
        for j, step in enumerate([*probe["history"], probe], 1):
            if blind:
                writer.writerow([i, step["us"], step["event"], ""])
            else:
                values = probe["predicted"] if step is probe else [step["predicted"]] * len(data["ranks"])
                writer.writerow([i, j, step["us"], step["event"], *values])
    return stream.getvalue()


def _json(data):
    return json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n"


def _artifacts(report):
    yield "report.json", _json(report)
    if review := _signal_review(report):
        yield "review.html", review.render(report)
        if report["fit"].get("rust_checks"):
            from grap_mcp.evidence import signal_memory
            yield "controllers.rs", signal_memory.rust(report)
        if "probe" in report["fit"]:
            yield "clock-bands.csv", review.bands_csv(report)
        if (report.get("experiments") or report.get("search", {}).get("steps")
                or report["fit"].get("probe", {}).get("steps")):
            yield "experiments.csv", review.experiments_csv(report)
            yield "record.csv", review.experiments_csv(report, blind=True)
        return
    yield "review.html", trace_review.render(report)
    fit = report["fit"]
    if fit["candidates"]:
        train = (r for r in report["recordings"]["runs"] if r["split"] == "train")
        yield "controllers.rs", state_rust.standalone(fit["candidates"], train)
        if fit["experiments"]["probes"]:
            yield "experiments.csv", _experiments(fit["experiments"])
            yield "record.csv", _experiments(fit["experiments"], blind=True)


def _write(report, dest, graph):
    if dest.exists():
        raise ValueError(f"use a new output directory or --check {dest}")
    if graph:
        try:
            import pygrap
        except ImportError as exc:
            raise ValueError("--graph needs pygrap from this checkout") from exc
        from grap_mcp.evidence import trace_graph
    dest.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=dest.parent) as temp:
        folder = Path(temp) / "result"
        folder.mkdir()
        for name, value in _artifacts(report):
            (folder / name).write_bytes(value.encode())
        if graph:
            record = {"grap-signal-clock-v1": trace_graph.record_clock,
                      "grap-signal-memory-v1": trace_graph.record_memory,
                      "grap-signal-delays-v1": trace_graph.record_signals}.get(report["format"], trace_graph.record)
            index = record(pygrap.IndexedKnowledgeGraph(str(folder / "graph")), report)
            (folder / "graph-index.json").write_bytes(_json(index).encode())
        folder.rename(dest)


def _check(report, dest):
    """Regenerate from explicit inputs. Never open a path taken from a saved report."""
    expected = set()
    for name, value in _artifacts(report):
        expected.add(name)
        if (dest / name).read_bytes() != value.encode():
            raise ValueError(f"{name} differs from the recomputed result")
    for optional in {"controllers.rs", "experiments.csv", "record.csv", "clock-bands.csv"} - expected:
        if (dest / optional).exists():
            raise ValueError(f"unexpected {optional}")
    print("Reproduced the report and its exports from the supplied recordings.")


def _summary(report, dest):
    if review := _signal_review(report):
        print(review.summary(report))
        print(f'Review  {dest / "review.html"}')
        return
    print(trace_review.title(report))
    fit, stats = report["fit"], report["training"]
    print(f'  Training  {stats["runs"]} runs  {stats["samples"]} observations  {stats["new_prefixes"]} prefixes')
    if conflicts := report["conflicts"]:
        first = conflicts[0]
        print(f'  {len(conflicts)} conflicts. Shortest at step {first["length"]}.')
        for ref in first["rows"][:10]:
            print(f'    {ref["run"]} line {ref["line"]} returned {ref["output"]}')
    info = fit.get("search", {})
    if info.get("truncated") or info.get("sampled"):
        print("  The search or build limit was reached. Other designs may fit.")
    for plan in fit["candidates"]:
        cuts = ", ".join(f"{e} >= {t} us" for e, op in plan["actions"].items() for t in op["cuts"])
        print(f'  #{plan["rank"]}  {plan["states"]} states  {len(plan["defaults"])} assumptions  {cuts}'.rstrip())
    for i, probe in enumerate(fit.get("experiments", {}).get("probes", []), 1):
        word = " -> ".join(f'{r["event"]}@{r["us"]}' for r in [*probe["history"], probe])
        print(f'  Experiment {i}  {word} us  predictions {probe["predicted"]}')
    for row in report.get("holdout", {}).get("scores", []):
        detail = ""
        if row["failures"]:
            ref = row["failures"][0]
            detail = f'  {ref["run"]} line {ref["line"]}  predicted {ref["predicted"]}  observed {ref["output"]}'
        print(f'  Holdout #{row["rank"]}  {row["state"]}{detail}')
    print(f'Review  {dest / "review.html"}')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("training", nargs="+", type=Path, help="training CSV, JSONL or mapped candump files")
    parser.add_argument("--holdout", action="append", type=Path, default=[], help="test-only file, repeatable")
    parser.add_argument("--can-map", type=Path, help="reset and sample frame definitions for candump")
    parser.add_argument("--dbc", type=Path, help="CAN database for asynchronous signal comparisons")
    parser.add_argument("--signals", type=Path, help="predicates and delay_us, memory or clock settings for --dbc")
    parser.add_argument("--limit", type=int, help="maximum shortlisted controllers (1-8, default 8)")
    parser.add_argument("--depth", type=int, help="maximum events in a proposed experiment (1-8, default 5)")
    output = parser.add_mutually_exclusive_group(required=True)
    output.add_argument("--out", type=Path, help="write a fresh report directory")
    output.add_argument("--check", type=Path, help="recompute an existing report and text exports")
    parser.add_argument("--graph", action="store_true", help="also save a native evidence graph with --out")
    args = parser.parse_args(argv)
    if args.check and args.graph:
        parser.error("--graph needs --out")
    if bool(args.dbc) != bool(args.signals):
        parser.error("use --dbc and --signals together")
    if args.dbc and (args.can_map or args.limit is not None or args.depth is not None):
        parser.error("--can-map, --depth and --limit apply only to paired recordings")
    try:
        if args.dbc:
            from grap_mcp.evidence import signal_capture, signal_clock, signal_delays, signal_memory
            data = signal_capture.read(args.training, args.holdout, args.dbc, args.signals)
            analysis = next(module for mode, module in (("clock", signal_clock), ("memory", signal_memory),
                                                        ("delay_us", signal_delays)) if mode in data["config"])
            report = analysis.analyze(data)
        else:
            data = recordings.read(args.training, args.holdout, args.can_map)
            report = trace_learning.learn(data, limit=8 if args.limit is None else args.limit,
                                          depth=5 if args.depth is None else args.depth)
        if args.check:
            _check(report, args.check)
        else:
            _write(report, args.out, args.graph)
        _summary(report, args.out or args.check)
    except ImportError as exc:
        parser.error(f"{exc}. DBC decoding needs the project's cantools dependency.")
    except (OSError, ValueError, RecursionError, RuntimeError, ArithmeticError) as exc:
        parser.error(str(exc))
    return 0 if report["state"] in ("learned", "matched", "repeated", "single", "ambiguous") else 1


if __name__ == "__main__":
    raise SystemExit(main())
