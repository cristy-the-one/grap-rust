"""Independent finite clock oracles, bounds and cross-recording consistency."""

from itertools import product
import json
from pathlib import Path
import random

import pytest

from grap_mcp.evidence import clock_probe, clock_replay, signal_capture, signal_clock, signal_memory, signal_ticks
from grap_mcp.evidence.state_product import MAX_US


P = Path(__file__).parents[2] / "examples" / "display-signals"
TRAIN, TEST = P / "clock-baseline.candump", P / "clock-probe.candump"


def _example(*held, cap=50):
    data = signal_capture.read([TRAIN], held, P / "display.dbc", P / "clock.json")
    data["config"]["clock"]["max_jitter_us"] = cap
    return data


def test_shared_profile_reader_preserves_fixed_clock_v1_order():
    data = signal_capture.read([P / "qualify.candump"], [], P / "display.dbc", P / "memory.json")
    assert list(data["config"]["memory"]) == [
        "period_us", "phase_us", "trigger", "cancel", "max_qualify_us", "release_values", "events"]


def _rows(samples):
    return [dict(us=at, line=i, value=str(bit) if bit is not None else None, level=bit)
            for i, (at, bit) in enumerate(samples, 1)]


def _small(inputs, outputs, periods=(3, 7), jitter=1, limit=1):
    events = {f"b{i}": dict(band=i, cancel=False, values={"x": str(1 - i)}) for i in range(2)}
    clock = dict(trigger="x", cancel=None, period_us=list(periods), max_jitter_us=jitter, release_values=[],
                 max_qualify_periods=limit, events=events)
    config = dict(clock=clock, inputs=["x"], signals=dict(x=dict(max_gap_us=3, op="eq", value="1")))
    run = dict(id="T1/1", split="train", samples=dict(x=_rows(inputs), response=_rows(outputs)))
    return dict(config=config, runs=[run])


def _possible(inputs, at):
    """Independent two-level reconstruction using only nearest observations."""
    left = [r for r in inputs if r["us"] <= at]
    right = [r for r in inputs if r["us"] >= at]
    if left and right:
        a, b = left[-1], right[0]
        if a["level"] is not None and a["level"] == b["level"] and b["us"] - a["us"] <= 3:
            return [a["level"]]
    return [0, 1]


def _simulate(times, bits, rule, rows):
    count = 0
    on = False
    states = []
    for bit in bits:
        if bit:
            count += 1
            if count > rule["periods"]:
                on = True
        elif on:
            if rule["release_band"] is not None:
                count, on = 0, False
        elif not rule["resume"]:
            count = 0
        states.append(int(on))
    return tuple(([0] + states)[sum(t <= row["us"] for t in times)] for row in rows)


def _brute(data, rules, jitter):
    """Enumerate each phase, each individual execution time and each missing input completion."""
    clock = data["config"]["clock"]
    samples = data["runs"][0]["samples"]
    outputs = samples["response"]
    reached = tuple(r["level"] for r in outputs)
    end = outputs[-1]["us"]
    result = {}
    low, high = clock["period_us"]
    for period in range(low, high + 1):
        for phase in range(period):
            windows = [range(max(0, n - jitter), n + jitter + 1)
                       for n in range(phase, end + jitter + 1, period)]
            histories = {rule["id"]: set() for rule in rules}
            for times in product(*windows):
                times = [t for t in times if t <= end]
                for bits in product(*(_possible(samples["x"], t) for t in times)):
                    for rule in rules:
                        histories[rule["id"]].add(_simulate(times, bits, rule, outputs))
            for key, paths in histories.items():
                if reached not in paths:
                    continue
                forced = {bit for i, bit in enumerate(reached)
                          if outputs[i]["us"] >= phase + jitter
                          and not any(w.start <= outputs[i]["us"] < w.stop - 1 for w in windows)
                          and all(path[i] == bit for path in paths)}
                result[period, phase, key] = len(forced) == 2
    return result


def _expand(result):
    pairs = {}
    for band in result["bands"]:
        a, b = band["phase_us"]
        assert 0 <= a <= b < band["period_us"]
        for phase in range(a, b + 1):
            key = band["period_us"], phase, band["rule"]
            assert key not in pairs
            pairs[key] = band["supported"]
    assert len(pairs) == result["possible"] and sum(pairs.values()) == result["supported"]
    return pairs


