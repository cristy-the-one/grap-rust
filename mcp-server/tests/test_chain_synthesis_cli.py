"""Exercise the CLI, artifact verifier and graph together."""

import csv
import json

from grap_mcp.evidence.verification import step
from tests.test_chain_changes_cli import _cli, BASE, P
from tests.test_chain_resources import LOAD, STUDY


GRID = ["--synthesize", P / "synthesize.json"]


def test_replayable_selection_and_provenance_without_changing_measurements(tmp_path):
    import pygrap

    original, out, replay = tmp_path / "original", tmp_path / "search", tmp_path / "replay"
    args = [*BASE, *LOAD, *STUDY]
    _cli(*args, "--out", original)
    log = _cli(*args, *GRID, "--out", out, "--graph")
    assert "288 of 288 checked, 15 feasible" in log and "105.599 ms" in log
    assert "Reproduced" in _cli(*args, *GRID, "--check", out)
    report = json.loads((out / "report.json").read_bytes())
    study = report.pop("synthesis")
    assert report == json.loads((original / "report.json").read_bytes())
    for name in ("record.csv", "experiments.csv", "task-chains.csv", "what-if.csv", "resources.csv"):
        assert (original / name).read_bytes() == (out / name).read_bytes()
    with (out / "designs.csv").open(newline="", encoding="utf-8") as file:
        rows = list(csv.DictReader(file))
    assert len(rows) == 288 and all(None not in row and None not in row.values() for row in rows)
    selection, = [r for r in rows if r["selected"] == "1"]
    assert selection["design"] == "D166" and selection["margin_us"] == "19401"
    assert rows[156]["state"] == "regression" and rows[156]["delta_max_us"] == ""
    assert [r["design"] for r in rows if r["frontier_group"] == "1"] == ["D166", "D167", "D201"]
    html = (out / "review.html").read_text(encoding="utf-8")
    assert "D22" in html and "D165" in html and "D169" in html and "225.6–325.599" in html
    assert 'href="chosen-design.json"' in html and 'href="designs.csv"' in html and "<script" not in html

    index = json.loads((out / "graph-index.json").read_bytes())
    graph = pygrap.IndexedKnowledgeGraph(str(out / "graph"))
    selected = step("selects", "ArchitectureDesign", deadline_us="125000")
    schedule = step("scheduled_as", "ResourceSchedule", chain="C19", worst_us="105599", delta_max_us="0")
    render = step("schedules", "ScheduledJob", name="render", period_us="50000")
    assert graph.trace_paths(index["search"], [selected, schedule, render])["paths"]
    revert = step("reverts_to", "ArchitectureDesign", field="background.graphics.phase_us", state="job")
    assert graph.trace_paths(index["designs"]["D166"], [revert, step("fails_for", "TaskChain")])["paths"]
    assert graph.trace_paths(index["designs"]["D166"], [schedule, step("uses_baseline", "TaskChain")])["paths"]

    pinned = out / "chosen-design.json"
    assert json.loads(pinned.read_bytes()) == study["choice"]["settings"]
    _cli(*BASE, *LOAD, "--synthesize", pinned, "--out", replay)
    again = json.loads((replay / "report.json").read_bytes())["synthesis"]
    assert again["count"] == 1 and again["choice"]["cases"] == study["choice"]["cases"]
    assert again["choice"]["test"] == study["choice"]["test"]
    pinned.write_text("{}")
    assert "chosen-design.json differs" in _cli(*args, *GRID, "--check", out, expected=2)


def test_failed_search_never_exports_an_action_and_detects_stale_files(tmp_path):
    invalid, out = tmp_path / "spec.json", tmp_path / "out"
    assert "needs a workload" in _cli(*BASE, *GRID, "--out", out, expected=2)
    args = [*BASE, *LOAD, "--synthesize", invalid]
    invalid.write_text('{"deadline_us": 1, "deadline_us": 2}')
    assert "duplicate" in _cli(*args, "--out", out, expected=2).lower()
    assert not out.exists()
    invalid.write_text('{"deadline_us": 1, "tasks": {"publish": {"period_us": [50000]}}}')
    log = _cli(*args, "--out", out, expected=1)
    assert "No design" in log and "Original job deadlines" in log
    assert (out / "designs.csv").is_file() and not (out / "chosen-design.json").exists()
    assert "Reproduced" in _cli(*args, "--check", out, expected=1)
    (out / "chosen-design.json").write_text("{}")
    assert "unexpected chosen-design.json" in _cli(*args, "--check", out, expected=2)
