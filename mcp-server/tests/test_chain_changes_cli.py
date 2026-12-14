"""What-if proposals and their evidence must remain reproducible and distinct from the fit."""

import csv
import json
from pathlib import Path
import subprocess
import sys

from grap_mcp.evidence.verification import step


ROOT = Path(__file__).parents[2]
P = ROOT / "examples/task-chain"
BASE = [P / "baseline.candump", "--dbc", P / "cluster.dbc", "--signals", P / "inbox-chain.json",
        "--holdout", P / "with-relay.candump", "--holdout", P / "inbox-chain-loss.candump"]
CHANGES = ["--what-if", P / "what-if.json"]


def _cli(*args, expected=0):
    result = subprocess.run([sys.executable, ROOT / "scripts/learn_traces.py", *args], cwd=ROOT, timeout=40,
                            capture_output=True, text=True)
    assert result.returncode == expected, result.stderr
    return result.stdout + result.stderr


def test_reports_graph_and_replays_preserve_evidence_and_detect_stale_exports(tmp_path):
    import pygrap

    original, proposed = tmp_path / "original", tmp_path / "proposed"
    _cli(*BASE, "--out", original)
    assert not (original / "what-if.csv").exists()
    output = _cli(*BASE, *CHANGES, "--out", proposed, "--graph")
    assert "Baseline worst case  184.999 ms" in output and "paired change -100 to +100 ms" in output
    assert "Reproduced" in _cli(*BASE, *CHANGES, "--check", proposed)
    report = json.loads((proposed / "report.json").read_bytes())
    study = report.pop("what_if")
    assert study["source"]["name"] == "what-if.json" and study["state"] == "exact"
    assert report == json.loads((original / "report.json").read_bytes())
    for name in ("record.csv", "experiments.csv", "task-chains.csv"):
        assert (proposed / name).read_bytes() == (original / name).read_bytes()
    with (proposed / "what-if.csv").open(newline="", encoding="utf-8") as data:
        rows = list(csv.DictReader(data))
    assert len(rows) == 10 and all(None not in row and None not in row.values() for row in rows)
    first = rows[0]
    assert first["scenario"] == "process_10ms" and first["replay_after_us"] == "80000"
    assert rows[1]["later_edge_from_us"] == "60001" and rows[1]["later_read_through_us"] == "224999"
    page = (proposed / "review.html").read_text(encoding="utf-8")
    assert "Replay (ms)" in page and "write 4 at 105 ms is lost" in page and 'href="what-if.csv"' in page
    assert "<script" not in page
    index = json.loads((proposed / "graph-index.json").read_bytes())
    graph = pygrap.IndexedKnowledgeGraph(str(proposed / "graph"))
    design = index["scenarios"]["process_10ms"]
    project = step("projects", "ProjectedTiming", delta_min_us="-100000", after_max_us="174999")
    chain = step("uses_baseline", "TaskChain", evidence="supported")
    paths = graph.trace_paths(design, [project, chain])["paths"]
    assert paths[0][-1]["to"] == index["rules"]["C19"]
    replay = step("replays_input", "SignalSample", onset_us="145000", before_us="180000", after_us="80000")
    assert len(graph.trace_paths(design, [project, replay])["paths"]) == 2
    assert not graph.trace_paths(design, [project, step("observed_at", "SignalSample")])["paths"]
    (proposed / "what-if.csv").write_text("stale")
    assert "what-if.csv differs" in _cli(*BASE, *CHANGES, "--check", proposed, expected=2)
    (original / "what-if.csv").write_text("stale")
    assert "unexpected what-if.csv" in _cli(*BASE, "--check", original, expected=2)


def test_invalid_or_incompatible_proposal_leaves_no_output(tmp_path):
    path, out = tmp_path / "change.json", tmp_path / "out"
    path.write_text('{"scenarios":{"x":{}, "x":{}}}')
    args = [*BASE, "--what-if", path, "--out", out]
    assert "duplicate key" in _cli(*args, expected=2)
    path.write_text('{"scenarios":{"x":{"render":{"period_us":10000}}}}')
    assert "phase_us" in _cli(*args, expected=2)
    path.write_text('{"scenarios":{"x":{"publish":{"transfer_us":[0,99999999999]}}}}')
    assert "narrow the transfer ranges" in _cli(*args, expected=2)
    assert "DBC chain profile" in _cli(BASE[0], *CHANGES, "--out", out, expected=2)
    assert not out.exists()
