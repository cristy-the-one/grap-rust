"""Audit the clock report's reproducibility, independent predictions and graph links."""

import csv
import json
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).parents[2]
CLI = ROOT / "scripts" / "learn_traces.py"
P = ROOT / "examples" / "display-signals"
BASE = [P / "clock-baseline.candump", "--dbc", P / "display.dbc", "--signals", P / "clock.json"]
PROBE = ["--holdout", P / "clock-probe.candump"]


def _cli(*argv, expected=0):
    proc = subprocess.run([sys.executable, CLI, *argv], cwd=ROOT, timeout=45, capture_output=True,
                          encoding="utf-8", errors="replace")
    assert proc.returncode == expected, proc.stdout + proc.stderr
    return proc.stdout + proc.stderr


def test_clock_replay_and_cross_references(tmp_path):
    import pygrap
    from grap_mcp.evidence.verification import step

    train, dest = tmp_path / "train", tmp_path / "test"
    assert "30,604" in _cli(*BASE, "--out", train)
    text = _cli(*BASE, *PROBE, "--out", dest, "--graph")
    assert "minimum +/-37 us" in text and "729 combinations" in text
    assert "Reproduced" in _cli(*BASE, *PROBE, "--check", dest)
    for name in ("record.csv", "experiments.csv"):
        assert (dest / name).read_bytes() == (train / name).read_bytes()
    with (train / "record.csv").open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 4 and [r["action"] for r in rows] == ["hold", "hold", "hold", "read"]
    assert rows[-1]["from_us"] == "110100" and rows[-1]["through_us"] == "159899"
    assert all(not row["observed"] and not row["source_line"] for row in rows)
    assert not any(k.startswith("prediction") for k in rows[0])
    with (dest / "clock-bands.csv").open(newline="") as stream:
        bands = list(csv.DictReader(stream))
    final = [r for r in bands if r["recordings"] == "combined"]
    assert sum(int(r["last_phase_us"]) - int(r["first_phase_us"]) + 1
               for r in final if r["jitter_us"] == "50") == 729
    best, = [r for r in final if r["jitter_us"] == "37"]
    assert best["period_us"] == "100000" and best["first_phase_us"] == best["last_phase_us"] == "10000"
    page = (dest / "review.html").read_text(encoding="utf-8")
    assert "74 µs gap" in page and "109,963" in page and "110,037" in page
    assert "<svg" in page and "<script" not in page and 'href="clock-bands.csv"' in page
    assert not (dest / "controllers.rs").exists()

    index = json.loads((dest / "graph-index.json").read_bytes())
    graph = pygrap.IndexedKnowledgeGraph(str(dest / "graph"))
    search = index["searches"]["holdout"]
    paths = graph.trace_paths(search, [step("bounded_by", "JitterBound"), step("requires_update", "ResponseChange"),
                                       step("observed_at", "SignalSample"), step("decoded_as", "DbcSignal")])["paths"]
    assert len(paths) == 4 and {p[-1]["to"] for p in paths} == {index["signals"]["response"]}
    paths = graph.trace_paths(search, [step("admits", "ClockBand", scope="tight"),
                                       step("uses_controller", "ControllerHypothesis")])["paths"]
    assert len(paths) == 1 and paths[0][-1]["to"] == index["rules"]["M5"]
    paths = graph.trace_paths(search, [step("illustrated_by", "ClockReplay"), step("illustrates", "PossibleTick"),
                                       step("checked_against", "SignalSample")])["paths"]
    assert len(paths) == 28
    paths = graph.trace_paths(index["searches"]["fit"], [step("proposes", "SignalExperiment"),
                                                         step("observed_at", "SignalSample")])["paths"]
    assert len(paths) == 2
    (dest / "clock-bands.csv").write_text("changed")
    assert "clock-bands.csv differs" in _cli(*BASE, *PROBE, "--check", dest, expected=2)


def test_tighter_jitter_refutation_reproduces_without_overwriting(tmp_path):
    profile = json.loads(BASE[-1].read_bytes())
    profile["clock"]["max_jitter_us"] = 36
    config = tmp_path / "strict.json"
    config.write_text(json.dumps(profile))
    args = [*BASE[:-1], config, *PROBE]
    dest = tmp_path / "strict"
    assert "No common clock" in _cli(*args, "--out", dest, expected=1)
    assert "Reproduced" in _cli(*args, "--check", dest, expected=1)
    assert "74 µs gap" in (dest / "review.html").read_text(encoding="utf-8")
    assert "new output directory" in _cli(*args, "--out", dest, expected=2)
    profile["clock"]["period_us"] = [20, 200]
    config.write_text(json.dumps(profile))
    invalid = tmp_path / "invalid"
    assert "max_jitter_us" in _cli(*args, "--out", invalid, expected=2)
    assert not invalid.exists()
