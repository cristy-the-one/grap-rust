"""Cross-check paired counterfactual predictions against independent forward histories."""

from bisect import bisect_left
from copy import deepcopy
from itertools import product
from pathlib import Path
from random import Random

import pytest

from grap_mcp.evidence import chain_changes, chain_timing, signal_capture, signal_chain
from tests.test_chain_delivery import _task, _models, _simulate, _fifo, LAG, LATEST, LOSS


P = Path(__file__).parents[2] / "examples" / "task-chain"


def _report(*captures):
    return signal_chain.analyze(signal_capture.read(
        [P / "baseline.candump"], [P / name for name in captures], P / "cluster.dbc", P / "inbox-chain.json"))


def _cases(study):
    return {s["name"]: s for s in study["scenarios"]}


def _random_path(rng):
    stages = []
    for i in range(rng.randrange(2, 7)):
        p, d = rng.randrange(1, 7), rng.randrange(10)
        policy = rng.choice([LATEST, LAG, LOSS, _fifo(rng.randint(1, 6), "drop_oldest"),
                             _fifo(rng.randint(1, 6), "drop_newest")])
        stages.append(_task(f"t{i}", p, rng.randrange(p), delivery=policy, transfer_us=[d, d]))
    del stages[-1]["transfer_us"], stages[-1]["delivery"]
    return _models(*stages)[0][0]["stages"]


def _latencies(path):
    history = _simulate(path, [s["transfer_us"][0] for s in path[:-1]], 1500)
    sources = [tasks[-1][0] if tasks[-1] else -1 for tasks, _, _ in history]
    return [bisect_left(sources, t) - t for t in range(1100)]


def test_paired_extrema_and_evidence_windows_against_independent_queue_simulations():
    rng = Random(8008)
    for _ in range(120):
        a, b = _random_path(rng), _random_path(rng)
        old, new = _latencies(a), _latencies(b)
        delta = [y - x for x, y in zip(old, new)]
        timing = chain_changes.paired(a, b, [200000])
        assert timing["before_us"] == [min(old), max(old)]
        assert timing["after_us"] == [min(new), max(new)]
        assert timing["delta_us"] == [min(delta), max(delta)]
        examples = timing["examples"]
        onset = examples["worst"]["onset_us"]
        assert examples["worst"]["after_ticks"][-1] - onset == new[onset] == max(new)
        for label, amount in (("earlier", min(delta)), ("later", max(delta))):
            if (label == "earlier" and amount >= 0) or (label == "later" and amount <= 0):
                assert label not in examples
                continue
            witness = examples[label]
            for t, read in product(witness["edge_us"], witness["read_us"]):
                assert delta[t] == amount
                assert (old[t] + t <= read) == (amount > 0)
                assert (new[t] + t <= read) == (amount < 0)


def test_same_onset_comparison_detects_regression_even_when_deadline_and_worst_case_improve():
    report = _report("with-relay.candump", "inbox-chain-loss.candump")
    original = deepcopy(report)
    study = chain_changes.read(report, P / "what-if.json")
    assert report == original
    assert study["baseline_us"] == 184999
    assert study["shortlist"] == ["no_loss", "no_loss_render_50ms"]
    designs = _cases(study)
    fast = designs["process_10ms"]
    assert fast["worst_us"] == 174999 and fast["delta_us"] == [-100000, 0]
    assert fast["extra_ticks_per_s"] == [50, 50]
    replay = fast["cases"][0]["replay"]
    assert replay["onset_us"] == 145000 and replay["before_ticks"][-1] == 325000
    assert replay["after_ticks"] == [150000, 152000, 155000, 225000]
    mixed = designs["publish_and_render"]
    assert mixed["effect"] == "mixed" and mixed["delta_us"] == [-100000, 50000]
    assert mixed["margin_us"] == 10001
    regression = designs["publish_25ms"]["cases"][0]["examples"]["later"]
    assert regression["edge_us"] == [60001, 100000] and regression["read_us"] == [125000, 224999]
    assert regression["after_skips"] == [
        dict(stage="publish", write_us=105000, number=4, reason="lost", used_us=205000)]
    assert designs["link_1ms"]["effect"] == "unchanged"
    assert designs["no_loss"]["margin_us"] == 1
    assert designs["no_loss_render_50ms"]["worst_us"] == 84999
    assert designs["bypass_process"]["extra_ticks_per_s"] == [-50, -50]


