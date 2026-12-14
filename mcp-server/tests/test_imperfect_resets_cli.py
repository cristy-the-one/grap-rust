"""Replay both restart modes through the blind collection and certification interface."""

import json
import shutil
import subprocess

import pytest

from grap_mcp.evidence.verification import step
from tests.test_decisions_cli import ROOT
from tests.test_investigation_cli import _cli


P = ROOT / "examples/imperfect-resets"


@pytest.mark.parametrize("name,effect", [("retained", "retains"), ("cleared", "restores"), ("unknown", "retains")])
def test_review_and_trace_reset_measurements_and_replay_usable_runs(tmp_path, name, effect):
    import pygrap

    free = name == "unknown"
    path = P / ("unknown.json" if free else "flag.json")
    out = tmp_path / name
    console = _cli("--identify", path, "--budget", "117", "--supply", P / f"{name}.csv", "--graph", "--out", out)
    assert effect in console and "Reproduced" in _cli("--check", out)
    result = json.loads((out / "report.json").read_bytes())
    assert result["resets"]["restart"]["effect"] == effect
    html = (out / "review.html").read_text("utf-8")
    index = json.loads((out / "graph-index.json").read_bytes())
    graph = pygrap.IndexedKnowledgeGraph(str(out / "graph"))
    evidence = graph.trace_paths(index["study"], [step("tests_restart", "ResetFinding"),
                                                  step("supported_by", "ResetRun")])
    if effect == "retains":
        assert len(evidence["paths"]) == 4 and "Different responses" in html
    if free:
        assert result["state"] == "retention_detected" and "uncontrolled" in html
        assert not (out / "certificate.json").exists() and not (out / "controller.rs").exists()
        return
    assert result["spent"] == 117 and len(result["history"]) == 29
    assert result["verification"]["excluded_sources"] == ["trial-21"]
    assert effect in _cli("--verify-model", out / "certificate.json")
    assert "trial-21" in html and "Excluded" in html
    assert len(graph.trace_paths(index["study"], [step("excluded", "ResetRun")])["paths"]) == 1
    if shutil.which("rustc"):
        binary = tmp_path / "replay.exe"
        subprocess.run(["rustc", "--edition", "2021", "--test", str(out / "controller.rs"),
                        "-o", str(binary)], check=True)
        subprocess.run([str(binary)], check=True)


def test_same_pool_on_resume_cannot_create_new_independent_votes(tmp_path):
    start, end = tmp_path / "start", tmp_path / "end"
    pool = ["--supply", P / "retained.csv"]
    _cli("--identify", P / "flag.json", "--budget", "3", *pool, "--out", start, expected=1)
    first = json.loads((start / "report.json").read_bytes())
    assert first["next"]["inputs"] == first["history"][0]["inputs"]
    _cli("--resume", start, "--add-budget", "114", *pool, "--out", end)
    history = json.loads((end / "report.json").read_bytes())["history"]
    assert len(history) == len({row["source"] for row in history}) == 29
    assert "Reproduced" in _cli("--check", end)
