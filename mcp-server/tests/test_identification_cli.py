"""Exercise sequence identification and independent verification from the CLI."""

import csv
import json
import shutil
import subprocess

import pytest

from grap_mcp.evidence.verification import step
from tests.test_decisions_cli import ROOT
from tests.test_investigation_cli import _cli


P = ROOT / "examples/identification"


def _start(name="queue", budget=84):
    return ["--identify", P / f"{name}.json", "--budget", str(budget)]


def test_pending_sequence_is_blind_bound_to_its_clock_and_replayable(tmp_path):
    start, reply, after = [tmp_path / name for name in ("open", "trial.csv", "next")]
    _cli(*_start(), "--out", start, expected=1)
    report = json.loads((start / "report.json").read_bytes())
    with (start / "record.csv").open(newline="", encoding="utf-8") as file:
        row, = csv.DictReader(file)
    assert row == dict(run=report["next"]["id"], us="5", event="retry", output="")
    for field, value in [("run", "wrong"), ("us", "10"), ("event", "submit"), ("output", "0")]:
        with reply.open("w", newline="", encoding="utf-8") as file:
            csvfile = csv.DictWriter(file, fieldnames=row)
            csvfile.writeheader()
            answer = dict(row, output="0")
            answer[field] = value
            csvfile.writerow(answer)
        args = ["--resume", start, "--reply", reply, "--supply", P / "queue.csv", "--out", after]
        if field != "output":
            _cli(*args, expected=2)
            assert not after.exists()
        else:
            _cli(*args)
    assert "Reproduced" in _cli("--check", after)
    assert not (after / "record.csv").exists()
    assert "identified" in (after / "review.html").read_text("utf-8").lower()
    cert = after / "certificate.json"
    assert "3 states" in _cli("--verify-model", cert)
    bad = json.loads(cert.read_bytes())
    bad["profile"]["max_states"] += 1
    cert.write_text(json.dumps(bad), encoding="utf-8")
    _cli("--verify-model", cert, expected=2)
    assert "certificate.json" in _cli("--check", after, expected=2)


@pytest.mark.parametrize("name,budget,count", [("queue", 84, 3), ("button", 60, 2)])
def test_run_both_examples_and_follow_state_distinctions_to_measurements(tmp_path, name, budget, count):
    import pygrap

    dest, warm = tmp_path / "complete", tmp_path / "from-log"
    _cli(*_start(name, budget), "--supply", P / f"{name}.csv", "--graph", "--out", dest)
    _cli("--check", dest)
    report = json.loads((dest / "report.json").read_bytes())
    assert report["spent"] == budget and report["lower_bound"] == count
    assert report["state"] == "identified" and report["verified_through"] == 3
    _cli(*_start(name, 0), "--observations", P / f"{name}.csv", "--out", warm)
    preloaded = json.loads((warm / "report.json").read_bytes())
    assert preloaded["spent"] == 0 and not preloaded["history"]
    assert preloaded["model"] == report["model"]
    index = json.loads((dest / "graph-index.json").read_bytes())
    graph = pygrap.IndexedKnowledgeGraph(str(dest / "graph"))
    evidence = graph.trace_paths(index["study"], [step("distinguishes", "StateDistinction"),
                                                  step("witnessed_at", "ResetRun")])
    assert len(evidence["paths"]) == count * (count - 1)
    assert len(index["states"]) == count
    if shutil.which("rustc"):
        binary = tmp_path / "replay.exe"
        subprocess.run(["rustc", "--edition", "2021", "--test", str(dest / "controller.rs"),
                        "-o", str(binary)], check=True)
        subprocess.run([str(binary)], check=True)


def test_resume_at_budget_and_challenge_a_weaker_bound(tmp_path):
    first, next_run, done = [tmp_path / name for name in ("first", "next", "done")]
    path = tmp_path / "smaller.json"
    data = json.loads((P / "queue.json").read_bytes())
    path.write_text(json.dumps(dict(data, max_states=2)), encoding="utf-8")
    supply = ["--supply", P / "queue.csv"]
    _cli("--identify", path, "--budget", "27", *supply, "--out", first)
    _cli("--resume", first, "--raise-bound", "3", *supply, "--out", next_run, expected=1)
    _cli("--resume", next_run, "--add-budget", "57", *supply, "--out", done)
    assert len(json.loads((first / "certificate.json").read_bytes())["model"]) == 1
    assert len(json.loads((done / "certificate.json").read_bytes())["model"]) == 3
    assert "Reproduced" in _cli("--check", done)
    _cli("--resume", first, "--identify", P / "button.json", "--out", tmp_path / "bad", expected=2)
