"""Independent enumeration of sampled controller paths, evidence and distinguishing experiments."""

from itertools import combinations, product
from functools import lru_cache
import json
from pathlib import Path
import random

import pytest

from grap_mcp.evidence import signal_capture, signal_memory as memory, signal_search, signal_ticks


P = Path(__file__).parents[2] / "examples" / "display-signals"
DBC, PROFILE = P / "display.dbc", P / "memory.json"
TRAIN, RELEASE = P / "qualify.candump", P / "release.candump"
TEST, GAP = P / "interrupted.candump", P / "missing-lux.candump"


def _read(*test, train=(TRAIN,), profile=PROFILE):
    return signal_capture.read(train, test, DBC, profile)


def _run(rule, sequence, events):
    """Scalar reference. Count observations, independently of the production state-set encoding."""
    count = 0
    on = False
    result = []
    for key in sequence:
        event = events[key]
        if event["cancel"] and rule["cancel"]:
            on, count = False, 0
        elif on:
            if rule["release_band"] is not None and event["band"] >= rule["release_band"]:
                on, count = False, 0
        elif event["band"] == 0:
            count += 1
            on = count > rule["periods"]
        elif not rule["resume"]:
            count = 0
        result.append(int(on))
    return tuple(result)


def _survivors(report):
    return [r for r in report["rules"] if r["id"] in report["fit"]["possible"]]


def test_shortest_experiment_is_frozen_and_distinguishes_all_eight_predictions():
    training = memory.analyze(_read())
    report = memory.analyze(_read(TEST))
    assert len(report["rules"]) == 78 and len(_survivors(report)) == 8
    for part in ("rules", "fit", "search"):
        assert report[part] == training[part]
    assert memory.rust(training) == memory.rust(report)
    search = report["search"]
    assert search["state"] == "shortest" and len(search["steps"]) == 15
    assert search["pairs"] == search["separated"] == 28 and search["read_ticks"] == [7, 12, 15]
    assert search["control_ticks"] == [1, 14] and not search["missing_levels"]
    events = report["recordings"]["config"]["memory"]["events"]
    word = [s["event"] for s in search["steps"]]
    signatures = set()
    for rule in _survivors(report):
        readings = _run(rule, word, events)
        assert readings == tuple(step["predicted"][rule["id"]] for step in search["steps"])
        signatures.add(tuple(readings[t - 1] for t in search["read_ticks"]))
        assert {readings[t - 1] for t in search["read_ticks"] + search["control_ticks"]} == {0, 1}
    assert len(signatures) == 8  # two binary observations could distinguish at most four
    result = report["holdout"]
    assert result["possible"] == result["supported"] == ["M64"]
    assert report["state"] == "single"
    assert result["scores"]["M64"]["matched"] == [13, 3]
    assert {key: score["failure"]["line"] for key, score in result["scores"].items() if "failure" in score} == {
        "M55": 29, "M56": 29, "M57": 29, "M58": 29, "M61": 33, "M62": 61, "M63": 33}
    bounds, = result["release_bounds"]
    assert bounds["strict"] == dict(run="H1/1", tick=15, lines=[59], before=57, after=61, value="65.0")
    assert bounds["inclusive"] == dict(run="H1/1", tick=16, lines=[63], before=61, after=65, value="100.0")
    assert [result["observations"][t - 1][0]["observed"] for t in search["read_ticks"]] == [1, 0, 1]


def test_missing_frame_reopens_release_choice_without_rewriting_training():
    gap = memory.analyze(_read(GAP))
    assert gap["state"] == "ambiguous"
    assert gap["holdout"]["possible"] == ["M62", "M64"]
    assert gap["holdout"]["scores"]["M64"]["unknown"] == 1
    assert gap["holdout"]["observations"][-1] == []
    assert gap["schedules"][-1]["ticks"][14]["events"] == ["b0", "b1", "b2"]
    bound, = gap["holdout"]["release_bounds"]
    assert bound["strict"] == {"value": "50"}
    # The next bright sample still bounds release. The earlier override must not supply a tighter bound.
    assert (bound["inclusive"]["tick"], bound["inclusive"]["value"]) == (16, "100.0")


