"""Exercise multi-profile design comparison and replay on complete scheduler reports."""

from copy import deepcopy
import csv
import json

import pytest

from tests.test_chain_changes_cli import _cli as learn, BASE, P
from tests.test_decisions_cli import _cli


@pytest.fixture(scope="module")
def studies(tmp_path_factory):
    root = tmp_path_factory.mktemp("profiles")
    sources = []
    for name, render, graphics in [("base", 600, 3000), ("slow", 1050, 3000), ("busy", 1150, 4000)]:
        data = json.loads((P / "resources.json").read_bytes())
        data["tasks"]["render"]["cost_us"] = render
        data["background"]["graphics"]["cost_us"] = graphics
        workload = root / f"{name}.json"
        workload.write_text(json.dumps(data))
        learn(*BASE, "--resources", workload, "--synthesize", P / "synthesize.json", "--out", root / name)
        sources.append((name, workload, root / name / "report.json"))
    return sources


def test_common_selection_covers_entire_grid_and_pinned_design_replays_in_every_profile(tmp_path, studies):
    import pygrap
    from grap_mcp.evidence.verification import step

    folder = tmp_path / "study"
    args = ["--designs", studies[0][2], "--scenario", "slow", studies[1][2], "--scenario", "busy", studies[2][2]]
    _cli(*args, "--out", folder, "--graph")
    assert "Reproduced" in _cli(*args, "--check", folder)
    report = json.loads((folder / "report.json").read_bytes())
    common = report["workloads"]
    assert common["counts"] == {"always": 8, "sometimes": 7, "never": 273}
    assert common["choice"]["id"] == 201 and common["choice"]["worst_us"] == 106149
    assert common["designs"][165]["failures"]["slow"] == "render late by 2050 us"
    assert common["designs"][166]["failures"]["busy"] == "panel needs 6.3% above 6%"
    assert all(r["basis"] == "models" for r in report["checks"])
    index = json.loads((folder / "graph-index.json").read_bytes())
    graph = pygrap.IndexedKnowledgeGraph(str(folder / "graph"))
    paths = graph.trace_paths(index["question"], [step("tested_under", "DecisionSource", profile="busy")])
    assert paths["paths"][0][0]["to"] == index["sources"]["scenario.busy"]
    with (folder / "workloads.csv").open(newline="", encoding="utf-8") as file:
        rows = list(csv.DictReader(file))
    assert len(rows) == 288 and all(None not in r and None not in r.values() for r in rows)
    assert rows[200]["selected"] == "1"
    for name, workload, source in studies:
        learn(*BASE, "--resources", workload, "--synthesize", folder / "robust-design.json", "--out", tmp_path / name)
        replay = json.loads((tmp_path / name / "report.json").read_bytes())["synthesis"]
        row, = replay["designs"]
        original = json.loads(source.read_bytes())["synthesis"]["designs"][200]
        assert row == dict(original, id=1)
    (folder / "workloads.csv").write_text("stale")
    assert "workloads.csv differs" in _cli(*args, "--check", folder, expected=2)


def test_infeasible_workload_cannot_offer_a_design_or_reuse_an_old_choice(tmp_path, studies):
    data = json.loads(studies[0][1].read_bytes())
    data["tasks"]["render"]["cost_us"] = 2100
    workload = tmp_path / "overloaded.json"
    workload.write_text(json.dumps(data))
    blocked, out = tmp_path / "blocked", tmp_path / "study"
    learn(*BASE, "--resources", workload, "--synthesize", P / "synthesize.json", "--out", blocked, expected=1)
    args = ["--designs", studies[0][2], "--scenario", "overloaded", blocked / "report.json"]
    assert "No design" in _cli(*args, "--out", out, expected=1)
    report = json.loads((out / "report.json").read_bytes())
    assert report["state"] == "infeasible" and report["workloads"]["counts"]["always"] == 0
    assert "choice" not in report["workloads"] and not (out / "robust-design.json").exists()
    assert "Reproduced" in _cli(*args, "--check", out, expected=1)
    (out / "robust-design.json").write_text("{}")
    assert "unexpected robust-design.json" in _cli(*args, "--check", out, expected=2)


def test_refuse_mismatched_or_partial_workload_reports(studies):
    from grap_mcp.evidence.workload_study import combine

    base, slow = [json.loads(source.read_bytes()) for _, _, source in studies[:2]]
    for path, replacement, error in [
        (["synthesis", "state"], "limited", "complete architecture"),
        (["synthesis", "request", "deadline_us"], 90000, "same fitted evidence"),
        (["recordings"], {}, "same fitted evidence"),
        (["synthesis", "designs", 0, "values", 0], 1234, "search grid"),
        (["resources", "profile", "tasks", "render", "deadline_us"], 4000, "deadlines"),
        (["synthesis", "designs", 200, "worst_us"], True, "metric"),
        (["synthesis", "choice", "id"], 201, "selected settings"),
        (["synthesis", "counts", "feasible"], 2, "design counts"),
    ]:
        other = deepcopy(slow)
        item = other
        for key in path[:-1]:
            item = item[key]
        item[path[-1]] = replacement
        with pytest.raises(ValueError, match=error):
            combine({"nominal": base, "other": other})


def test_scenario_names_are_unique_and_require_a_grid(tmp_path, studies):
    base, other = studies[0][2], studies[1][2]
    args = [base, "--scenario", "nominal", other, "--out", tmp_path / "out"]
    assert "use --designs" in _cli(*args, expected=2)
    assert "duplicate scenario" in _cli("--designs", *args, expected=2)
