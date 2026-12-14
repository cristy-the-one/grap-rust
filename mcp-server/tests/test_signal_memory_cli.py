"""End-to-end checks for the DBC controller learner and portable reports."""

import csv
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from grap_mcp.evidence import signal_capture, signal_memory


ROOT = Path(__file__).parents[2]
CLI = ROOT / "scripts" / "learn_traces.py"
P = ROOT / "examples" / "display-signals"
ARGS = [P / "qualify.candump", "--dbc", P / "display.dbc", "--signals", P / "memory.json"]
TEST = P / "interrupted.candump"


def _cli(*argv, expected=0):
    proc = subprocess.run([sys.executable, CLI, *argv], cwd=ROOT, timeout=30, capture_output=True,
                          encoding="utf-8", errors="replace")
    assert proc.returncode == expected, proc.stdout + proc.stderr
    return proc.stdout + proc.stderr


def test_holdout_replays_predictions_and_witness_paths(tmp_path):
    import pygrap
    from grap_mcp.evidence.verification import step

    train, dest = tmp_path / "train", tmp_path / "test"
    assert "8 controllers" in _cli(*ARGS, "--out", train)
    held = [*ARGS, "--holdout", TEST]
    text = _cli(*held, "--out", dest, "--graph")
    assert "M64" in text and "65.0 < release <= 100.0" in text
    assert "Reproduced" in _cli(*held, "--check", dest)
    assert "new output directory" in _cli(*held, "--out", dest, expected=2)
    for name in ("controllers.rs", "experiments.csv", "record.csv"):
        assert (dest / name).read_bytes() == (train / name).read_bytes()
    with (train / "record.csv").open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 15 and not any(k.startswith("predicted") for k in rows[0])
    assert all(not row["observed"] and not row["source_line"] for row in rows)
    assert [int(r["tick"]) for r in rows if r["read"] == "distinguish"] == [7, 12, 15]
    assert [int(r["tick"]) for r in rows if r["read"] == "control"] == [1, 14]
    page = (dest / "review.html").read_text(encoding="utf-8")
    assert "65.0 &lt; release &lt;= 100.0" in page and "line 59" in page
    assert "<svg" in page and "<script" not in page and 'href="controllers.rs"' in page

    index = json.loads((dest / "graph-index.json").read_bytes())
    graph = pygrap.IndexedKnowledgeGraph(str(dest / "graph"))
    survivor = index["rules"]["M64"]
    paths = graph.trace_paths(survivor, [step("constrained_by", "ReleaseBound", split="holdout"),
                                         step("uses_sample", "SignalSample"),
                                         step("decoded_as", "DbcSignal")])["paths"]
    assert len(paths) == 2 and {p[-1]["to"] for p in paths} == {index["signals"]["dark"]}
    paths = graph.trace_paths(index["rules"]["M58"], [step("contradicted_by", "MemoryComparison", split="holdout"),
                                                      step("at_tick", "ControllerTick"),
                                                      step("previous_tick", "ControllerTick"),
                                                      step("uses_sample", "SignalSample")])["paths"]
    assert len(paths) == 3  # exact trigger and both bracketing override rows
    paths = graph.trace_paths(survivor, [step("predicts", "SignalExperiment"),
                                         step("observed_at", "SignalSample")])["paths"]
    assert len(paths) == 15
    assert len(graph.trace_paths(survivor, [step("has_state", "ControllerState")])["paths"]) == 7
    (dest / "controllers.rs").write_text("changed")
    assert "controllers.rs differs" in _cli(*held, "--check", dest, expected=2)


def test_refuted_report_and_unmeasured_holdout_exit_one(tmp_path):
    conflict = tmp_path / "conflict.candump"
    conflict.write_text("(1.0) can0 700#\n(1.010) can0 320#04\n")
    dest = tmp_path / "conflict"
    held = [*ARGS, "--holdout", conflict]
    assert "Every candidate conflicts" in _cli(*held, "--out", dest, expected=1)
    assert "Reproduced" in _cli(*held, "--check", dest, expected=1)
    conflict.write_text("(1.0) can0 700#\n(1.010) can0 201#0005\n")
    assert "Insufficient" in _cli(*held, "--out", tmp_path / "empty", expected=1)
    ambiguous = tmp_path / "unknown"
    assert "Insufficient" in _cli(conflict, *ARGS[1:], "--out", ambiguous, expected=1)
    assert {p.name for p in ambiguous.iterdir()} == {"report.json", "review.html"}


@pytest.mark.skipif(not shutil.which("rustc"), reason="requires rustc")
def test_compiled_rust_replays_sparse_training_and_every_experiment_prediction(tmp_path):
    sparse = tmp_path / "sparse.candump"
    sparse.write_text("\n".join(l for l in ARGS[0].read_text().splitlines() if not l.startswith("(400.127")))
    data = signal_capture.read([sparse], [], ARGS[2], ARGS[4])
    report = signal_memory.analyze(data)
    checks = ["#[test] fn predictions() {"]
    for key in report["fit"]["possible"]:
        checks.append(f"let mut device = candidate_{key[1:]}::Controller::default();")
        for step in report["search"]["steps"]:
            checks.append(f'assert_eq!(device.step("{step["event"]}", {step["us"]}), Some({step["predicted"][key]}));')
    checks.append("}")
    source = signal_memory.rust(report) + "\n".join(checks)
    (tmp_path / "test.rs").write_text(source, encoding="utf-8")
    subprocess.run(["rustc", "--edition=2021", "-Dwarnings", "--test", "test.rs", "-o", "check.exe"],
                   cwd=tmp_path, check=True, timeout=60)
    result = subprocess.run([tmp_path / "check.exe"], capture_output=True, check=True, timeout=20)
    assert b"9 passed" in result.stdout
