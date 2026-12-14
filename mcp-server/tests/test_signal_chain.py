"""Cross-check distributed timing against an independent forward, per-microsecond simulation."""

from collections import defaultdict
from itertools import product
from math import lcm
from pathlib import Path
from random import Random

import pytest

from grap_mcp.evidence import chain_probes, chain_review, chain_timing, signal_capture, signal_chain


P = Path(__file__).parents[2] / "examples" / "task-chain"


def _data(*test):
    return signal_capture.read([P / "baseline.candump"], [P / x for x in test], P / "cluster.dbc", P / "chain.json")


def _stage(name, period, phase=0, delay=(0, 0), **kwargs):
    return dict(name=name, period_us=period, phase_us=phase, transfer_us=list(delay), **kwargs)


def _models(*stages):
    config, _ = chain_timing.settings(dict(stages=list(stages)), ["x"])
    return chain_timing.candidates(config), dict(chain=config)


def _simulate(stages, delays, stop):
    """Send actual writes to receiver inboxes. Each write carries its originating tick."""
    arrivals = defaultdict(dict)
    inbox = [None] * len(stages)
    published = inbox.copy()
    for t in range(stop):
        for i, stage in enumerate(stages):
            if i in arrivals[t]:
                inbox[i] = arrivals[t][i]
            if t % stage["period_us"] != stage["phase_us"]:
                continue
            published[i] = t if not i else inbox[i]
            if i < len(delays):
                arrivals[t + delays[i]][i + 1] = published[i]
        yield tuple(published)


def test_backward_paths_and_latency_extremes_against_forward_simulation():
    rng = Random(6479)
    for _ in range(60):
        periods = rng.choices(range(2, 8), k=rng.randrange(2, 7))
        delays = rng.choices(range(10), k=len(periods) - 1)
        stages = [_stage(f"t{i}", p, rng.randrange(p), [d, d]) for i, (p, d) in enumerate(zip(periods, delays))]
        routes, _ = _models(*stages, dict(name="last", period_us=periods[-1], phase_us=rng.randrange(periods[-1])))
        path = routes[0]["stages"]
        cycle = lcm(*periods)
        sim = list(_simulate(path, delays, cycle + sum(periods) + sum(delays) + 1))
        for t, row in enumerate(sim):
            for i, value in enumerate(row):
                source = chain_timing.ancestry(path, i, t)[0]
                assert (source if source >= 0 else None) == value
        reactions = []
        for t in range(cycle):
            first = next(u for u in range(t, len(sim)) if sim[u][-1] is not None and sim[u][-1] >= t)
            assert first == chain_timing.propagate(path, t)[-1]
            reactions.append(first - t)
        timing = chain_timing.latency(path, [cycle])
        assert timing["range_us"] == [min(reactions), max(reactions)]
        assert reactions[timing["best_onset_us"]] == min(reactions)
        assert reactions[timing["worst_onset_us"]] == max(reactions)
        assert timing["worst_path"][-1]["us"] == timing["worst_onset_us"] + max(reactions)
        for key, elapsed in zip(("best_path", "worst_path"), timing["range_us"]):
            assert sum(hop["span_us"] for hop in timing[key]) == elapsed
            for hop in timing[key]:
                assert hop["wait_us"][0] >= 0
                assert hop["wait_us"][0] + hop["transfer_us"][1] == hop["span_us"]
                assert hop["wait_us"][1] + hop["transfer_us"][0] == hop["span_us"]


