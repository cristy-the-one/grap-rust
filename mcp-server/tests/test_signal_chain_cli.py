"""Check the task-chain review, independent evidence links and exact CLI replay."""

import csv
import json
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).parents[2]
CLI = ROOT / "scripts" / "learn_traces.py"
P = ROOT / "examples" / "task-chain"
BASE = [P / "baseline.candump", "--dbc", P / "cluster.dbc", "--signals", P / "chain.json"]
PROBE = ["--holdout", P / "with-relay.candump"]


def _cli(*argv, expected=0):
    proc = subprocess.run([sys.executable, CLI, *argv], cwd=ROOT, timeout=45, capture_output=True,
                          encoding="utf-8", errors="replace")
    assert proc.returncode == expected, proc.stdout + proc.stderr
    return proc.stdout + proc.stderr


def test_replay_preserves_blind_worksheet_predictions_and_trace_links(tmp_path):
    import pygrap
    from grap_mcp.evidence.verification import step

    train, dest = tmp_path / "train", tmp_path / "test"
    assert "Same endpoint for every input  C1, C3" in _cli(*BASE, "--out", train)
    text = _cli(*BASE, *PROBE, "--out", dest, "--graph")
    assert "One task chain remains" in text and "25-124.999 ms" in text
    assert "Reproduced" in _cli(*BASE, *PROBE, "--check", dest)
    for name in ("record.csv", "experiments.csv"):
        assert (dest / name).read_bytes() == (train / name).read_bytes()
    with (train / "record.csv").open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    steps = [r for r in rows if r["reading"] != "control"]
    assert [r["observe"] for r in steps] == ["publish", "response", "response"]
    controls = [r for r in rows if r["reading"] == "control"]
    assert [r["run"] for r in controls] == ["K1", "K2"]
    assert all(r["observe"] == "response" and r["read_from_us"] == "125000" and
               r["before"] == r["after"] and not r["change_from_us"] for r in controls)
    assert rows[0]["read_from_us"] == "55000" and rows[0]["read_through_us"] == "104999"
    assert all(not row["observed"] and not row["source_line"] for row in rows)
    assert not any(k.startswith("predicted") for k in rows[0])
    with (dest / "task-chains.csv").open(newline="") as stream:
        tables = list(csv.DictReader(stream))
    assert len(tables) == 14
    relay, = [r for r in tables if r["holdout"] == "supported" and r["stage"] == "publish"]
    assert relay["transfer_min_us"] == "1000" and relay["transfer_max_us"] == "20000"
    winner = [r for r in tables if r["holdout"] == "supported"]
    assert [int(r["worst_span_us"]) for r in winner] == [9999, 12000, 33000, 70000]
    assert [int(r["best_span_us"]) for r in winner] == [0, 2000, 3000, 20000]
    assert winner[-1]["worst_wait_min_us"] == "50000" and winner[-1]["worst_wait_max_us"] == "69000"
    page = (dest / "review.html").read_text(encoding="utf-8")
    assert "50 ms to react" in page and "27 ms sample age" in page
    assert "Where does the time go?" in page and "Control readings" in page
    assert "Relay.NightRequest" in page and "H1/1 line 6" in page
    assert "<svg" in page and "<script" not in page and 'href="task-chains.csv"' in page
    assert not (dest / "controllers.rs").exists()

    index = json.loads((dest / "graph-index.json").read_bytes())
    graph = pygrap.IndexedKnowledgeGraph(str(dest / "graph"))
    c1, c3 = index["rules"]["C1"], index["rules"]["C3"]

    def paths(node, *steps):
        return graph.trace_paths(node, list(steps))["paths"]

    alias = step("same_endpoint", "EndpointEquivalence")
    assert paths(c1, alias)[0][-1]["to"] == paths(c3, alias)[0][-1]["to"]
    support = step("supported_by", "ChainComparison", split="holdout", source_us="100000")
    reaction = step("step_response", "TaskTiming")
    task = step("executes", "PeriodicTask")
    for route, expected in ((reaction, [80000, 82000, 105000, 125000]),
                            (step("sample_path", "TaskTiming"), [100000, 102000, 105000, 125000])):
        ticks = paths(c3, support, route, task)
        assert sorted(int(row[-1]["properties"]["us"]) for row in ticks) == expected
    assert len(paths(c3, support, reaction, step("step_evidence", "SignalSample"))) == 2
    inputs = paths(c3, support, step("uses_sample", "SignalSample"), step("decoded_as", "DbcSignal"))
    assert [row[-1]["to"] for row in inputs] == [index["signals"]["dark"]] * 2
    read = step("observed_at", "SignalSample")
    conflict, = paths(c1, step("contradicted_by", "ChainComparison", split="holdout"), read)
    observed, = paths(index["experiments"]["P1.1"], read)
    assert observed[-1]["to"] == conflict[-1]["to"]
    assert len(paths(c3, step("includes", "PeriodicTask"),
                     step("delivers_to", "PeriodicTask", low_us="1000", high_us="20000"))) == 1
    (dest / "task-chains.csv").write_text("changed")
    assert "task-chains.csv differs" in _cli(*BASE, *PROBE, "--check", dest, expected=2)


def test_refutation_replays_and_invalid_profiles_leave_no_partial_outputs(tmp_path):
    profile = json.loads(BASE[-1].read_bytes())
    stages = profile["chain"]["stages"]
    del stages[1]
    config, out = tmp_path / "profile.json", tmp_path / "refuted"
    config.write_text(json.dumps(profile))
    args = [*BASE[:-1], config, *PROBE]
    assert "Every proposed chain conflicts" in _cli(*args, "--out", out, expected=1)
    assert "Reproduced" in _cli(*args, "--check", out, expected=1)
    assert "new output directory" in _cli(*args, "--out", out, expected=2)
    invalid = tmp_path / "invalid"
    stages[1]["optional"] = True
    config.write_text(json.dumps(profile))
    assert "untapped interior" in _cli(*args, "--out", invalid, expected=2)
    del stages[1]["optional"]
    stages[1]["tap"] = profile["output"]
    config.write_text(json.dumps(profile))
    assert "distinct signals" in _cli(*args, "--out", invalid, expected=2)
    profile["delay_us"] = [0, 100]
    config.write_text(json.dumps(profile))
    assert "either delay_us" in _cli(*args, "--out", invalid, expected=2)
    assert not invalid.exists()
