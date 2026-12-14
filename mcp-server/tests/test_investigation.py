"""Decide what to measure before revealing each independent reading."""

from copy import deepcopy
import json
from pathlib import Path

import pytest

from grap_mcp.evidence import investigation


EXAMPLES = Path(__file__).resolve().parents[2] / "examples/decision-checks"


def question(name):
    return json.loads((EXAMPLES / f"{name}.json").read_bytes())


def observation(case, answer, source):
    return dict(case=case, answer=answer, source=source)


def parcel(budget=18):
    return investigation.Session(question("diversion"),
                                 [observation("reference", "auto", "start"),
                                  observation("diverted", "manual", "alert")], budget=budget)


def test_refute_then_refit_and_check_with_unused_cases():
    session = parcel()
    seen = []
    first = deepcopy(session.report()["generations"])
    truth = {"cold": "auto", "west": "manual", "oversize": "auto", "wide": "auto", "boundary": "manual"}

    def measure(request):
        assert set(request) == {"case", "inputs", "cost", "id"}
        key = request["case"]
        seen.append(key)
        return observation(key, truth[key], f"run-{len(seen)}")

    report = session.run(measure)
    assert seen == ["cold", "west", "oversize", "boundary", "wide"]
    assert report["state"] == "resolved" and report["spent"] == 18
    assert report["generations"][:1] == first
    assert [g["fit_count"] for g in report["generations"]] == [2, 5]
    assert [step["purpose"] for step in report["history"]] == [
        "distinguish", "distinguish", "challenge", "challenge", "verify"]
    rejected = report["history"][2]
    assert rejected["forecast"] == {"H1": ["manual"]}
    assert rejected["reading"]["answer"] == "auto" and rejected["survivors"] == []
    assert report["assessment"]["checks"][0]["verdict"] == "passed"
    assert report["original"]["state"] == "conflict"
    assert investigation.replay(session.journal()).report() == report


def test_small_budget_does_not_skip_an_affordable_test_when_a_complete_plan_costs_more():
    cases = {name: dict(inputs={"n": i}, cost=price)
             for i, (name, price) in enumerate([("base", None), ("result", 8), ("expensive", 4), ("cheap", 1)])}
    models = {"m" + k: dict(base="0", result=k, expensive=k, cheap=str(int(k) % 2)) for k in "0123"}
    spec = dict(question="What affects the answer?", cases=cases, models=models,
                checks=[dict(base="base", edit="result")])
    assert investigation.Session(spec, budget=4).request["case"] == "expensive"
    study = investigation.Session(spec, budget=1)
    assert study.request["case"] == "cheap"
    assert study.report()["next"]["partial"] == {"before": 3, "worst_remaining": 1}
    study.submit(study.request["id"], observation("cheap", "0", "meter1"))
    assert study.report()["state"] == "budget" and study.report()["spent"] == 1
    study.extend(4)
    assert study.request["case"] == "expensive"
    assert investigation.replay(study.journal()).report() == study.report()


def test_bench_forecasts_cannot_discharge_a_line_requirement_under_one_fault():
    spec = question("queue")
    initial = [observation("primary", "late", "A"), observation("primary", "late", "B"),
               observation("secondary", dict(low=99990, high=100010), "C"),
               observation("preview", "on time", "D")]
    session = investigation.Session(spec, initial, budget=17)
    assert session.request["case"] == "preview"
    session.submit(session.request["id"], observation("preview", "on time", "E"))
    assert session.report()["assessment"]["state"] == "pending"
    assert session.request["case"] == "secondary"
    session.submit(session.request["id"], observation("secondary", "on time", "F"))
    assert session.request["case"] == "secondary"
    session.submit(session.request["id"], observation("secondary", "on time", "G"))
    assert session.request is None and session.report()["state"] == "resolved"
    assert session.report()["spent"] == 17


def test_stale_replies_repeated_sources_and_foreign_answers_do_not_spend_budget():
    session = parcel()
    start = session.journal()
    key = session.request["id"]
    for request, trial in [("bad", observation("cold", "auto", "fresh")),
                           (key, observation("west", "manual", "fresh")),
                           (key, observation("cold", "auto", "start"))]:
        with pytest.raises(ValueError):
            session.submit(request, trial)
        assert session.journal() == start
    sample = observation("cold", "auto", "fresh")
    session.submit(key, sample)
    sample["answer"] = "manual"
    with pytest.raises(ValueError):
        session.submit(key, sample)
    assert session.report()["spent"] == 1
    assert session.journal()["events"][0]["reading"]["answer"] == "auto"