def test_every_integer_delay_belongs_to_one_exact_class_including_coincident_ticks():
    stages = [_stage("sender", 4, 3, (0, 10)), _stage("relay", 6, 1, (0, 8)), dict(name="sink", period_us=9, phase_us=1)]
    rules, _ = _models(*stages)
    seen = set()
    for rule in rules:
        path = rule["stages"]
        bands = [range(s["transfer_us"][0], s["transfer_us"][1] + 1) for s in path[:-1]]
        traces = set()
        for delays in product(*bands):
            assert delays not in seen
            seen.add(delays)
            traces.add(tuple(_simulate(path, delays, 100)))
        trace, = traces
        for t, row in enumerate(trace):
            ticks = chain_timing.ancestry(path, 2, t)
            assert (ticks[0] if ticks[0] >= 0 else None) == row[-1]
            for hop in chain_timing.path(path, ticks)[1:]:
                low, high = hop["transfer_us"]
                assert min(hop["wait_us"]) >= 0
                assert [low + hop["wait_us"][1], high + hop["wait_us"][0]] == [hop["span_us"]] * 2
    assert seen == set(product(range(11), range(9)))


def test_training_plan_is_blind_and_one_frame_breaks_the_endpoint_alias():
    baseline = signal_chain.analyze(_data())
    display = signal_chain.analyze(_data("display-only.candump"))
    report = signal_chain.analyze(_data("with-relay.candump"))
    for key in ("rules", "plan", "fit"):
        assert report[key] == baseline[key] == display[key]
    assert baseline["fit"]["supported"] == ["C1", "C2", "C3", "C4"]
    assert [r["stages"][-2]["transfer_us"] for r in report["rules"]] == [[1000, 20000], [20001, 40000]] * 2
    assert [r["latency"]["range_us"] for r in report["rules"]] == [
        [25000, 124999], [75000, 174999], [25000, 124999], [85000, 184999]]
    plan = report["plan"]
    assert plan["endpoint"] == [["C1", "C3"], ["C2"], ["C4"]]
    assert len(plan["mapped"]) == 4 and plan["cycle_us"] == 100000
    assert [p["edge_us"] for p in plan["experiments"]] == [[40001, 50000], [50001, 100000]]
    assert plan["controls"] == [
        dict(id="K1", level=0, read_from_us=125000, needed_by=["C1", "C3"]),
        dict(id="K2", level=1, read_from_us=125000, needed_by=["C4"]),
    ]
    assert display["holdout"]["possible"] == ["C1", "C3"]
    assert "Read publish at 55\u2013104.999 ms" in chain_review.render(display)
    assert not display["holdout"]["observations"]["P1.1"]
    assert report["state"] == "single" and report["holdout"]["supported"] == ["C3"]
    assert {q: [r["line"] for r in rows] for q, rows in report["holdout"]["observations"].items()} == {
        "P1.1": [6], "P1.2": [8], "P2.1": [20]}
    failure = report["holdout"]["scores"]["C1"]["failure"]
    assert (failure["line"], failure["predicted"], failure["observed"]) == (6, 1, 0)
    ref, = (r for r in report["holdout"]["scores"]["C3"]["examples"] if r.get("reaction"))
    assert [s["us"] for s in ref["path"]] == [100000, 102000, 105000, 125000]
    assert ref["input_lines"] == [19, 21] and ref["age_us"] == 27000 and ref["readout_us"] == 2000
    assert ref["path"][-1]["wait_us"] == [0, 19000]
    step = ref["reaction"]
    assert step["latency_us"] == 50000 and step["lines"] == [17, 18]
    assert [s["us"] for s in step["path"]] == [80000, 82000, 105000, 125000]


def _check_plan(rules, plan, horizon):
    """Compare equivalence and each experiment against independently scheduled writes."""
    assert plan["state"] == "complete"
    endpoints, answers = defaultdict(list), defaultdict(list)
    for rule in rules:
        stages = rule["stages"]
        delays = [s["transfer_us"][0] for s in stages[:-1]]
        trace = list(_simulate(stages, delays, horizon))
        endpoints[tuple(row[-1] for row in trace)].append(rule["id"])
        indices = {s["name"]: i for i, s in enumerate(stages)} | {"response": -1}
        bits = []
        for trial in plan["experiments"]:
            for q in trial["readings"]:
                index = indices[q["channel"]]
                expected = q["predicted"][rule["id"]]
                for onset, read in product(trial["edge_us"], q["read_us"]):
                    assert trace[read][index] == q["sources"][rule["id"]]
                    assert int(trace[read][index] >= onset) == expected
                bits.append(expected)
        answers[tuple(bits)].append(rule["id"])
    assert plan["endpoint"] == list(endpoints.values())
    assert plan["instrumented"] == list(answers.values())


