"""Exercise invented inputs through the same blind, resumable trial interface."""

import csv
import json

import pytest

from grap_mcp.evidence.verification import step
from tests.test_decisions_cli import ROOT
from tests.test_investigation_cli import _cli


P = ROOT / "examples/invention"


def _start(name, budget):
    return [P / f"{name}.json", "--observations", P / f"{name}.csv",
            "--invent", P / f"{name}-domain.json", "--budget", str(budget)]


@pytest.mark.parametrize("name,budget", [("parcels", 4), ("cache", 6)])
def test_run_and_replay_invented_experiments_without_the_answer_file(tmp_path, name, budget):
    import pygrap

    start, reply, after, end = [tmp_path / filename for filename in ("open", "reply.csv", "after", "completed")]
    args = _start(name, budget)
    supply = ["--supply", P / f"{name}-trials.jsonl"]
    _cli(*args, "--out", start, expected=1)
    first = json.loads((start / "report.json").read_bytes())["next"]
    with (start / "record.csv").open(newline="", encoding="utf-8") as file:
        trial, = csv.DictReader(file)
    assert trial["case"].startswith("probe_") and first["request"]["id"] == trial["request_id"]
    assert not trial["answer"] and not trial["source"]
    rows = [json.loads(line) for line in supply[1].read_text("utf8").splitlines()]
    result, = [r for r in rows if r["inputs"] == first["request"]["inputs"]]
    with reply.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=trial)
        writer.writeheader()
        writer.writerow(dict(trial, answer=result["answer"], source=result["source"]))
    _cli("--resume", start, "--reply", reply, *supply, "--out", after)
    _cli(*args, *supply, "--out", end, "--graph")
    assert "Reproduced" in _cli("--check", end)
    for artifact in ("journal.json", "report.json", "review.html"):
        assert (after / artifact).read_bytes() == (end / artifact).read_bytes()
    study = json.loads((end / "report.json").read_bytes())
    assert study["spent"] == budget and study["state"] == "resolved"
    index = json.loads((end / "graph-index.json").read_bytes())
    graph = pygrap.IndexedKnowledgeGraph(str(end / "graph"))
    paths = graph.trace_paths(index["study"], [step("invented", "ExperimentInput"),
                                               step("requested_in", "InvestigationRound"),
                                               step("result", "DecisionObservation")])
    assert len(paths["paths"]) == len(rows)
    html = (end / "review.html").read_text("utf8")
    if name == "cache":
        assert "42" in html and "43" in html and "age_ms" in html
        assert len(index["observations"]) == 8
        trace = graph.trace_paths(index["study"], [step("localized", "MeasuredBoundary"),
                                                   step("endpoint", "DecisionObservation")])
        assert len(trace["paths"]) == 2
    else:
        assert "station" in html and "chilled" in html and "401" in html
        assert len(study["invention"]["cases"]) == 5


def test_future_supply_is_keyed_by_full_typed_inputs_and_bound_to_the_question(tmp_path):
    start, supply = tmp_path / "study", tmp_path / "measurements.jsonl"
    row = json.loads((P / "cache-trials.jsonl").read_text("utf8").splitlines()[-1])
    row["inputs"]["age_ms"] = 32.0
    supply.write_text(json.dumps(row), encoding="utf8")
    args = [*_start("cache", 6), "--supply", supply, "--out", start]
    _cli(*args, expected=1)
    assert not json.loads((start / "journal.json").read_bytes())["events"]
    row.update(inputs=dict(row["inputs"], age_ms=32), source=[])
    supply.write_text(json.dumps(row), encoding="utf8")
    assert "source" in _cli(*args, expected=2)
    row["question"] = "Some other question"
    supply.write_text(json.dumps(row), encoding="utf8")
    assert "question" in _cli(*args, expected=2)
    assert "--invent" in _cli("--resume", start, "--invent", P / "cache-domain.json", "--out", start, expected=2)
