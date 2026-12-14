"""Cross-check scheduling with an independent, one-microsecond-at-a-time machine."""

from bisect import bisect_left
from collections import defaultdict, deque
from random import Random

import pytest

from grap_mcp.evidence import chain_resources, chain_schedule
from tests.test_chain_delivery import _fifo, _models, _task, LAG, LATEST, LOSS


def _direct(stages, streams, stop):
    """Run each machine for individual ticks. Use actual queues and explicit arrival events."""
    waiting, busy, arrivals = defaultdict(list), {}, defaultdict(list)
    frames = {s.stage: s for s in streams if s.frame}
    inboxes = [deque() for _ in stages]
    current = [-1] * len(stages)
    worst, samples = defaultdict(int), []
    output = -1

    def submit(s, at, source, write):
        waiting[s.resource].append(dict(s=s, release=at, write=write, source=source, left=s.cost))

    for now in range(stop):
        for i, source in arrivals.pop(now, ()):
            q = inboxes[i + 1]
            policy = stages[i]["delivery"]
            if policy["kind"] == "fifo" and len(q) == policy["capacity"]:
                if policy["overflow"] == "drop_newest":
                    continue
                q.popleft()
            q.append(source)
        for s in streams:
            if s.frame or now % s.period != s.phase:
                continue
            i = s.stage
            source = -1
            if i == 0:
                source = now
            elif i is not None:
                q = inboxes[i]
                policy = stages[i - 1]["delivery"]
                if policy["kind"] == "fifo":
                    if q:
                        current[i] = q.popleft()
                elif len(q) > policy.get("writes", 0):
                    current[i] = q[-1 - policy.get("writes", 0)]
                source = current[i]
            submit(s, now, source, now)
        samples.append(output)
        finished = []
        for device, queue in waiting.items():
            if not queue:
                continue
            job = busy.get(device)
            if job is None or not job["s"].bus:
                busy[device] = job = min(queue, key=lambda x: (x["s"].priority, x["release"]))
            job["left"] -= 1
            if not job["left"]:
                finished.append(job)
                queue.remove(job)
                del busy[device]
        for job in finished:
            s = job["s"]
            i, at = s.stage, now + 1
            worst[s.name] = max(worst[s.name], at - job["release"])
            if i is None:
                continue
            if i == len(stages) - 1:
                output = job["source"]
            elif i in frames and not s.frame:
                submit(frames[i], at, job["source"], job["write"])
            else:
                p = stages[i]["delivery"]
                order = job["write"] // s.period
                if p["kind"] != "loss" or order % p["every"] != p["offset"]:
                    release = max(at, job["write"] + stages[i]["transfer_us"][0])
                    arrivals[release].append((i, job["source"]))
    return samples, worst


def _random_model(rng):
    route, tasks, frames = [], {}, {}
    n = rng.randrange(2, 5)
    for i in range(n):
        name = f"t{i}"
        period = rng.choice([4, 5, 6, 8, 10, 12])
        stage = _task(name, period, rng.randrange(period))
        tasks[name] = dict(cpu=f"c{i % 2}", cost_us=rng.randint(1, 3), priority=i + 1)
        if i < n - 1:
            policy = rng.choice([LATEST, LOSS, LAG, _fifo(3, "drop_oldest"), _fifo(2, "drop_newest")])
            delay = rng.randrange(12)
            stage.update(transfer_us=[delay, delay + 1], delivery=policy)
            if rng.randrange(2):
                frames[name] = dict(bus="can", bits=rng.randint(1, 2), priority=i + 1)
        route.append(stage)
    profile = dict(tasks=tasks, frames=frames, buses=dict(can=1000000), background=dict(
        urgent=dict(cpu="c0", priority=0, period_us=10, phase_us=rng.randrange(10), cost_us=1),
        traffic=dict(bus="can", priority=0, period_us=12, phase_us=rng.randrange(12), bits=2)))
    rules, config = _models(*route)
    chain_resources._validate(profile, config["chain"]["stages"])
    stages = rng.choice(rules)["stages"]
    return stages, list(chain_resources._streams(stages, profile))


def test_periodic_state_proof_matches_forward_execution_including_carry_in_and_inbox_filling():
    rng = Random(1073)
    checked = 0
    for _ in range(120):
        stages, streams = _random_model(rng)
        result, trace = chain_schedule.run(stages, streams, [200000])
        if result["overloaded"]:
            assert not trace
            continue
        assert trace is not None
        values, worst = _direct(stages, streams, 2200)
        assert values == sorted(values)
        elapsed = []
        for t in range(1800):
            finish, source = trace.window(t)
            assert finish == bisect_left(values, t)
            assert source == values[finish]
            elapsed.append(finish - t)
        assert [min(elapsed), max(elapsed)] == result["range_us"]
        assert elapsed[result["worst_onset_us"]] == max(elapsed)
        for name, job in result["jobs"].items():
            assert worst[name] == job["response_us"]
            assert sum(job["interference_us"].values()) + job["cost_us"] == worst[name]
            if job["margin_us"] < 0:
                assert job["timeline"][-1]["end_us"] == job["finish_us"]
        checked += 1
    assert checked >= 95