def test_both_ends_of_each_proposed_window_separate_the_predicted_classes():
    rules, config = _models(_stage("sample", [3, 4], [0, 2], (1, 2)),
                            dict(name="sink", period_us=6, phase_us=2))
    plan = chain_probes.plan(rules, config)
    assert plan["endpoint"] == plan["instrumented"]
    _check_plan(rules, plan, 60)


def test_mixed_routes_taps_and_clock_choices_against_forward_simulation():
    rng = Random(6479)
    for _ in range(90):
        periods = [rng.randint(2, 7) for _ in range(4)]
        phases = [rng.sample(range(p), rng.choice([1, 2])) for p in periods[:3]]
        rules, config = _models(_stage("sample", periods[0], phases[0]),
                                _stage("process", periods[1], phases[1], optional=True),
                                _stage("publish", periods[2], phases[2], (0, 1), tap={}),
                                dict(name="sink", period_us=periods[3], phase_us=rng.sample(range(periods[3]), 2)))
        _check_plan(rules, chain_probes.plan(rules, config), 2 * lcm(*periods) + sum(periods) + 4)


def test_unmapped_instrumentation_is_suggested_but_never_credited():
    data = _data("display-only.candump")
    config = data["config"]["chain"]
    config["taps"] = []
    config["stages"][2]["observe"] = None
    del data["config"]["signals"]["publish"]
    for run in data["runs"]:
        del run["samples"]["publish"]
    report = signal_chain.analyze(data)
    plan = report["plan"]
    assert plan["mapped"] == plan["endpoint"] and len(plan["instrumented"]) == 4
    q, = [q for p in plan["experiments"] for q in p["readings"] if not q["mapped"]]
    assert q["channel"] == "publish"
    assert not report["holdout"]["observations"][q["id"]]
    assert "Instrument publish" in chain_review.render(report)


def test_no_measurement_can_separate_equivalent_internal_schedules():
    rules, config = _models(_stage("source", 5), dict(name="middle", period_us=5, phase_us=0, optional=True),
                            dict(name="sink", period_us=5, phase_us=0))
    plan = chain_probes.plan(rules, config)
    assert plan["endpoint"] == plan["instrumented"] == [["C1", "C2"]]
    assert not plan["experiments"]


def test_gap_can_refute_shared_input_but_cannot_supply_positive_support():
    data = _data()
    run, = data["runs"]
    run["samples"] = dict(dark=[], publish=[dict(us=105000, line=4, level=0)],
                          response=[dict(us=127000, line=5, level=1)])
    report = signal_chain.analyze(data)
    score = report["fit"]["scores"]["C3"]
    assert score["reason"] == "shared_input"
    assert score["failure"]["source_us"] == score["conflict"]["source_us"] == 100000
    assert report["fit"]["possible"] == ["C2", "C4"]
    assert not report["fit"]["supported"] and report["state"] == "insufficient"
    run["samples"]["publish"].clear()
    run["samples"]["response"].append(dict(us=200000, line=6, level=0))
    assert signal_chain.analyze(data)["state"] == "refuted"


def test_reset_is_off_and_assignments_are_local_to_a_run():
    data = _data()
    run, = data["runs"]
    run["samples"] = dict(dark=[], publish=[], response=[dict(us=24999, line=4, level=1)])
    result = signal_chain.analyze(data)
    assert result["state"] == "refuted" and result["plan"]["state"] == "unneeded"
    assert all(s["reason"] == "reset" for s in result["fit"]["scores"].values())
    run["samples"]["response"][0]["us"] = 125000
    data["runs"].append(dict(run, id="T1/2", samples=dict(dark=[], publish=[],
                                                          response=[dict(us=125000, line=9, level=0)])))
    report = signal_chain.analyze(data)
    assert report["state"] == "insufficient" and len(report["fit"]["possible"]) == 4


