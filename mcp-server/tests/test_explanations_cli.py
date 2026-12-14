"""Exercise change diagnosis through the same investigation snapshots as identification."""

import csv
import json

import pytest

from grap_mcp.evidence.verification import step
from tests.test_changes_cli import P as MONITORING, track
from tests.test_decisions_cli import ROOT
from tests.test_identification_cli import P as TRAINING, _start
from tests.test_investigation_cli import _cli


P = ROOT / "examples/explaining-change"


@pytest.fixture
def timeline(tmp_path):
    base, history = tmp_path / "base", tmp_path / "history"
    _cli(*_start(), "--supply", TRAINING / "queue.csv", "--out", base)
    track("--baseline", base / "certificate.json", MONITORING / "early.csv", MONITORING / "later.csv",
          "--max-faults", "1", "--out", history)
    return history


def test_freeze_predictions_then_separate_equivalent_rules_with_independent_setup(tmp_path, timeline):
    import pygrap

    pending, tied, prepared, isolated = [tmp_path / d for d in ("first", "tie", "prepared", "isolated")]
    _cli("--explain", timeline, "--budget", "7", "--out", pending, expected=1)
    assert "Reproduced" in _cli("--check", pending, expected=1)
    assert "equivalent" in _cli("--resume", pending, "--supply", P / "probe.csv", "--out", tied, expected=1)
    assert not (tied / "record.csv").exists()
    _cli("--resume", tied, "--fixtures", P / "fixtures.json", "--add-budget", "8", "--out", prepared, expected=1)
    assert "load_one" in (prepared / "instructions.txt").read_text("utf-8")
    assert "H3" not in (prepared / "instructions.txt").read_text("utf-8")
    with (prepared / "record.csv").open(newline="", encoding="utf-8") as file:
        trial, = csv.DictReader(file)
    assert trial["output"] == "" and trial["us"] == "10" and trial["event"] == "submit"
    reply = tmp_path / "reply.csv"
    with reply.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=trial)
        writer.writeheader()
        writer.writerow(dict(trial, output=1))
    args = ["--resume", prepared, "--out", isolated]
    assert "preparation" in _cli(*args, "--supply", P / "submit.csv", expected=2)
    assert "outstanding" in _cli(*args, "--reply", P / "submit.csv", expected=2)
    assert not isolated.exists()
    assert "isolated" in _cli(*args, "--reply", reply, "--graph")
    assert "Reproduced" in _cli("--check", isolated)
    report = json.loads((isolated / "report.json").read_bytes())
    assert report["state"] == "isolated" and report["survivors"] == ["H3"]
    assert report["history"][1]["preparation"] == "load_one"
    assert not (isolated / "certificate.json").exists()
    index = json.loads((isolated / "graph-index.json").read_bytes())
    graph = pygrap.IndexedKnowledgeGraph(str(isolated / "graph"))
    evidence = graph.trace_paths(index["study"], [step("survives", "Mechanism"), step("predicts", "ResetRun")])
    assert len(evidence["paths"]) == 2

    (prepared / "instructions.txt").write_text("different", encoding="utf-8")
    assert "instructions.txt" in _cli("--check", prepared, expected=2)
    (isolated / "report.json").write_bytes(b"{}")
    assert "report.json" in _cli("--check", isolated, expected=2)


def test_same_history_other_prepared_reading_changes_the_conclusion(tmp_path, timeline):
    tied = tmp_path / "tie"
    _cli("--explain", timeline, "--budget", "15", "--supply", P / "probe.csv", "--out", tied, expected=1)
    for name, winner in (("submit", "H3"), ("redirect", "H4")):
        dest = tmp_path / name
        _cli("--resume", tied, "--fixtures", P / "fixtures.json", "--supply-as", "load_one",
             "--supply", P / f"{name}.csv", "--out", dest)
        assert "Reproduced" in _cli("--check", dest)
        assert json.loads((dest / "report.json").read_bytes())["survivors"] == [winner]


def test_never_skip_verifying_the_change_timeline_or_accept_a_mixed_mode(timeline, tmp_path):
    args = ["--explain", timeline, "--budget", "40", "--out", tmp_path / "bad"]
    for extra in (["--observations", P / "probe.csv"], ["--identify", TRAINING / "queue.json"],
                  ["--supply-as", "load_one"]):
        _cli(*args, *extra, expected=2)
    (timeline / "review.html").write_bytes(b"edited")
    assert "review.html" in _cli(*args, expected=2)
    assert not (tmp_path / "bad").exists()
