"""Cross-check architecture search against every input and delay on a small timed system."""

from bisect import bisect_left
from copy import deepcopy
from itertools import product
import json

import pytest

from grap_mcp.evidence import chain_design, chain_resources, chain_synthesis, chain_timing
from tests.test_chain_changes import _report, P
from tests.test_chain_delivery import _task, _models, LOSS
from tests.test_chain_schedule import _direct


def _tiny():
    rules, config = _models(_task("send", 6, delivery=LOSS, transfer_us=[1, 3]), _task("read", 6, 3))
    profile = dict(
        tasks=dict(send=dict(cpu="a", cost_us=1, priority=1),
                   read=dict(cpu="b", cost_us=1, priority=2, deadline_us=2)),
        buses=dict(can=1000000, fast=2000000),
        frames=dict(send=dict(bus="can", bits=2, priority=2)),
        background=dict(work=dict(cpu="b", period_us=6, phase_us=3, cost_us=2, priority=0),
                        traffic=dict(bus="can", period_us=6, phase_us=1, bits=2, priority=1)))
    report = dict(rules=rules, fit=dict(supported=["C1"], possible=["C1"]), recordings=dict(config=config))
    report["resources"] = chain_resources.assess(report, profile)
    return report


def _grid():
    return dict(deadline_us=24, tasks=dict(read=dict(cpu=["a", "b"], period_us=[4, 6, 8],
                                                   phase_us=[0, 2, 3, 5], priority=[1, 2])),
                frames=dict(send=dict(bus=["can", "fast"], priority=[0, 2])))


def _simulate(route, jobs, delay):
    # All periods and loss cycles divide 72. Observe two full cycles of
    # input edges after reset and leave another cycle for the last response.
    path = [dict(route[0], transfer_us=[delay, delay]), route[1]]
    streams = list(chain_resources._streams(path, jobs))
    samples, worst = _direct(path, streams, 216)
    assert samples[-1] >= 143
    return [bisect_left(samples, t) for t in range(144)], any(worst[s.name] > s.deadline for s in streams)


def test_complete_search_matches_tick_simulator_for_every_delay_and_onset():
    report, grid = _tiny(), _grid()
    study = chain_synthesis.search(report, grid)
    route = report["rules"][0]["stages"]
    jobs = report["resources"]["profile"]
    delays = range(1, 4)
    baseline = {d: _simulate(route, jobs, d)[0] for d in delays}
    feasible = {}
    choices = (["a", "b"], [4, 6, 8], [0, 2, 3, 5], [1, 2], ["can", "fast"], [0, 2])
    for values in product(*choices):
        cpu, period, phase, priority, bus, arbitration = values
        if phase >= period or (cpu == "a" and priority == 1):
            continue
        path, profile = deepcopy(route), deepcopy(jobs)
        path[1].update(period_us=period, phase_us=phase)
        profile["tasks"]["read"].update(cpu=cpu, priority=priority)
        profile["frames"]["send"].update(bus=bus, priority=arbitration)
        delays_us, deltas = [], []
        for delay in delays:
            new, missed = _simulate(path, profile, delay)
            if missed:
                break
            delays_us.extend(finish - t for t, finish in enumerate(new))
            deltas.extend(b - a for a, b in zip(baseline[delay], new))
        else:
            if max(delays_us) <= grid["deadline_us"] and max(deltas) <= 0:
                feasible[values] = max(delays_us), [min(deltas), max(deltas)]
    rows = study["designs"]
    assert study["state"] == "complete" and len(rows) == 192 and len(feasible) == 94
    assert {tuple(d["values"]): (d["worst_us"], d["delta_us"])
            for d in rows if d["state"] == "feasible"} == feasible
    assert set(study["counts"]) == {"deadline", "job", "phase", "priority", "regression", "feasible"}


def _example(*captures):
    report = _report("with-relay.candump", *captures)
    report["resources"] = chain_resources.read(report, P / "resources.json")
    return report


def test_recommendation_requires_every_surviving_route_and_every_repartitioned_delay():
    report = _example()
    # Make the slower route unresolved. It must still be covered.
    report["holdout"]["supported"] = ["C11"]
    before = deepcopy(report)
    study = chain_synthesis.read(report, P / "synthesize.json")
    assert report == before
    assert study["frontier"] == [[166, 167, 201], [169]]
    choice = study["choice"]
    assert choice["id"] == 166 and study["counts"]["feasible"] == 15
    assert [(c["chain"], c["stages"][2]["transfer_us"], c["schedule"]["range_us"][1])
            for c in choice["cases"]] == [
                ("C11", [1000, 10000], 75599), ("C11", [10001, 20000], 85599),
                ("C19", [1000, 10000], 95599), ("C19", [10001, 20000], 105599)]
    assert choice["test"] == dict(state="found", edge_us=[1, 40000], read_us=[75600, 125599])
    pinned = choice["settings"]
    assert "panel_aux" not in pinned["max_load_pct"]
    assert chain_synthesis.search(report, pinned)["choice"]["cases"] == choice["cases"]
    assert chain_synthesis.search(report, dict(pinned, deadline_us=105598))["state"] == "infeasible"
    assert chain_synthesis.search(report, dict(pinned, deadline_us=105599))["state"] == "complete"