def test_uncertainty_at_one_relevant_time_prevents_experiment_credit():
    data = _data("with-relay.candump")
    data["config"]["signals"]["dark"]["max_gap_us"] = 10000
    report = signal_chain.analyze(data)
    assert report["state"] == "insufficient"
    assert not report["holdout"]["observations"]["P1.1"]
    assert "Insufficient evidence" in chain_review.render(report)


def _short_capture(inputs, response, tap=()):
    data = _data()
    rules, config = _models(_stage("sample", 10, tap={}), dict(name="sink", period_us=10, phase_us=0))
    data["config"].update(config, inputs=["x"], signals={"x": {"max_gap_us": 30}})

    def samples(rows, start):
        return [dict(us=at, line=line, level=bit) for line, (at, bit) in enumerate(rows, start)]

    data["runs"][0]["samples"] = dict(x=samples(inputs, 1), sample=samples(tap, 10),
                                      response=samples(response, 20))
    return signal_chain.analyze(data)["fit"]["scores"][rules[0]["id"]]


@pytest.mark.parametrize("channel", ["sample", "response"])
def test_step_example_respects_readings_that_restrict_the_input_edge(channel):
    observed = [(10, 0), (20, 1)]
    response = [(0, 0), *(observed if channel == "response" else []), (30, 1)]
    score = _short_capture([(0, 0), (30, 1)], response, observed if channel == "sample" else [])
    assert score["state"] == "supported" and score["unknown"] == 2
    step, = [ref["reaction"] for ref in score["examples"] if ref.get("reaction")]
    assert step["onset_us"] == [11, 20]
    assert step["arrival_us"] == [20, 20] and step["example_us"] == 20
    assert [r["channel"] for r in step["constraints"]] == [channel, channel]
    assert [r["source_us"] for r in step["constraints"]] == [10, 20]


def test_nonmonotone_history_can_fit_without_a_persistent_step():
    score = _short_capture([(0, 0), (30, 1)], [(0, 0), (10, 1), (20, 0), (30, 1)])
    assert score["state"] == "supported"
    assert not any(ref.get("reaction") for ref in score["examples"])


def test_later_measured_rise_still_explained_when_capture_starts_high():
    score = _short_capture([(0, 1), (10, 0), (20, 1)], [(0, 1), (10, 0), (20, 1)])
    step, = [ref["reaction"] for ref in score["examples"] if ref.get("reaction")]
    assert step["onset_us"] == [11, 20]
    assert step["previous_level"] == 0


def test_short_pulse_can_be_missed_even_when_the_new_high_is_delivered():
    score = _short_capture([(0, 1), (5, 0), (6, 1), (10, 1)], [(0, 1), (10, 1)])
    step, = [ref["reaction"] for ref in score["examples"] if ref.get("reaction")]
    assert step["previous_source_us"] == 0 and step["previous_level"] == 1
    assert step["arrival_us"] == [10, 10]


@pytest.mark.parametrize("extra", [
    [(50000, 1), (52000, 0), (54000, 1)],  # a second edge before the first read
    [(50000, 1), (52000, None), (54000, 1)],  # inactive multiplexed input
    [(100000, 1), (110000, 0), (120000, 1)],  # interruption only after the tap
])
def test_probe_needs_a_single_confirmed_step_through_each_actual_read(extra):
    data = _data("with-relay.candump")
    rows = data["runs"][1]["samples"]["dark"]
    rows.extend(dict(us=at, line=i, level=level) for i, (at, level) in enumerate(extra, 100))
    rows.sort(key=lambda r: r["us"])
    result = signal_chain.analyze(data)["holdout"]
    assert result["possible"] == ["C3"]  # still test every measurement
    assert bool(result["observations"]["P1.1"]) == (extra[0][0] > 57000)
    assert not result["observations"]["P1.2"]
    assert len(result["observations"]["P2.1"]) == 1