def test_fifteen_tick_minimum_with_an_independent_search_including_already_separated_models():
    # Keep all eight counters and the 28 pairs of identical output histories.
    # Merge only exact duplicates at the same depth. Explore all six input combinations.
    variants = list(product([False, True], (1, 2), [False, True]))
    pairs = list(combinations(range(8), 2))
    events = list(product(range(3), (False, True)))

    def step(count, model, event):
        remember, release, cancel = model
        brightness, override = event
        if cancel and override:
            return 0
        if count == 6:
            return 6 if brightness < release else 0
        if not brightness:
            return count + 1
        return count if remember else 0

    @lru_cache(None)
    def update(counts, event):
        after = tuple(step(s, model, event) for s, model in zip(counts, variants))
        tied = sum(1 << k for k, (i, j) in enumerate(pairs) if (after[i] == 6) == (after[j] == 6))
        return after, tied

    layer = {((0,) * 8, (1 << 28) - 1)}
    for depth in range(1, 16):
        layer = {(after, left & tied) for counts, left in layer for event in events
                 for after, tied in [update(counts, event)]}
        assert any(tied == 0 for _, tied in layer) == (depth == 15)


def test_distinguishing_and_control_readings_suffice_for_every_synthetic_controller(tmp_path):
    profile = memory.analyze(_read())
    search = profile["search"]
    # Keep exactly the planned inputs and the chosen subset of outputs.
    lines = TEST.read_text().splitlines()[:61]
    for rule in _survivors(profile):
        path = tmp_path / "probe.candump"
        for controls in (False, True):
            reads = search["read_ticks"] + (search["control_ticks"] if controls else [])
            rows = [lines[0]]
            for step in search["steps"]:
                i = 1 + 4 * (step["tick"] - 1)
                rows.extend(lines[i:i + 3])
                if step["tick"] in reads:
                    value = "04" if step["predicted"][rule["id"]] else "00"
                    rows.append(lines[i + 3][:-2] + value)
            path.write_text("\n".join(rows))
            report = memory.analyze(_read(path))
            assert report["holdout"]["possible"] == [rule["id"]]
            sparse = not controls and rule["id"] in {"M56", "M63"}
            assert report["state"] == ("insufficient" if sparse else "single")


def test_seven_ticks_is_minimal_for_interruption_even_including_cancellation():
    report = memory.analyze(_read(TEST, train=(TRAIN, RELEASE)))
    assert report["fit"]["possible"] == ["M58", "M64"]
    rules = _survivors(report)
    events = report["recordings"]["config"]["memory"]["events"]
    steps = report["search"]["steps"]
    assert len(steps) == 7 and report["search"]["read_ticks"] == [7]
    assert steps[-1]["predicted"] == {"M58": 0, "M64": 1}
    assert report["search"]["missing_levels"] == [dict(rule="M58", level=1)]
    # Every shorter word is a prefix of one of these words. Compare the entire output histories.
    for seq in product(events, repeat=6):
        assert _run(rules[0], seq, events) == _run(rules[1], seq, events)


def test_state_set_replay_matches_exhaustive_missing_input_completions():
    rng = random.Random(5274)
    clock = _read()["config"]["memory"]
    events = clock["events"]
    for _ in range(60):
        ticks = []
        for i in range(rng.randrange(1, 9)):
            options = rng.sample(list(events), rng.choice([1, 1, 2]))
            response = rng.choice([None, 0, 0, 1])
            rows = [] if response is None else [dict(line=i + 1, observed=response)]
            ticks.append(dict(events=options, responses=rows))
        paths = list(product(*(t["events"] for t in ticks)))
        for rule in memory._rules(clock):
            score = memory._score(rule, events, [dict(id="run", ticks=ticks)])
            all_outputs = {_run(rule, word, events) for word in paths}
            consistent = all_outputs
            hits, unknown = [0, 0], 0
            for i, t in enumerate(ticks):
                if not t["responses"]:
                    continue
                actual = t["responses"][0]["observed"]
                consistent = {history for history in consistent if history[i] == actual}
                if not consistent:
                    assert score["state"] == "refuted"
                    assert score["failure"]["tick"] == i + 1
                    assert score["failure"]["conditional"] == any(row[i] == actual for row in all_outputs)
                    break
                if all(row[i] == actual for row in all_outputs):
                    hits[actual] += 1
                else:
                    unknown += 1
            else:
                assert score["state"] == ("supported" if all(hits) else "unresolved")
            assert score["matched"] == hits and score["unknown"] == unknown


