"""From a frozen model through monitoring and an independent replacement study."""

import json
import subprocess
import sys

import pytest

from grap_mcp.evidence.verification import step
from tests.test_decisions_cli import ROOT
from tests.test_identification_cli import P as TRAINING, _start
from tests.test_investigation_cli import _cli


P = ROOT / "examples/learning-under-change"


def track(*args, expected=0):
    proc = subprocess.run([sys.executable, ROOT / "scripts/track_changes.py", *args],
                          cwd=ROOT, timeout=30, text=True, capture_output=True)
    assert proc.returncode == expected, proc.stderr
    return proc.stdout + proc.stderr


@pytest.fixture
def baseline(tmp_path):
    folder = tmp_path / "training"
    _cli(*_start(), "--supply", TRAINING / "queue.csv", "--out", folder)
    return folder / "certificate.json"


def test_append_new_runs_check_both_journals_and_relearn(tmp_path, baseline):
    import pygrap

    early, later, learned = [tmp_path / name for name in ("early", "later", "learned")]
    original = baseline.read_bytes()
    text = track("--baseline", baseline, P / "early.csv", "--max-faults", "1", "--out", early)
    assert "noise_possible" in text
    baseline.unlink()
    assert "Reproduced" in track("--check", early)
    text = track("--append", early, P / "later.csv", "--learn-budget", "148", "--out", later, "--graph")
    assert "change_required" in text
    assert "Reproduced" in track("--check", later)
    report = json.loads((later / "report.json").read_bytes())
    assert report["boundaries"] == [[2, 4]] and report["current_from"] == 5
    log = json.loads((later / "journal.json").read_bytes())
    assert log["baseline"] == json.loads(original)
    assert "field-04" in (later / "review.html").read_text("utf-8")
    index = json.loads((later / "graph-index.json").read_bytes())
    graph = pygrap.IndexedKnowledgeGraph(str(later / "graph"))
    evidence = graph.trace_paths(index["study"], [step("example_change", "ChangePoint"),
                                                  step("contrasts", "ResetRun")])
    assert len(evidence["paths"]) == 2

    current = later / "current"
    _cli("--check", current, expected=1)
    assert (current / "record.csv").is_file()
    assert "fresh source" in _cli("--resume", current, "--supply", TRAINING / "queue.csv",
                                  "--out", tmp_path / "reused", expected=2)
    assert not (tmp_path / "reused").exists()
    _cli("--resume", current, "--supply", P / "confirm.csv", "--out", learned)
    _cli("--check", learned)
    assert "2 states" in _cli("--verify-model", learned / "certificate.json")
    proof = json.loads((learned / "certificate.json").read_bytes())
    assert proof["model"][1]["submit"]["output"] == 1
    assert [r["source"] for r in proof["runs"][:2]] == ["field-05", "field-06"]
    assert len(proof["runs"]) == 24 and proof["profile"]["max_faults"] == 1
    (current / "record.csv").write_bytes(b"edited")
    assert "record.csv" in track("--check", later, expected=2)


def test_an_unseen_history_does_not_establish_a_change(tmp_path):
    small, snapshot = tmp_path / "small", tmp_path / "gap"
    profile = json.loads((TRAINING / "queue.json").read_bytes())
    path = tmp_path / "two.json"
    path.write_text(json.dumps(dict(profile, max_states=2)), encoding="utf-8")
    _cli("--identify", path, "--budget", "27", "--supply", TRAINING / "queue.csv", "--out", small)
    text = track("--baseline", small / "certificate.json", P / "unseen.csv", "--max-faults", "1",
                 "--learn-budget", "0", "--max-states", "3", "--out", snapshot)
    assert "model_gap_possible" in text
    assert json.loads((snapshot / "current/journal.json").read_bytes())["profile"]["max_states"] == 3
    assert "Reproduced" in track("--check", snapshot)
    (snapshot / "report.json").write_bytes(b"{}")
    assert "report.json" in track("--append", snapshot, P / "early.csv", "--out", tmp_path / "bad", expected=2)
    assert not (tmp_path / "bad").exists()


def test_preserve_file_order_and_reject_ambiguous_chronology(tmp_path, baseline):
    source, dest = tmp_path / "fresh.csv", tmp_path / "timeline"
    source.write_text("run,us,event,output\na,5,retry,0\nb,5,retry,0\na,15,submit,0\n", encoding="utf-8")
    args = ["--baseline", baseline, "--out", dest]
    assert "contiguous" in track(*args, source, expected=2)
    source.write_text("run,us,event,output\nfield-01,5,retry,0\n", encoding="utf-8")
    assert "fresh source" in track(*args, P / "early.csv", source, expected=2)
    source.write_text("run,us,event,output\na,6,retry,0\n", encoding="utf-8")
    assert "undeclared" in track(*args, source, expected=2)
    assert not dest.exists()
    last = tmp_path / "z.jsonl"
    last.write_text(json.dumps(dict(run="a", us=5, event="retry", output=0)), encoding="utf-8")
    track(*args, P / "later.csv", last)
    log = json.loads((dest / "journal.json").read_bytes())
    assert [r["source"] for r in log["runs"]] == ["field-05", "field-06", "a"]
    assert "fresh output" in track(*args, last, expected=2)
    assert "Reproduced" in track("--check", dest)
