#!/usr/bin/env python3
"""Learn controllers, discover hidden variables and compare DBC signal or task hypotheses."""

import argparse
from collections.abc import Callable
import csv
from dataclasses import dataclass
from functools import cache
from io import StringIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import ModuleType

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp-server"))

from grap_mcp.evidence import recordings, state_rust, trace_learning, trace_review  # noqa: E402
from grap_mcp.evidence.report_files import publish as _publish  # noqa: E402


@dataclass(frozen=True)
class TraceMode:
    analyze: Callable
    review: ModuleType
    record: Callable
    trials: Callable
    extras: tuple[tuple[str, Callable], ...] = ()


@cache
def _modes():
    """Keep each analysis, its review, exports and graph together."""
    from grap_mcp.evidence import chain_change_review, chain_design_review, chain_resource_review, chain_review
    from grap_mcp.evidence import context_search, context_review
    from grap_mcp.evidence import clock_review, memory_review, signal_review, trace_graph
    from grap_mcp.evidence import signal_chain, signal_clock, signal_delays, signal_memory

    return {
        "context": TraceMode(context_search.analyze, context_review, trace_graph.record_context,
                             lambda r: r["fit"].get("plan", {}).get("probes"),
                             (("context.json", lambda r: _json(dict(r["fit"], config=r["config"]))),
                              ("context.csv", context_review.values_csv),
                              ("instrumentation.json", lambda r: _json(r["instrumentation"])))),
        "delay_us": TraceMode(signal_delays.analyze, signal_review, trace_graph.record_signals,
                               lambda r: r["experiments"]),
        "memory": TraceMode(signal_memory.analyze, memory_review, trace_graph.record_memory,
                             lambda r: r["search"]["steps"],
                             (("controllers.rs", lambda r: signal_memory.rust(r) if r["fit"].get("rust_checks") else None),)),
        "clock": TraceMode(signal_clock.analyze, clock_review, trace_graph.record_clock,
                            lambda r: r["fit"]["probe"].get("steps"), (("clock-bands.csv", clock_review.bands_csv),)),
        "chain": TraceMode(signal_chain.analyze, chain_review, trace_graph.record_chain,
                            lambda r: r["plan"]["experiments"],
                            (("task-chains.csv", chain_review.chains_csv),
                             ("what-if.csv", chain_change_review.export),
                             ("resources.csv", chain_resource_review.export),
                             ("designs.csv", chain_design_review.export),
                             ("chosen-design.json", chain_design_review.selected))),
    }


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


def _artifacts(report, mode):
    yield "report.json", _json(report)
    if mode:
        yield "review.html", mode.review.render(report)
        for name, export in mode.extras:
            if (value := export(report)) is not None:
                yield name, value
        if mode.trials(report):
            yield "experiments.csv", mode.review.experiments_csv(report)
            yield "record.csv", mode.review.experiments_csv(report, blind=True)
        return
    yield "review.html", trace_review.render(report)
    fit = report["fit"]
    if fit["candidates"]:
        train = (r for r in report["recordings"]["runs"] if r["split"] == "train")
        yield "controllers.rs", state_rust.standalone(fit["candidates"], train)
        if fit["experiments"]["probes"]:
            yield "experiments.csv", _experiments(fit["experiments"])
            yield "record.csv", _experiments(fit["experiments"], blind=True)


def _write(report, dest, graph, mode):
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
        for name, value in _artifacts(report, mode):
            (folder / name).write_bytes(value.encode())
        if graph:
            record = mode.record if mode else trace_graph.record
            index = record(pygrap.IndexedKnowledgeGraph(str(folder / "graph")), report)
            (folder / "graph-index.json").write_bytes(_json(index).encode())
        _publish(folder, dest)


def _check(report, dest, mode):
    """Regenerate from explicit inputs. Never open a path taken from a saved report."""
    expected = set()
    for name, value in _artifacts(report, mode):
        expected.add(name)
        if (dest / name).read_bytes() != value.encode():
            raise ValueError(f"{name} differs from the recomputed result")
    optional_files = {"experiments.csv", "record.csv"}
    optional_files.update(name for spec in _modes().values() for name, _ in spec.extras)
    for optional in sorted(optional_files - expected):
        if (dest / optional).exists():
            raise ValueError(f"unexpected {optional}")
    print("Reproduced the report and its exports from the supplied recordings.")