def test_a_latch_cannot_choose_fresh_input_histories_to_explain_each_output():
    events = _read()["config"]["memory"]["events"]
    rule = dict(periods=0, release_band=None, resume=False, cancel=False)
    ticks = [dict(events=["b0", "b2"], responses=[dict(observed=bit)]) for bit in (1, 0)]
    score = memory._score(rule, events, [dict(id="T", ticks=ticks)])
    assert score["state"] == "refuted" and score["failure"]["conditional"]
    assert score["unknown"] == 1 and score["matched"] == [0, 0]
    # Two independent reset-delimited runs can have different hidden inputs.
    split = memory._score(rule, events, [dict(id=str(i), ticks=[t]) for i, t in enumerate(ticks)])
    assert split["state"] == "unresolved" and split["unknown"] == 2


def test_contradictory_observations_in_one_period_and_no_support_before_first_tick(tmp_path):
    path = tmp_path / "conflict.candump"
    path.write_text("(1.0) can0 700#\n(1.005) can0 320#04\n(1.010) can0 320#00\n(1.011) can0 320#04\n")
    report = memory.analyze(_read(train=[path]))
    assert report["state"] == "refuted" and report["schedules"][0]["skipped"] == [2]
    assert report["fit"]["scores"]["M1"]["failure"]["conditional"]
    assert report["search"]["state"] == "unneeded" and "rust_checks" not in report["fit"]
    path.write_text("(1.0) can0 700#\n(1.005) can0 320#04\n")
    report = memory.analyze(_read(train=[path]))
    assert report["state"] == "insufficient" and report["search"]["state"] == "too_many"
    assert not report["schedules"][0]["ticks"]


def test_sparse_observations_allow_only_known_prefixes_in_rust_replay(tmp_path):
    path = tmp_path / "sparse.candump"
    # Drop one output. All unobserved ticks still advance the pending counter.
    path.write_text("\n".join(l for l in TRAIN.read_text().splitlines() if not l.startswith("(400.127")))
    report = memory.analyze(_read(train=[path]))
    assert report["fit"]["rust_checks"] == 6 and len(report["fit"]["possible"]) == 8
    assert '("b0", 110000, None, false)' in memory.rust(report)
    prior = dict(state="unresolved")
    score = memory._score(_survivors(report)[0], report["recordings"]["config"]["memory"]["events"],
                          report["schedules"], prior)
    assert score["matched"] == [5, 1] and score["state"] == "unresolved"
    assert list(memory._training([dict(ticks=[dict(events=["b0", "b1"])])])) == []


def test_budget_does_not_claim_minimality_or_a_negative_result(monkeypatch):
    data = _read()
    monkeypatch.setattr(signal_search, "MAX_NODES", 3)
    report = memory.analyze(data)
    assert report["search"]["state"] == "limited"
    monkeypatch.setattr(memory, "MAX_CHECKS", 12)
    with pytest.raises(ValueError, match="too many memory"):
        memory.analyze(data)
    monkeypatch.setattr(signal_ticks, "MAX_TICKS", 2)
    with pytest.raises(ValueError, match="controller ticks"):
        memory.analyze(data)


def test_shortest_search_matches_all_short_input_words_for_small_controllers():
    clock = _read()["config"]["memory"]
    events = clock["events"]
    # Small enough to enumerate all words and all output columns independently.
    rules = [dict(rule, rank=i, id=f"M{i}") for i, rule in enumerate(memory._rules(clock), 1)]
    for subset in ([0, 1, 2], [6, 8, 10], [0, 6, 12], [6, 7, 8, 9], [10, 11, 16, 17]):
        group = [rules[i] for i in subset]
        result = signal_search.shortest(group, clock, memory.controller)
        assert result["state"] == "shortest"
        word = [s["event"] for s in result["steps"]]
        for shorter in product(events, repeat=len(word) - 1):
            assert len({_run(r, shorter, events) for r in group}) < len(group)
        outputs = [_run(r, word, events) for r in group]
        for subset_of_ticks in combinations(range(len(word)), len(result["read_ticks"]) - 1):
            assert len({tuple(o[t] for t in subset_of_ticks) for o in outputs}) < len(group)


def _profile(tmp_path, change):
    profile = json.loads(PROFILE.read_bytes())
    change(profile)
    dest = tmp_path / "settings.json"
    dest.write_text(json.dumps(profile))
    return dest


