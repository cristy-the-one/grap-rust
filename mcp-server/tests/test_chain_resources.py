"""Resource analysis stays conditional on the fitted models and explicit workload."""

import csv
from copy import deepcopy
import json

from grap_mcp.evidence import chain_changes, chain_resources, chain_timing
from tests.test_chain_changes import _report
from tests.test_chain_changes_cli import _cli, BASE, P


LOAD = ["--resources", P / "resources.json"]
STUDY = ["--what-if", P / "resource-changes.json"]


def _study(*captures):
    data = _report(*captures)
    data["what_if"] = chain_changes.read(data, STUDY[-1])
    return data


def test_feasibility_includes_every_survivor_and_suggests_a_common_measurement(monkeypatch):
    report = _study("with-relay.candump")
    original = deepcopy(report)
    study = chain_resources.read(report, LOAD[-1])
    assert report == original
    assert study["state"] == "complete" and study["shortlist"] == ["no_loss_render_20ms"]
    best = study["scenarios"]["no_loss_render_20ms"]
    assert len(best["cases"]) == 4 and {c["chain"] for c in best["cases"]} == {"C11", "C19"}
    assert best["test"] == dict(state="found", edge_us=[1, 40000], read_us=[85600, 125599])
    assert best["worst_us"] == 85599 and best["delta_us"] == [-100000, 0]
    assert study["scenarios"]["publish_and_render"]["state"] == "miss"
    assert study["scenarios"]["sample_350us"]["state"] == "overload"
    assert "worst_us" not in study["scenarios"]["sample_350us"]
    # An unconfirmed baseline can rule out a proposal but cannot qualify one.
    report["holdout"]["supported"] = []
    assert not chain_resources.read(report, LOAD[-1])["shortlist"]
    monkeypatch.setattr(chain_timing, "MAX_CYCLE_EVENTS", 1)
    limited = chain_resources.read(original, LOAD[-1])
    assert limited["state"] == "limited" and not limited["shortlist"]
    report["holdout"]["possible"] = []
    assert chain_resources.read(report, LOAD[-1])["state"] == "unavailable"


def test_same_cpu_load_at_different_phases_changes_the_decision():
    report = _study("with-relay.candump", "inbox-chain-loss.candump")
    workload = json.loads(LOAD[-1].read_bytes())
    original = chain_resources.assess(report, workload)
    workload["background"]["graphics"]["phase_us"] = 76000
    shifted = chain_resources.assess(report, workload)
    assert original["shortlist"] == ["no_loss_render_20ms"]
    assert shifted["shortlist"] == ["no_loss_render_50ms", "no_loss_render_20ms"]
    for study in (original, shifted):
        case, = study["scenarios"]["no_loss_render_50ms"]["cases"]
        assert study["schedules"][case["schedule"]]["loads"]["panel"] == .042


def test_loaded_report_explains_missed_jobs_and_keeps_timing_predictions_unchanged(tmp_path):
    import pygrap
    from grap_mcp.evidence.verification import step

    plain, new = tmp_path / "timing", tmp_path / "scheduled"
    _cli(*BASE, *STUDY, "--out", plain)
    args = [*BASE, *STUDY, *LOAD]
    text = _cli(*args, "--out", new, "--graph")
    assert "Shortlist under load - no_loss_render_20ms" in text
    assert "publish frame late by 0.05 ms" in text and "render late by 1.6 ms" in text
    assert "Reproduced" in _cli(*args, "--check", new)
    report = json.loads((new / "report.json").read_bytes())
    r = report.pop("resources")
    assert report == json.loads((plain / "report.json").read_bytes())
    for name in ("record.csv", "experiments.csv", "what-if.csv", "task-chains.csv"):
        assert (plain / name).read_bytes() == (new / name).read_bytes()
    assert r["baseline"]["worst_us"] == 185599 and r["baseline"]["state"] == "late"
    choices = r["scenarios"]
    assert choices["no_loss"]["margin_us"] == -599
    assert choices["publish_and_render"]["margin_us"] == 6401
    assert choices["publish_and_render"]["delta_us"] == [-100000, 53000]
    best = choices["no_loss_render_20ms"]
    assert best["state"] == "feasible" and best["margin_us"] == 39401
    assert best["test"] == dict(state="found", edge_us=[140001, 200000], read_us=[225600, 325599])
    for case in best["cases"]:
        assert case["comparison"]["replay"] == dict(
            run="H2/1", line=13, onset_us=145000, before_us=180600, after_us=80600)
    with (new / "resources.csv").open(newline="", encoding="utf-8") as file:
        rows = list(csv.DictReader(file))
    assert all(None not in row and None not in row.values() for row in rows)
    msg, = (row for row in rows if row["design"] == "publish_25ms" and row["job"] == "publish frame")
    assert [msg[k] for k in ("release_us", "start_us", "finish_us", "margin_us", "interference_us")] == [
        "30650", "30840", "31100", "-50", "status=190"]
    page = (new / "review.html").read_text(encoding="utf-8")
    assert "Where deadlines slip" in page and "graphics 75.25–78.25 ms" in page
    assert "180.6 ms originally and 80.6 ms" in page
    assert "225.6–325.599 ms" in page and 'href="resources.csv"' in page and "<script" not in page
    index = json.loads((new / "graph-index.json").read_bytes())
    graph = pygrap.IndexedKnowledgeGraph(str(new / "graph"))
    candidate = index["scenarios"]["no_loss_render_50ms"]
    schedule = step("scheduled_as", "ResourceSchedule", chain="C19", state="miss")
    miss = step("schedules", "ScheduledJob", name="render", margin_us="-1600")
    delay = step("delayed_by", "ScheduledJob", work_us="3000")
    assert graph.trace_paths(candidate, [schedule, miss, delay])["paths"]
    (new / "resources.csv").write_text("stale")
    assert "resources.csv differs" in _cli(*args, "--check", new, expected=2)


def test_baseline_only_and_invalid_workload_handling(tmp_path):
    dest = tmp_path / "base"
    _cli(*BASE, *LOAD, "--out", dest)
    data = json.loads((dest / "report.json").read_bytes())
    assert "what_if" not in data and data["resources"]["baseline"]["state"] == "feasible"
    assert not (dest / "what-if.csv").exists()
    invalid, out = tmp_path / "bad.json", tmp_path / "bad"
    invalid.write_text('{"tasks":{}}')
    assert "every task" in _cli(*BASE, "--resources", invalid, "--out", out, expected=2)
    assert "DBC chain profile" in _cli(BASE[0], *LOAD, "--out", out, expected=2)
    assert not out.exists()