def test_all_integer_parameters_match_independent_timing_and_input_enumeration():
    rng = random.Random(16011)
    for i in range(40):
        inputs = [(t, rng.choice([None, 0, 1])) for t in sorted(rng.sample(range(10), 6))]
        outputs = [(t, rng.randrange(2)) for t in sorted(rng.sample(range(9), rng.randrange(1, 6)))]
        data = _small(inputs, outputs, jitter=i % 2, limit=i % 3)
        report = signal_clock.analyze(data)
        expected = [_brute(data, report["rules"], j) for j in range(1 + i % 2)]
        fit = report["fit"]
        assert _expand(fit["envelope"]) == expected[-1]
        minimum = next((j for j, states in enumerate(expected) if states), None)
        assert fit["minimum_us"] == minimum
        if minimum is not None:
            assert _expand(fit.get("tight", fit["envelope"])) == expected[minimum]


def test_one_tick_cannot_read_the_future_and_apply_the_result_in_the_past():
    data = _small([(0, 0), (2, 0), (3, 1)], [(1, 0), (2, 1)], periods=(5, 5), jitter=1)
    report = signal_clock.analyze(data)
    assert report["fit"]["envelope"]["edge_clocks"] == 3
    assert report["state"] == "refuted"
    assert "example" not in report["fit"]


def test_failed_cap_cannot_certify_a_larger_gap_if_neighboring_ticks_could_work():
    edges = [dict(run="A", low_us=20, high_us=20), dict(run="B", low_us=100, high_us=100)]
    # At J=10 a 100 us task with phase 10 can explain both times on separate ticks.
    # The observed gap alone cannot imply J >= 40.
    assert signal_clock._bound(edges, 100, 3) is None


def test_common_phase_cannot_be_retuned_for_the_second_capture():
    first = _small([(0, 1), (3, 1)], [(1, 0), (2, 1)], periods=(5, 5), jitter=0, limit=0)
    second = _small([(0, 1), (3, 1)], [(2, 0), (3, 1)], periods=(5, 5), jitter=0, limit=0)
    assert signal_clock.analyze(first)["fit"]["example"]["phase_us"] == 2
    assert signal_clock.analyze(second)["fit"]["example"]["phase_us"] == 3
    first["runs"].append(dict(second["runs"][0], id="H1/1", split="holdout"))
    report = signal_clock.analyze(first)
    assert report["state"] == "refuted" and report["holdout"]["minimum_us"] is None


def test_unknown_histories_remain_uncertain_and_replay_backtracks_from_later_responses():
    # A latch observed on at tick two may need the earlier unknown input.
    data = _small([], [(3, 1), (6, 1)], periods=(3, 3), jitter=0)
    report = signal_clock.analyze(data)
    assert report["state"] == "insufficient" and report["fit"]["envelope"]["possible"]
    capture = clock_replay.prepare(data["runs"][0], data["config"])
    schedule = clock_replay.windows(capture, 3, 0, 0, signal_clock.Budget())
    rule = next(r for r in report["rules"] if r["resume"] and r["release_band"] is None)
    proof = clock_replay.witness(capture, schedule, rule, data["config"])
    assert [t["event"] for t in proof["ticks"][:2]] == ["b0", "b0"]
    assert proof["forced_levels"] == []
    assert proof["ticks"][1]["lines"] == [1]