@pytest.mark.parametrize("change, message", [
    ({"period_us": 0}, "period_us"), ({"period_us": True}, "period_us"),
    ({"phase_us": 100000}, "phase_us"), ({"phase_us": -1}, "phase_us"),
    ({"trigger": "not_an_input"}, "trigger alias"), ({"extra": 0}, "memory needs"),
    ({"max_qualify_us": 5}, "whole number"), ({"max_qualify_us": 6500000}, "max_qualify_us"),
    ({"release_values": [60, 60]}, "distinct"), ({"release_values": [49]}, "outside"),
    ({"release_values": [50]}, "outside"), ({"release_values": [50.5]}, "representable"),
    ({"release_values": [10000]}, "representable"), ({"release_values": [True]}, "finite"),
    ({"release_values": [60, 70, 80, 90, 100]}, "up to"),
])
def test_bad_memory_settings_rejected(tmp_path, change, message):
    profile = _profile(tmp_path, lambda p: p["memory"].update(change))
    with pytest.raises(ValueError, match=message):
        _read(profile=profile)


def test_memory_and_delay_profiles_are_disjoint(tmp_path):
    profile = _profile(tmp_path, lambda p: p.update(delay_us=[0, 1000]))
    with pytest.raises(ValueError, match="either delay_us or memory"):
        _read(profile=profile)


def test_falling_release_thresholds_and_one_input_with_partial_brackets(tmp_path):
    def setting(profile):
        profile["inputs"].pop("override")
        profile["inputs"]["dark"].update(op="ge", value=100)
        profile["memory"].update(max_qualify_us=0, release_values=[30, 50])

    profile = _profile(tmp_path, setting)
    path = tmp_path / "up.candump"
    # ON at 100 lx, remains ON between 65 and 75 lx, clears at 40 lx.
    path.write_text("(1.0) can0 700#\n(1.010) can0 201#800C\n(1.015) can0 320#04\n"
                    "(1.100) can0 201#2008\n(1.115) can0 320#04\n(1.120) can0 201#6009\n"
                    "(1.210) can0 201#0005\n(1.211) can0 320#00\n")
    report = memory.analyze(_read(train=[path], profile=profile))
    assert report["state"] == "single"
    assert _survivors(report)[0]["release_band"] == 2
    assert report["recordings"]["config"]["memory"]["release_values"] == ["50", "30"]
    bound, = report["fit"]["release_bounds"]
    assert bound["strict"]["value"] == "75.0" and bound["strict"]["lines"] == [4, 6]
    assert bound["inclusive"]["value"] == "40.0" and not bound["rising"]
    assert report["schedules"][0]["ticks"][1]["events"] == ["b1"]


def test_threshold_crossing_keeps_only_possible_bands_and_breaks_on_missing_values(tmp_path):
    profile = _profile(tmp_path, lambda p: p["memory"].update(release_values=[80, 120]))
    data = _read(profile=profile)
    config, run = data["config"], data["runs"][0]
    rows = run["samples"]["dark"]
    rows[0].update(value="70", level=0)
    rows[1].update(value="90", level=0)
    first = signal_ticks._tick(run, config, 60000, [80, 120])
    assert first["events"] == ["b1", "b2"]
    assert first["inputs"]["dark"] == [3, 7]
    rows[1].update(value=None, level=None)
    unknown = signal_ticks._tick(run, config, 60000, [80, 120])
    assert unknown["events"] == ["b0", "b1", "b2", "b3"]


def test_latch_survives_loss_but_never_leaks_between_resets(tmp_path):
    def setting(profile):
        profile["inputs"].pop("dark")
        profile["memory"].update(trigger="override", max_qualify_us=0, release_values=[])

    path = tmp_path / "latch.candump"
    path.write_text("(1.0) can0 700#\n(1.01) can0 215#00\n(1.013) can0 320#04\n"
                    "(1.11) can0 215#80\n(1.114) can0 320#04\n(2.0) can0 700#\n"
                    "(2.01) can0 215#80\n(2.021) can0 320#00\n")
    report = memory.analyze(_read(train=[path], profile=_profile(tmp_path, setting)))
    assert report["state"] == "single" and _survivors(report)[0]["release_band"] is None
    assert [len(r["ticks"]) for r in report["schedules"]] == [2, 1]


def test_shortest_search_ends_at_u64_horizon():
    config = _read()["config"]["memory"]
    config.update(period_us=2**64 - 1, phase_us=1)
    rules = [dict(periods=0, cancel=False, rank=i, id=f"M{i}", resume=False, release_band=band)
             for i, band in enumerate((1, None), 1)]
    result = signal_search.shortest(rules, config, memory.controller)
    assert result["state"] == "partial" and result["steps"] == []