def _summary(report, dest, mode):
    if mode:
        print(mode.review.summary(report))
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
    parser.add_argument("--context", type=Path, help="discover relevant history and sensors for a target event")
    parser.add_argument("--dbc", type=Path, help="CAN database for asynchronous signal comparisons")
    parser.add_argument("--signals", type=Path, help="predicates and delay_us, memory, clock or chain settings for --dbc")
    parser.add_argument("--what-if", type=Path, help="compare proposed task and link changes on surviving DBC chains")
    parser.add_argument("--resources", type=Path, help="schedule CPU work and bus traffic on DBC chains and proposals")
    parser.add_argument("--synthesize", type=Path, help="search a design grid against every surviving chain and workload")
    parser.add_argument("--limit", type=int, help="maximum shortlisted controllers (1-8, default 8)")
    parser.add_argument("--depth", type=int, help="maximum events in a proposed experiment (1-8, default 5)")
    output = parser.add_mutually_exclusive_group(required=True)
    output.add_argument("--out", type=Path, help="write a fresh report directory")
    output.add_argument("--check", type=Path, help="recompute an existing report and text exports")
    parser.add_argument("--graph", action="store_true", help="also save a native evidence graph with --out")
    args = parser.parse_args(argv)
    if args.check and args.graph:
        parser.error("--graph needs --out")
    if args.context and (args.dbc or args.signals or args.depth is not None or args.limit is not None):
        parser.error("--context uses paired recordings and its own search limits")
    if bool(args.dbc) != bool(args.signals):
        parser.error("use --dbc and --signals together")
    if args.synthesize and not args.resources:
        parser.error("--synthesize needs a workload supplied with --resources")
    chain_option = "--resources" if args.resources else "--what-if" if args.what_if else None
    if chain_option and not args.dbc:
        parser.error(f"{chain_option} needs a DBC chain profile")
    if args.dbc and (args.can_map or args.limit is not None or args.depth is not None):
        parser.error("--can-map, --depth and --limit apply only to paired recordings")
    try:
        mode = None
        if args.dbc:
            from grap_mcp.evidence import signal_capture
            data = signal_capture.read(args.training, args.holdout, args.dbc, args.signals)
            if chain_option and "chain" not in data["config"]:
                parser.error(f"{chain_option} needs a DBC chain profile")
            mode = next(spec for key, spec in _modes().items() if key != "context" and key in data["config"])
            report = mode.analyze(data)
            if args.what_if:
                from grap_mcp.evidence import chain_changes
                report["what_if"] = chain_changes.read(report, args.what_if)
            if args.resources:
                from grap_mcp.evidence import chain_resources
                report["resources"] = chain_resources.read(report, args.resources)
            if args.synthesize:
                from grap_mcp.evidence import chain_synthesis
                report["synthesis"] = chain_synthesis.read(report, args.synthesize)
        elif args.context:
            data = recordings.read(args.training, args.holdout, args.can_map, context=args.context)
            mode = _modes()["context"]
            report = mode.analyze(data)
        else:
            data = recordings.read(args.training, args.holdout, args.can_map)
            report = trace_learning.learn(data, limit=8 if args.limit is None else args.limit,
                                          depth=5 if args.depth is None else args.depth)
        if args.check:
            _check(report, args.check, mode)
        else:
            _write(report, args.out, args.graph, mode)
        _summary(report, args.out or args.check, mode)
    except ImportError as exc:
        parser.error(f"{exc}. DBC decoding needs the project's cantools dependency.")
    except (OSError, ValueError, RecursionError, RuntimeError, ArithmeticError) as exc:
        parser.error(str(exc))
    if args.synthesize:
        return 0 if "choice" in report["synthesis"] else 1
    return 0 if report["state"] in ("learned", "matched", "repeated", "single", "ambiguous") else 1


if __name__ == "__main__":
    raise SystemExit(main())