def test_survivors_and_fixed_delays_are_preserved_and_repartitioned_under_new_clocks():
    report = _report("with-relay.candump")
    study = chain_changes.read(report, P / "what-if.json")
    designs = _cases(study)
    assert [c["chain"] for c in designs["process_10ms"]["cases"]] == ["C11", "C19"]
    assert [c["delta_us"] for c in designs["process_10ms"]["cases"]] == [[0, 0], [-100000, 0]]
    phase = designs["render_phase_15ms"]
    assert phase["worst_us"] == 214999 and phase["delta_us"] == [-10000, 90000]
    assert [(c["chain"], c["stages"][-2]["transfer_us"]) for c in phase["cases"]] == [
        (rule, interval) for rule in ("C11", "C19") for interval in ([1000, 10000], [10001, 20000])]
    assert [c["after_us"][1] for c in phase["cases"]] == [114999, 174999, 174999, 214999]
    # Even if the loss hypothesis is still uncertain, its adverse case matters.
    report["holdout"]["supported"] = ["C11"]
    report["holdout"]["scores"]["C19"]["state"] = "unresolved"
    conditional = chain_changes.read(report, P / "what-if.json")
    assert _cases(conditional)["render_phase_15ms"]["worst_us"] == 214999
    assert conditional["shortlist"] == ["no_loss_render_50ms"]


def test_missing_optional_task_is_a_no_op_and_unconfirmed_baselines_cannot_qualify():
    report = _report()
    request = dict(scenarios=dict(faster=dict(process=dict(period_us=10000))))
    comparison = chain_changes.compare(report, request)
    cases = comparison["scenarios"][0]["cases"]
    assert len(cases) == len(report["fit"]["possible"]) == 10
    for case in cases[:5]:
        assert case["absent"] == ["process"]
        assert case["delta_us"] == [0, 0] and case["extra_ticks_per_s"] == 0
    report["fit"]["supported"] = []
    assert not chain_changes.compare(report, request)["shortlist"]
    report["fit"]["possible"] = []
    assert chain_changes.compare(report, request)["state"] == "unavailable"


def test_pairing_skips_microseconds_and_handles_comparison_limits(monkeypatch):
    a = _models(_task("sample", 1), _task("render", 10**12))[0][0]["stages"]
    b = _models(_task("sample", 1), _task("render", 10**12, 123))[0][0]["stages"]
    result = chain_changes.paired(a, b, [3])
    assert result["intervals"] == 3 and result["delta_us"] == [123 - 10**12, 123]
    assert chain_changes.paired(a, b, [2]) == dict(state="limited")
    b[1]["period_us"] -= 1
    assert chain_changes.paired(a, b, [200000]) == dict(state="limited")
    report = _report("with-relay.candump")
    monkeypatch.setattr(chain_timing, "MAX_CYCLE_EVENTS", 1)
    study = chain_changes.read(report, P / "what-if.json")
    assert study["state"] == "limited" and not study["shortlist"]
    assert all("worst_us" not in s for s in study["scenarios"])


@pytest.mark.parametrize("request_data", [
    {}, {"scenarios": {}}, {"scenarios": {"bad name": {"render": {"phase_us": 0}}}},
    {"scenarios": {"x": {"render": {"period_us": True}}}},
    {"scenarios": {"x": {"render": {"period_us": 10000}}}},
    {"scenarios": {"x": {"process": {"bypass": True, "phase_us": 0}}}},
    {"scenarios": {"x": {"sample": {"bypass": True}}}},
    {"scenarios": {"x": {"render": {"transfer_us": [0, 0]}}}},
    {"scenarios": {"x": {"publish": {"transfer_us": [10, 9]}}}},
    {"scenarios": {"x": {"publish": {"delivery": [LATEST]}}}},
    {"scenarios": {"x": {"publish": {"delivery": {"kind": "fifo"}}}}},
    {"scenarios": {"x": {"unknown": {"period_us": 2}}}},
    {"scenarios": {"x": {"sample": {"optional": False}}}},
    {"scenarios": {"x": {"process": {"period_us": 1, "phase_us": 0}}}, "deadline_us": -1},
])
def test_bad_proposals_are_rejected(request_data):
    with pytest.raises(ValueError):
        chain_changes.compare(_report(), request_data)
