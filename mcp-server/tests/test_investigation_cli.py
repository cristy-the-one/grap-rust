"""Exercise sealed decisions through the offline CLI, replay and optional graph."""

import csv
import json
import subprocess
import sys

from grap_mcp.evidence.verification import step
from tests.test_decisions_cli import ROOT


P = ROOT / "examples/decision-checks"
START = [P / "diversion.json", "--observations", P / "diversion-fit.csv", "--budget", "18"]
POOL = [arg for key in ("challenge", "check", "west", "cold") for arg in ("--supply", P / f"diversion-{key}.csv")]


def _cli(*args, expected=0):
    run = subprocess.run([sys.executable, ROOT / "scripts/investigate.py", *args], cwd=ROOT, timeout=30,
                         capture_output=True, text=True)
    assert run.returncode == expected, run.stderr
    return run.stdout + run.stderr


def test_checkpoint_pause_blind_reply_replay_and_refutation_in_graph(tmp_path):
    import pygrap

    start, reply, after, end = [tmp_path / name for name in ("open", "response.csv", "after", "final")]
    text = _cli(*START, "--out", start, expected=1)
    assert "cold" in text
    assert "Reproduced" in _cli("--check", start, expected=1)
    with (start / "record.csv").open(newline="", encoding="utf-8") as file:
        trial, = csv.DictReader(file)
    assert trial["case"] == "cold" and len(trial["request_id"]) == 64
    assert not trial["answer"] and not trial["source"]
    with reply.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=trial)
        writer.writeheader()
        writer.writerow(dict(trial, answer="auto", source="Trial C"))
    assert "west" in _cli("--resume", start, "--reply", reply, "--out", after, expected=1)
    assert "request" in _cli("--resume", after, "--reply", reply, "--out", end, expected=2)
    assert not end.exists()
    _cli("--resume", after, *POOL, "--graph", "--out", end)
    assert "Reproduced" in _cli("--check", end)
    assert not (end / "record.csv").exists()
    graph = pygrap.IndexedKnowledgeGraph(str(end / "graph"))
    index = json.loads((end / "graph-index.json").read_bytes())
    proof = graph.trace_paths(index["generations"]["1"], [step("refuted_at", "DecisionObservation"),
                                                          step("motivated", "InvestigationGeneration")])
    assert len(proof["paths"]) == 1
    for number, count in (("1", 2), ("2", 3)):
        evidence = graph.trace_paths(index["generations"][number], [step("learned_from", "DecisionObservation")])
        assert len(evidence["paths"]) == count
    assert "oversize" in (end / "review.html").read_text("utf8")
    direct = tmp_path / "direct"
    _cli(*START, *POOL, "--out", direct)
    for name in ("report.json", "journal.json", "review.html"):
        assert (end / name).read_bytes() == (direct / name).read_bytes()
    (end / "record.csv").write_text("stale")
    assert "unexpected" in _cli("--check", end, expected=2)


def test_budget_stop_extend_and_reject_modified_journal(tmp_path):
    start, end = tmp_path / "stop", tmp_path / "finished"
    _cli(*START[:-1], "3", *POOL, "--out", start, expected=1)
    report = json.loads((start / "report.json").read_bytes())
    assert report["state"] == "budget" and report["spent"] == 3
    journal = json.loads((start / "journal.json").read_bytes())
    assert len(journal["events"]) == 2 and "Trial E" not in str(journal)
    _cli("--resume", start, "--add-budget", "15", *POOL, "--out", end)
    assert "Reproduced" in _cli("--check", end)
    journal["events"][0]["reading"]["answer"] = "manual"
    (start / "journal.json").write_text(json.dumps(journal), encoding="utf-8")
    assert "request" in _cli("--check", start, expected=2)


def test_unknown_future_readings_stay_out_of_a_paused_session(tmp_path):
    a, b = tmp_path / "before", tmp_path / "paused"
    _cli(*START, "--out", a, expected=1)
    _cli(*START, "--supply", P / "diversion-west.csv", "--out", b, expected=1)
    for name in ("journal.json", "report.json", "record.csv", "review.html"):
        assert (a / name).read_bytes() == (b / name).read_bytes()


def test_redirected_single_byte_console_cannot_break_an_offline_report(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTHONIOENCODING", "ascii:strict")
    spec = json.loads((P / "sorter.json").read_bytes())
    spec["question"] = "Lățime → bandă?"
    path = tmp_path / "sorter.json"
    path.write_text(json.dumps(spec), encoding="utf-8")
    out = tmp_path / "report"
    _cli(path, "--budget", "3", "--out", out, expected=1)
    assert spec["question"] in (out / "review.html").read_text("utf-8")
    result = subprocess.run([sys.executable, ROOT / "scripts/check_decisions.py", *START[:-2], "--explain",
                             "--out", tmp_path / "decision"], cwd=ROOT, timeout=30, capture_output=True)
    assert result.returncode == 1 and b"3 distinct" in result.stdout
