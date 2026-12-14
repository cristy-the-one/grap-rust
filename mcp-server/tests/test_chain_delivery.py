"""Cross-check communication inference with actual inboxes and independently scheduled writes."""

from bisect import bisect_left
from collections import defaultdict, deque
from itertools import product
from math import lcm
from random import Random

import pytest

from grap_mcp.evidence import chain_delivery, chain_probes, chain_timing


LATEST = {"kind": "latest"}
LAG = {"kind": "lag", "writes": 1}
LOSS = {"kind": "loss", "every": 3, "offset": 1}


def _fifo(capacity, overflow):
    return dict(kind="fifo", capacity=capacity, overflow=overflow)


def _models(*stages):
    config, _ = chain_timing.settings(dict(stages=list(stages)), ["x"])
    return chain_timing.candidates(config), dict(chain=config)


def _task(name, period, phase=0, **extra):
    return dict(name=name, period_us=period, phase_us=phase, **extra)


def _simulate(stages, delays, stop):
    """Write the full path to each inbox. All receivers poll after coincident arrivals."""
    arrivals = defaultdict(dict)
    buffers = [deque() for _ in delays]
    output = [()] * len(stages)
    dropped = [0] * len(delays)
    for t in range(stop):
        for i, stage in enumerate(stages):
            if i:
                policy = stages[i - 1].get("delivery", LATEST)
                inbox = buffers[i - 1]
                if i in arrivals[t]:
                    number, entry = arrivals[t][i]
                    if policy["kind"] == "loss" and number % policy["every"] == policy["offset"]:
                        dropped[i - 1] += 1
                    elif policy["kind"] == "fifo" and len(inbox) == policy["capacity"]:
                        dropped[i - 1] += 1
                        if policy["overflow"] == "drop_oldest":
                            inbox.popleft()
                            inbox.append(entry)
                    else:
                        inbox.append(entry)
            if t % stage["period_us"] != stage["phase_us"]:
                continue
            if i == 0:
                output[i] = (t,)
            elif policy["kind"] == "fifo":
                source = inbox.popleft() if inbox else output[i][:-1]
                output[i] = (*source, t) if source else ()
            else:
                lag = policy.get("writes", 0)
                source = inbox[-1 - lag] if len(inbox) > lag else ()
                output[i] = (*source, t) if source else ()
            if i < len(delays):
                arrivals[t + delays[i]][i + 1] = (t // stage["period_us"], output[i])
        yield tuple(output), tuple(dropped), tuple(map(len, buffers))


def test_every_policy_matches_real_queues_and_both_ends_of_delay_classes():
    policies = [LATEST, LAG, LOSS, _fifo(1, "drop_newest"), _fifo(3, "drop_oldest"), _fifo(3, "drop_newest")]
    for p, q in [(2, 5), (5, 2), (3, 3), (6, 8), (1, 10)]:
        models, _ = _models(_task("a", p, p - 1, delivery=policies, transfer_us=[0, 9]),
                            _task("b", q, q // 2))
        for model in models:
            left, right = stages = model["stages"]
            for delay in range(left["transfer_us"][0], left["transfer_us"][1] + 1):
                for t, (rows, dropped, pending) in enumerate(_simulate(stages, [delay], 120)):
                    ticks = chain_timing.ancestry(stages, 1, t)
                    assert (tuple(ticks) if ticks[0] >= 0 else ()) == rows[-1]
                    if ticks[0] >= 0 and ticks[-1] == t:
                        inbox = chain_delivery.snapshot(left, right, t)
                        assert inbox["write_us"] == rows[-1][0]
                        assert inbox["dropped"] == dropped[0]
                        if left["delivery"]["kind"] == "fifo":
                            assert inbox["pending"] == pending[0]


def test_mixed_inboxes_match_forward_histories_and_all_step_latencies():
    rng = Random(301)
    policies = [LATEST, LAG, LOSS, dict(kind="loss", every=2, offset=0),
                _fifo(1, "drop_newest"), _fifo(4, "drop_oldest"), _fifo(3, "drop_newest")]
    for _ in range(125):
        periods = rng.choices(range(1, 7), k=rng.randrange(2, 7))
        delays = rng.choices(range(10), k=len(periods) - 1)
        route = [_task(f"t{i}", p, rng.randrange(p), delivery=rng.choice(policies), transfer_us=[d, d])
                 for i, (p, d) in enumerate(zip(periods, delays))]
        models, _ = _models(*route, _task("sink", periods[-1], rng.randrange(periods[-1])))
        stages = models[0]["stages"]
        cycle = lcm(*(s["period_us"] * s.get("delivery", {}).get("every", 1) for s in route), periods[-1])
        horizon = 350 + cycle * 2
        sources = []
        for t, (rows, _, _) in enumerate(_simulate(stages, delays, horizon + max(250, cycle))):
            ticks = chain_timing.ancestry(stages, len(stages) - 1, t)
            assert (tuple(ticks) if ticks[0] >= 0 else ()) == rows[-1]
            sources.append(rows[-1][0] if rows[-1] else -1)
        elapsed = []
        for onset in range(horizon):
            at = bisect_left(sources, onset)
            assert at < len(sources) and at == chain_timing.propagate(stages, onset)[-1]
            elapsed.append(at - onset)
        timing = chain_timing.latency(stages, [200000])
        assert timing["range_us"] == [min(elapsed), max(elapsed)]
        assert elapsed[timing["best_onset_us"]] == min(elapsed)
        assert elapsed[timing["worst_onset_us"]] == max(elapsed)
        assert timing["cycle_us"] == cycle
        steady = timing.get("steady_from_us", bisect_left(sources, 0))
        assert all(sources[t + cycle] == sources[t] + cycle for t in range(steady, horizon))
        for key in ("best_path", "worst_path"):
            for hop in timing[key][1:]:
                assert hop["wait_us"][0] >= 0
                assert hop["span_us"] == hop.get("refresh_us", 0) + hop["transfer_us"][1] + hop["wait_us"][0]


def test_reset_and_periodic_comparisons_against_real_queue_signatures():
    policies = [LATEST, LAG, LOSS, _fifo(1, "drop_newest"), _fifo(2, "drop_oldest"), _fifo(3, "drop_newest")]
    for p, q in [(1, 4), (6, 8), (3, 3), (6, 3)]:
        rules, config = _models(_task("a", p, p - 1, delivery=policies, transfer_us=[0, 3]),
                                _task("b", q, 1, delivery=[LATEST, _fifo(2, "drop_oldest")], tap={}),
                                _task("c", 9, 0))
        plan = chain_probes.plan(rules, config)
        assert plan["state"] == "complete"
        endpoints, paired, answers = defaultdict(list), defaultdict(list), defaultdict(list)
        for rule in rules:
            path = rule["stages"]
            trace = [row for row, _, _ in _simulate(path, [s["transfer_us"][1] for s in path[:-1]], 800)]
            endpoint = tuple(t[-1][:1] for t in trace)
            endpoints[endpoint].append(rule["id"])
            paired[endpoint, tuple(t[1][:1] for t in trace)].append(rule["id"])
            bits = []
            for trial in plan["experiments"]:
                for reading in trial["readings"]:
                    bit = reading["predicted"][rule["id"]]
                    bits.append(bit)
                    for onset, read in product(trial["edge_us"], reading["read_us"]):
                        ticks = trace[read][{"b": 1, "response": 2}[reading["channel"]]]
                        assert (ticks[0] if ticks else None) == reading["sources"][rule["id"]]
                        assert int(bool(ticks) and ticks[0] >= onset) == bit
            answers[tuple(bits)].append(rule["id"])
        assert plan["endpoint"] == list(endpoints.values())
        assert plan["mapped"] == list(paired.values()) == list(answers.values())


def test_packet_loss_can_be_invisible_and_fifo_overflow_can_never_occur():
    # The receiver polls at even message numbers. Missing odd writes has no effect.
    rules, config = _models(_task("a", 5, delivery=[LATEST, dict(kind="loss", every=2, offset=1)]),
                            _task("b", 10))
    plan = chain_probes.plan(rules, config)
    assert plan["endpoint"] == [["C1", "C2"]] and not plan["experiments"]
    rules, config = _models(_task("a", 5, delivery=[LATEST, _fifo(2, "drop_oldest"), _fifo(2, "drop_newest")]),
                            _task("b", 3))
    plan = chain_probes.plan(rules, config)
    assert plan["endpoint"] == [["C1", "C2", "C3"]] and not plan["experiments"]


def test_large_timestamps_and_deep_queue_do_not_require_simulation():
    depth = 1_000_000_000
    rules, config = _models(_task("a", 1, delivery=[_fifo(depth, "drop_newest"), LATEST]), _task("b", 2))
    path = rules[0]["stages"]
    at = 10**18
    assert chain_timing.ancestry(path, 1, at) == [at - 2 * depth + 1, at]
    assert chain_timing.propagate(path, at) == [at, at + 2 * depth]
    assert chain_timing.latency(path, [200000]) == {"state": "limited"}
    assert chain_probes.plan(rules, config) == {"state": "limited", "experiments": []}


@pytest.mark.parametrize("delivery", [
    None, "latest", [], {}, [LATEST, LATEST], {"kind": "latest", "writes": 1},
    {"kind": "lag", "writes": False}, {"kind": "lag", "writes": 0},
    {"kind": "loss", "every": 1, "offset": 0}, {"kind": "loss", "every": 2, "offset": 2},
    _fifo(0, "drop_oldest"), _fifo(True, "drop_oldest"), _fifo(2, "random"),
])
def test_delivery_validation(delivery):
    with pytest.raises(ValueError):
        _models(_task("a", 2, delivery=delivery), _task("b", 5))


def test_final_task_has_no_inbox_policy_and_candidate_count_includes_policies():
    with pytest.raises(ValueError, match="final stage"):
        _models(_task("a", 2), _task("b", 5, delivery=LATEST))
    with pytest.raises(ValueError, match="delivery options"):
        _models(_task("a", 100, list(range(100)), delivery=[LATEST, LAG, LOSS]), _task("b", 5))