def test_invalid_readings_and_broken_expectations_cannot_be_explained_away():
    report = investigation.Session(question("diversion"), [observation("wide", "manual", "X"),
                                   observation("reference", "auto", "Y")], budget=15).report()
    assert report["state"] == "failed" and not report["generations"]
    conflict = investigation.Session(question("release"), [observation("ready", "admit", "X"),
                                     observation("ready", "block", "Y")], budget=15)
    assert conflict.report()["state"] == "conflict" and not conflict.request


def test_pause_is_free_and_a_real_inconclusive_measurement_costs_one_trial():
    session = parcel(budget=1)
    paused = session.run(lambda request: None)
    assert paused["state"] == "waiting" and not paused["spent"]
    session.submit(session.request["id"], observation("cold", None, "failed acquisition"))
    assert session.report()["state"] == "budget" and session.report()["spent"] == 1


def test_affordable_policy_matches_exhaustive_search_with_and_without_faults():
    from random import Random
    from grap_mcp.evidence import decision_plan

    rng = Random(15031)
    for _ in range(90):
        size = rng.randint(2, 6)
        targets = [(rng.randrange(3),) for i in range(size)]
        trials = {f"x{i}": (rng.randint(1, 3), [rng.randrange(2) for _ in range(size)]) for i in range(4)}
        allowances = [rng.randrange(2) for _ in range(size)]
        money = rng.randint(1, 4)

        def brute(weights, left):
            # Enumerate observations directly, with no pruning, masks or memoization.
            score = sum(w * v for i, w in enumerate(weights) for j, v in enumerate(weights)
                        if i < j and targets[i] != targets[j])
            best = (score, 0, None)
            for key, (price, answers) in trials.items():
                if price <= left:
                    worst = max(brute([max(0, w - (a != result)) for w, a in zip(weights, answers)],
                                      left - price)[0] for result in (0, 1))
                    best = min(best, (worst, price, key))
            return best

        weights = [n + 1 for n in allowances]
        worst, _, key = brute(weights, money)
        plan = decision_plan.affordable(targets, trials, allowances, [0, 1], money)
        assert ("case" in plan) == (key is not None)
        if key:
            # Several first actions may attain the same bound. Check the one actually chosen.
            price, answers = trials[plan["case"]]
            assert price <= money and len(set(answers)) > 1
            achieved = max(brute([max(0, w - (a != result)) for w, a in zip(weights, answers)],
                                 money - price)[0] for result in (0, 1))
            assert plan["partial"]["worst_remaining"] == worst == achieved


def test_each_new_reading_has_a_new_request_even_if_the_case_repeats():
    spec = question("queue")
    study = investigation.Session(spec, budget=3)
    key = study.request["id"]
    study.submit(key, observation("preview", "on time", "A"))
    assert study.request["case"] == "preview" and study.request["id"] != key
    with pytest.raises(ValueError, match="request"):
        study.submit(key, observation("preview", "on time", "B"))
    assert study.report()["spent"] == 1


def test_over_budget_stays_replayable_and_limits_are_visible():
    s = parcel(budget=0)
    for amount in (True, -3, 0, 10**13):
        with pytest.raises(ValueError):
            s.extend(amount)
    assert investigation.replay(s.journal()).report() == s.report()
    assert s.report()["state"] == "budget" and s.request is None
    s.extend(100)
    n = 0

    def missing(request):
        nonlocal n
        n += 1
        return observation(request["case"], None, f"meter{n}")

    report = s.run(missing)
    assert report["state"] == "limited" and report["spent"] == investigation.MAX_ROUNDS


def test_never_treat_an_untested_exception_as_verified():
    spec = question("diversion")
    initial = [observation(k, "manual" if row["inputs"]["station"] == "west" else "auto", f"run{i}")
               for i, (k, row) in enumerate(spec["cases"].items())]
    study = investigation.Session(spec, initial, budget=10)
    assert study.report()["state"] == "unconfirmed"
    assert study.report()["assessment"]["state"] == "resolved"


def test_plain_decisions_can_run_without_hypotheses_or_any_available_action():
    spec = question("sorter")
    study = investigation.Session(spec, budget=3)
    report = study.run(lambda r: observation(r["case"], spec["cases"][r["case"]]["expected"], r["case"]))
    assert report["state"] == "resolved" and report["spent"] == 3
    for case in spec["cases"].values():
        case["cost"] = None
    assert investigation.Session(spec, budget=1).report()["state"] == "blocked"