def test_a_late_bus_frame_misses_the_poll_but_an_exact_tie_is_visible():
    path = _models(_task("a", 10, delivery=LATEST, transfer_us=[2, 3]), _task("b", 10, 4))[0][0]["stages"]
    profile = dict(tasks=dict(a=dict(cpu="one", cost_us=1, priority=1),
                              b=dict(cpu="two", cost_us=1, priority=1)),
                   frames=dict(a=dict(bus="can", bits=1, priority=1, deadline_us=3)),
                   buses=dict(can=400000))
    # One bit rounds up to 3 us. CPU finish at 1 plus 3 us service
    # reaches the first poll exactly at 4 and b completes at 5.
    row, trace = chain_schedule.run(path, list(chain_resources._streams(path, profile)), [200])
    assert trace.window(0) == (5, 0)
    assert row["jobs"]["a frame"]["margin_us"] == 0
    assert row["state"] == "feasible"
    profile["background"] = dict(other=dict(bus="can", bits=1, priority=9, period_us=10, phase_us=0))
    row, trace = chain_schedule.run(path, list(chain_resources._streams(path, profile)), [200])
    assert trace.window(0) == (15, 0)
    assert row["misses"] == ["a frame"]
    assert row["jobs"]["a frame"]["interference_us"] == {"other": 2}
    # If both become ready together, the higher-priority frame wins.
    profile["background"]["other"]["phase_us"] = 1
    row, trace = chain_schedule.run(path, list(chain_resources._streams(path, profile)), [200])
    assert trace.window(0) == (5, 0) and row["state"] == "feasible"


def test_exact_capacity_large_timestamps_finite_limits_and_overload():
    path = _models(_task("a", 10), _task("b", 10, 4))[0][0]["stages"]
    profile = dict(tasks=dict(a=dict(cpu="one", cost_us=4, priority=1),
                              b=dict(cpu="one", cost_us=6, priority=2)))
    streams = list(chain_resources._streams(path, profile))
    row, trace = chain_schedule.run(path, streams, [200])
    assert row["state"] == "feasible" and row["loads"] == {"one": 1}
    assert trace.window(10**18) == (10**18 + 10, 10**18)
    assert chain_schedule.run(path, streams, [1])[0]["state"] == "limited"
    profile["tasks"]["b"]["cost_us"] = 7
    row, trace = chain_schedule.run(path, list(chain_resources._streams(path, profile)), [0])
    assert row["state"] == "overload" and row["overloaded"] == ["one"] and trace is None
    assert "range_us" not in row


def test_overloaded_bus_is_detected_before_simulation_even_with_periodic_losses():
    path = _models(_task("a", 5, delivery=LOSS), _task("b", 10))[0][0]["stages"]
    profile = dict(tasks=dict(a=dict(cpu="one", cost_us=1, priority=1),
                              b=dict(cpu="one", cost_us=1, priority=2)),
                   frames=dict(a=dict(bus="can", bits=6, priority=1)), buses=dict(can=1000000))
    row, _ = chain_schedule.run(path, list(chain_resources._streams(path, profile)), [0])
    assert row["overloaded"] == ["can"] and row["loads"]["can"] == 1.2


@pytest.mark.parametrize("section,name,values", [
    ("tasks", "a", {"cost_us": 0}), ("tasks", "a", {"deadline_us": True}),
    ("tasks", "b", {"priority": 1}), ("tasks", "a", {"cpu": "can"}),
    ("tasks", "x", {"cpu": "other", "cost_us": 1, "priority": 2}),
    ("background", "a", {"cpu": "core", "cost_us": 1, "priority": 4, "period_us": 4, "phase_us": 0}),
    ("background", "q", {"bus": "can", "bits": 5, "phase_us": 10, "period_us": 10, "priority": 2}),
    ("frames", "a", {"bus": "missing", "priority": 3, "bits": 5}),
    ("frames", "b", {"bus": "can", "priority": 2, "bits": 5}),
    ("frames", "a", {"bus": "can", "priority": 2, "bits": 0}),
    ("tasks", "a", {"wcet": 20}), ("tasks", "a", {"priority": -1}),
])
def test_bad_workload_definitions(section, name, values):
    profile = dict(tasks=dict(a=dict(cpu="core", cost_us=1, priority=1),
                              b=dict(cpu="core", cost_us=1, priority=2)),
                   buses=dict(can=500000), frames={}, background={})
    profile[section].setdefault(name, {}).update(values)
    with pytest.raises(ValueError):
        chain_resources._validate(profile, [_task("a", 5), _task("b", 10)])