def test_fast_upstream_tasks_do_not_exhaust_latency_or_probe_budget():
    rules, config = _models(_stage("source", 1), dict(name="sink", period_us=[100000, 200000], phase_us=0))
    plan = chain_probes.plan(rules, config)
    assert plan["state"] == "complete" and plan["endpoint"] == [["C1"], ["C2"]]
    trial, = plan["experiments"]
    assert trial["edge_us"] == [1, 100000] and trial["readings"][0]["read_us"] == [100000, 199999]
    assert chain_timing.latency(rules[0]["stages"], [1])["range_us"] == [0, 99999]


def test_budget_for_extra_instrumentation_preserves_completed_comparisons(monkeypatch):
    rules, config = _models(_stage("source", 1), _stage("mid", [1, 2]),
                            dict(name="sink", period_us=100, phase_us=[0, 1]))
    monkeypatch.setattr(chain_timing, "MAX_CYCLE_EVENTS", 12)
    plan = chain_probes.plan(rules, config)
    assert plan["state"] == "limited" and "instrumented" not in plan
    assert plan["endpoint"] == plan["mapped"] == [["C1", "C3"], ["C2"], ["C4"]]
    assert plan["experiments"]


def test_bounds_never_turn_incomplete_searches_into_equivalence(monkeypatch):
    rules, config = _models(_stage("source", 5), dict(name="sink", period_us=[6, 7], phase_us=4))
    monkeypatch.setattr(chain_timing, "MAX_CYCLE_EVENTS", 1)
    assert chain_probes.plan(rules, config) == dict(state="limited", experiments=[])
    assert chain_timing.latency(rules[0]["stages"], [1]) == dict(state="limited")
    monkeypatch.setattr(signal_chain, "MAX_READINGS", 1)
    with pytest.raises(ValueError, match="too many task chain comparisons"):
        signal_chain.analyze(_data())


def test_large_frontier_selects_a_complete_bounded_set_of_readings():
    many, config = _models(_stage("a", 1), dict(name="sink", period_us=9, phase_us=list(range(9))))
    plan = chain_probes.plan(many, config)
    assert plan["state"] == "complete" and len(plan["endpoint"]) == 9
    assert plan["selection"] == "refinement"
    readings = [q for p in plan["experiments"] for q in p["readings"]]
    assert 0 < len(readings) <= len(many) - 1
    _check_plan(many, plan, 30)


def test_candidate_and_arithmetic_limits_are_explicit():
    last = dict(name="sink", phase_us=0, period_us=1)
    with pytest.raises(ValueError, match="transfer ranges"):
        _models(_stage("a", 1, delay=(0, 10**10)), last)
    with pytest.raises(ValueError, match="clock choices"):
        _models(_stage("a", list(range(1, 20))), dict(last, period_us=list(range(1, 20))))

    huge, config = _models(_stage("a", chain_timing.MAX_US), dict(last, period_us=[2, 3]))
    assert chain_probes.plan(huge, config)["state"] == "limited"


@pytest.mark.parametrize("change", [
    {"name": "x"}, {"name": "response"}, {"name": "sink"}, {"extra": False}, {"period_us": True},
    {"period_us": []}, {"period_us": [5, 5]}, {"phase_us": 5}, {"phase_us": [1, -1]}, {"optional": True},
    {"transfer_us": [5, 4]}, {"transfer_us": 9}, {"transfer_us": [0, False]},
])
def test_bad_structure_rejected_before_sampling(change):
    with pytest.raises(ValueError):
        _models(dict(_stage("first", 5), **change), dict(name="sink", period_us=5, phase_us=0))