def test_objective_order_and_single_edit_witnesses():
    report = _example("inbox-chain-loss.candump")
    grid = json.loads((P / "synthesize.json").read_bytes())
    study = chain_synthesis.search(report, grid)
    assert study["counts"] == dict(deadline=86, job=68, phase=32, regression=23, feasible=15, load=64)
    assert [edit["undo"] for edit in study["choice"]["changes"]] == [22, 154, 165]
    rows = study["designs"]
    assert rows[21]["response_us"] == 135599 and rows[153]["response_us"] == 145599
    assert rows[164]["margin_us"] == -1600 and rows[164]["job"] == "render"
    assert rows[156]["state"] == "regression" and rows[156]["delay_increase_us"] == 30000
    assert rows[165]["cpu_us_per_s"] == 207000 and rows[165]["bus_us_per_s"] == 18200
    assert rows[165]["delta_us"] == [-150000, 0] and rows[165]["edits"] == 3
    assert rows[166]["values"][4] == 0 and rows[200]["values"][1] == "panel_aux"
    faster = chain_synthesis.search(report, dict(grid, minimize=["worst_us", "cpu_us_per_s"]))
    assert faster["choice"]["id"] == 169
    assert rows[168]["worst_us"] == 65599 and rows[168]["cpu_us_per_s"] == 225000
    assert faster["designs"] == rows


def test_cap_boundary_no_op_and_overloaded_baseline():
    report = _example("inbox-chain-loss.candump")
    spec = dict(deadline_us=185599, tasks=dict(render=dict(cpu=["panel"])), max_load_pct=dict(panel=3.6))
    original = chain_synthesis.search(report, spec)
    assert original["choice"]["changes"] == [] and original["choice"]["test"] == dict(state="none")
    assert original["cache_hits"] == 1
    spec["max_load_pct"]["panel"] = 3.599999999
    assert chain_synthesis.search(report, spec)["counts"] == {"load": 1}
    profile = deepcopy(report["resources"]["profile"])
    profile["tasks"]["sample"]["cost_us"] = 10000
    report["resources"] = chain_resources.assess(report, profile)
    spec = dict(deadline_us=500000, tasks=dict(sample=dict(period_us=[20000])))
    assert chain_synthesis.search(report, spec)["state"] == "unavailable"
    rescued = chain_synthesis.search(report, dict(spec, max_regression_us=None))
    assert "test" not in rescued["choice"] and "delta_us" not in rescued["designs"][0]


def test_no_selection_without_support_or_after_any_limit(monkeypatch):
    report, grid = _tiny(), _grid()
    with monkeypatch.context() as patch:
        patch.setattr(chain_synthesis, "MAX_CASES", 4)
        partial = chain_synthesis.search(report, grid)
        assert partial["counts"]["feasible"] > 0
        assert partial["state"] == "limited" and not partial["frontier"] and "choice" not in partial
    with monkeypatch.context() as patch:
        patch.setattr(chain_timing, "MAX_CANDIDATES", 1)
        assert chain_synthesis.search(report, grid)["state"] == "limited"
    monkeypatch.setattr(chain_synthesis, "MAX_EVENTS", 1)
    assert chain_synthesis.search(report, grid)["state"] == "limited"
    report["fit"]["supported"] = []
    assert chain_synthesis.search(report, grid)["state"] == "unavailable"


@pytest.mark.parametrize("changes", [
    {"deadline_us": True}, {"deadline_us": 0}, {"max_regression_us": -1},
    {"max_load_pct": {"ghost": 1}}, {"max_load_pct": {"b": 101}},
    {"minimize": ["unknown"]}, {"minimize": ["edits", "edits"]}, {"minimize": []},
    {"tasks": {"unknown": {"priority": [2]}}}, {"tasks": {"send": {"cost_us": [1]}}},
    {"tasks": {"send": {"period_us": [6, 6]}}}, {"tasks": {"send": {"period_us": [0]}}},
    {"tasks": {"send": {"cpu": ["can"]}}}, {"frames": {"send": {"bus": ["other"]}}},
    {"tasks": {"send": {"phase_us": {"from": 0, "through": 50000, "step": 1}}}},
    {"tasks": {"send": {"priority": list(range(256)), "phase_us": list(range(17))}}},
    {"background": {"work": {"phase_us": {"from": 0, "through": 5, "step": 0}}}},
    {"tasks": {}, "frames": {}}, {"other": True},
])
def test_bad_grid_fails_before_expansion(changes):
    with pytest.raises(ValueError):
        chain_design.space({**_grid(), **changes}, _tiny()["resources"]["profile"])