def test_aliases_edge_sieve_joint_minimum_and_cap_are_distinct():
    report = signal_clock.analyze(_example(TEST))
    fit, final = report["fit"], report["holdout"]
    assert fit == signal_clock.analyze(_example())["fit"]
    assert fit["minimum_us"] == 0
    assert set(_expand(fit["tight"])) == {(50000, 10000, "M7"), (50000, 10000, "M9"),
                                         (100000, 10000, "M3"), (100000, 10000, "M5")}
    assert fit["envelope"]["possible"] == 30604
    assert final["minimum_us"] == 37
    assert final["bound"]["gap_us"] == 74 and final["bound"]["minimum_us"] == 37
    assert final["bound"]["early"]["high_us"] == 109963
    assert final["bound"]["late"]["low_us"] == 110037
    assert _expand(final["tight"]) == {(100000, 10000, "M5"): True}
    assert final["envelope"]["possible"] == final["envelope"]["supported"] == 729
    assert set(_expand(final["envelope"])) == {
        (100000 + b - a, 10000 + 2 * a - b, "M5") for a, b in product(range(-13, 14), repeat=2)}
    assert report["state"] == "ambiguous"
    assert [[t["offset_us"] for t in run["ticks"]] for run in final["example"]["runs"]] == [
        [0, 0, 0], [0, -37, -37], [0, 37, 37], [0, 0, 0, 0]]
    assert signal_clock.analyze(_example(TEST, cap=36))["state"] == "refuted"
    exact = signal_clock.analyze(_example(TEST, cap=37))
    assert exact["state"] == "single" and "tight" not in exact["holdout"]


def test_probe_covers_every_surviving_phase_and_ignores_off_sequence_measurements():
    data = _example(TEST)
    report = signal_clock.analyze(data)
    fit = report["fit"]
    probe = fit["probe"]
    assert probe["read_us"] == [110100, 159899]
    assert [row["event"] for row in probe["steps"]] == ["b0", "b1", "b0"]
    assert [item["output"] for item in probe["predictions"]] == [0, 1]
    assert [(r["run"], r["line"], r["observed"]) for r in report["holdout"]["observations"]] == [
        ("H1/1", 10, 1), ("H1/2", 27, 1)]
    rules = {r["id"]: r for r in report["rules"]}
    for (period, phase, key) in _expand(fit["envelope"]):
        events = []
        for tick in range(phase, probe["read_us"][0] + 51, period):
            event, = [s["event"] for s in probe["steps"]
                      if s["low_us"] <= tick - 50 and s["high_us"] >= tick + 50]
            events.append(event)
        assert tick + 50 <= probe["read_us"][0] and tick + period - 50 > probe["read_us"][1]
        prediction = _simulate(list(range(len(events))), [int(e == "b0") for e in events],
                               rules[key], [{"us": 10}])
        assert prediction == (int(period > 80000),)
    # Gaps inside the stimulus can invalidate the trial even when the response happens to match.
    data["config"]["signals"]["dark"]["max_gap_us"] = 1
    test = [clock_replay.prepare(r, data["config"]) for r in data["runs"][1:]]
    assert clock_probe.observations(probe, test) == []


@pytest.mark.parametrize("change, message", [
    ({"period_us": 4}, "period_us"), ({"period_us": [0, 5]}, "minimum"),
    ({"period_us": [3, 2]}, "maximum"), ({"period_us": [True, 5]}, "minimum"),
    ({"max_jitter_us": -1}, "jitter"), ({"max_jitter_us": 20000}, "jitter"),
    ({"max_qualify_periods": 65}, "qualify"), ({"phase_us": 0}, "clock needs"),
])
def test_bad_profiles(tmp_path, change, message):
    data = json.loads((P / "clock.json").read_bytes())
    data["clock"].update(change)
    profile = tmp_path / "clock.json"
    profile.write_text(json.dumps(data))
    with pytest.raises(ValueError, match=message):
        signal_capture.read([TRAIN], [], P / "display.dbc", profile)


def test_large_phase_range_is_not_enumerated_and_budgets_are_hard_errors(monkeypatch):
    data = _small([(0, 0)], [(0, 0)], periods=(MAX_US, MAX_US), jitter=0, limit=0)
    result = signal_clock.analyze(data)
    assert result["fit"]["envelope"]["possible"] == 2 * MAX_US
    assert result["fit"]["envelope"]["cells"] <= 3
    with monkeypatch.context() as m:
        m.setattr(signal_clock, "MAX_WORK", 1)
        with pytest.raises(ValueError, match="budget"):
            signal_clock.analyze(data)
    with monkeypatch.context() as m:
        m.setattr(signal_clock, "MAX_BANDS", 1)
        with pytest.raises(ValueError, match="bands"):
            signal_clock.analyze(data)
    long_run = _small([], [(MAX_US, 0)])
    with pytest.raises(ValueError, match="clock ticks"):
        signal_clock.analyze(long_run)
