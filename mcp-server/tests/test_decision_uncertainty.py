"""Exercise uncertainty through the same public decision API as ordinary checks."""

from copy import deepcopy

import pytest

from grap_mcp.evidence import decisions


def _study(faults=1):
    return dict(question="Did the reroute change?",
                cases=dict(normal=dict(inputs=dict(level=0)), wide=dict(inputs=dict(level=1))),
                models=dict(stable=dict(normal="A", wide="A"), switch=dict(normal="A", wide="B")),
                uncertainty=dict(outcomes=["A", "B"], max_faults=faults))


def _reading(answer, source, case="wide"):
    return dict(answer=answer, source=source, case=case)


def test_one_fallible_source_cannot_confirm_a_change_even_if_its_log_is_duplicated():
    spec = _study()
    sample = _reading("B", "scanner")
    repeated = decisions.analyze(spec, [sample] * 4)
    assert repeated["state"] == "open" and repeated["survivors"] == ["stable", "switch"]
    assert repeated["checks"][0]["effect"] == "depends"
    corroborated = decisions.analyze(spec, [sample, _reading("B", "backup")])
    assert corroborated["state"] == "resolved" and corroborated["survivors"] == ["switch"]
    pair, = corroborated["checks"]
    assert pair["effect"] == "change" and pair["basis"] == "models" and pair["observed"] is None
    rival = pair["witnesses"]["hold"]
    assert rival["faults"] == 2 and rival["model"] == "stable"
    assert set(rival["sources"]) == {"scanner", "backup"}
    assert decisions.analyze(_study(2), [sample, _reading("B", "backup")])["state"] == "open"


def test_another_read_can_be_useful_even_if_the_last_read_was_unambiguous():
    study = _study()
    initial = decisions.analyze(study)
    plan = initial["plan"]
    assert plan["state"] == "optimal" and plan["worst_cost"] == 3
    assert plan["steps"][0]["case"] == "wide"
    one = decisions.analyze(study, [_reading("B", "scanner")])
    assert one["plan"]["worst_cost"] == 2 and one["plan"]["steps"][0]["case"] == "wide"
    assert one["plan"]["steps"][one["plan"]["steps"][0]["branches"]["B"]]["effects"] == ["change"]
    split = decisions.analyze(study, [_reading("B", "scanner"), _reading("A", "other")])
    assert split["plan"]["worst_cost"] == 1
    assert "plan" not in decisions.analyze(study, [_reading("B", "scanner"), _reading("B", "other")])


def test_noise_can_be_shared_across_cases_and_the_budget_is_global():
    spec = _study()
    spec["models"] = {"fixed": dict(normal="A", wide="A")}
    same = [_reading("B", "station", "normal"), _reading("B", "station")]
    decision = decisions.analyze(spec, same)
    assert decision["uncertainty"]["minimum_faults"] == 1 and decision["state"] == "resolved"
    independent = decisions.analyze(spec, [same[0], _reading("B", "second")])
    assert independent["state"] == "conflict" and not independent["survivors"]
    assert independent["conflict"] == dict(kind="fault_budget", faults=2,
                                           sources=["station", "second"], model="fixed")


def test_reading_intervals_cover_every_bin_including_the_exact_boundary():
    study = _study(0)
    del study["models"]
    study["uncertainty"].update(outcomes=["A", "B", "C"], upper_bounds=[10, 20])
    study["checks"] = [dict(base="normal", edit="wide", expect="change")]
    evidence = [_reading({"low": 9, "high": 10}, "meter", "normal"),
                _reading({"low": 10, "high": 11}, "meter")]
    original = deepcopy(evidence)
    answer = decisions.analyze(study, evidence)
    assert evidence == original
    assert answer["state"] == "open" and answer["checks"][0]["verdict"] == "pending"
    assert answer["plan"]["steps"][0]["case"] == "wide"
    evidence[1]["answer"] = {"low": 11, "high": 21}
    robust = decisions.analyze(study, evidence)
    check, = robust["checks"]
    assert check["effect"] == "change" and check["basis"] == "bounded" and check["verdict"] == "passed"
    assert check["actual"] == ["A", None] and check["observed"] is None
    assert robust["state"] == "resolved"
    evidence[1]["answer"] = ["B", "C"]
    assert decisions.analyze(study, evidence)["checks"] == robust["checks"]


def test_partial_models_preserve_fixed_but_unspecified_labels_until_a_new_reading():
    study = _study(0)
    study["models"] = dict(unknown={"normal": "A"}, fixed={"normal": "A", "wide": ["A"]})
    unanswered = decisions.analyze(study, [_reading(None, "offline")])
    assert unanswered["uncertainty"]["remaining"] == 3 and unanswered["state"] == "open"
    assert unanswered["plan"]["steps"][0]["case"] == "wide"
    after = decisions.analyze(study, [_reading("B", "sensor")])
    assert after["survivors"] == ["unknown"] and after["checks"][0]["effect"] == "change"
    assert after["checks"][0]["basis"] == "models"
    assert "hold" in after["checks"][0]["witnesses"]


def test_exact_costs_and_every_answer_branch_against_a_recursive_oracle():
    from functools import lru_cache
    from random import Random

    rng = Random(1345)
    tested = 0
    for _ in range(90):
        labels = list("AB" if rng.randrange(2) else "ABC")
        n = rng.randint(2, 5)
        faults = rng.randrange(2)
        keys = ["first", "second", "probe"]
        cases = {k: dict(inputs={"x": i}, cost=rng.randint(1, 4)) for i, k in enumerate(keys)}
        models = {f"m{m}": {k: rng.choice(labels) for k in keys} for m in range(n)}
        goals = {m: "hold" if row["first"] == row["second"] else "change" for m, row in models.items()}
        spec = dict(question="Did it change?", cases=cases, models=models,
                    checks=[dict(base="first", edit="second")],
                    uncertainty=dict(outcomes=labels, max_faults=faults))
        result = decisions.analyze(spec)
        if len(set(goals.values())) == 1:
            assert result["state"] == "resolved"
            continue

        def observe(group, case, label):
            costs = [(m, left - int(models[m][case] != label)) for m, left in group]
            return tuple((m, left) for m, left in costs if left >= 0)

        @lru_cache(None)
        def brute(group):
            if len({goals[m] for m, _ in group}) == 1:
                return 0
            return min(cases[k]["cost"] + max(brute(child) for a in labels if (child := observe(group, k, a)))
                       for k in keys if len({models[m][k] for m, _ in group}) > 1)

        start = tuple((m, faults) for m in models)
        plan = result["plan"]
        assert plan["worst_cost"] == brute(start)
        checked = set()

        def walk(i, group):
            if (i, group) in checked:
                return
            checked.add((i, group))
            node = plan["steps"][i]
            assert node["remaining"] == len(group)
            assert node["worst_cost"] == brute(group)
            if "effects" in node:
                assert set(node["effects"]) == {goals[m] for m, _ in group}
                return
            for value in labels:
                possible = observe(group, node["case"], value)
                if possible:
                    walk(node["branches"][value], possible)
                else:
                    assert value not in node["branches"]

        walk(0, start)
        tested += 1
    assert tested >= 50


def test_inaccessible_and_limited_plans_never_become_certainty():
    spec = _study()
    limited = decisions.analyze(spec, budget=1)
    assert limited["state"] == "open" and limited["plan"]["state"] == "limited"
    spec["cases"]["wide"]["cost"] = None
    blocked = decisions.analyze(spec)
    assert blocked["plan"]["state"] == "inseparable" and blocked["plan"]["missing"] == ["wide"]
    assert "steps" not in blocked["plan"]


@pytest.mark.parametrize("settings", [
    {"outcomes": ["A", "A"]}, {"outcomes": ["A", "B"], "max_faults": True},
    {"outcomes": ["A", "B"], "max_faults": -1}, {"outcomes": ["A", "B"], "max_faults": 4},
    {"outcomes": ["A", "B"], "upper_bounds": [10, 5]}, {"outcomes": ["A", "B"], "other": 1},
])
def test_bad_uncertainty_assumptions_are_rejected(settings):
    with pytest.raises(ValueError):
        decisions.analyze(dict(_study(), uncertainty=settings))


def test_uncertain_checks_detect_failures_without_needing_a_point_estimate():
    spec = _study(0)
    del spec["models"]
    spec["uncertainty"]["outcomes"].append("C")
    spec["checks"] = [dict(base="normal", edit="wide", expect="hold")]
    rows = [_reading("A", "meter", "normal"), _reading(["B", "C"], "meter")]
    report = decisions.analyze(spec, rows)
    assert report["state"] == "failed" and report["checks"][0]["verdict"] == "failed"
    assert report["checks"][0]["errors"] == ["relation"]
    spec["cases"]["wide"]["expected"] = "A"
    failed = decisions.analyze(spec, rows)
    assert failed["failed_cases"] == ["wide"]
    assert failed["checks"][0]["errors"] == ["wide", "relation"]


def test_source_lists_remain_auditable_when_a_counterexample_requires_many_faults():
    rows = [_reading("B", f"meter{i}") for i in range(24)]
    report = decisions.analyze(_study(), rows)
    witness = report["checks"][0]["witnesses"]["hold"]
    sources = report["uncertainty"]["sources"]
    assert witness["faults"] == len(rows) and witness["sources"] == sources[:8]
    assert int(witness["source_mask"], 16) == (1 << len(rows)) - 1


def test_bounds_on_expansion_are_applied_before_observations_can_hide_overflow():
    study = _study()
    study.pop("models")
    study["cases"] = {f"x{i}": dict(inputs={"index": i}) for i in range(11)}
    with pytest.raises(ValueError, match="1024 completions"):
        decisions.analyze(study, [_reading("A", "meter", "x1")])


@pytest.mark.parametrize("answer", [True, ["X"], [], ["A", "A"], {"low": 15, "high": 12},
                                    {"low": False, "high": 10}, {"low": 12}, {"high": 12, "low": 1.5}])
def test_reject_invalid_measurement_domains(answer):
    spec = _study()
    spec["uncertainty"]["upper_bounds"] = [10]
    with pytest.raises(ValueError):
        decisions.analyze(spec, [_reading(answer, "station")])


def test_verification_plan_uses_only_the_tested_endpoints_and_their_joint_budget():
    spec = _study()
    spec["models"] = {"stable": spec["models"]["stable"]}
    spec["checks"] = [dict(base="normal", edit="wide", expect="hold")]
    spec["cases"]["wide"]["cost"] = 8
    rows = [_reading("A", "A1", "normal"), _reading("A", "A2", "normal")]
    result = decisions.analyze(spec, rows)
    assert result["state"] == "pending" and "plan" not in result
    plan = result["verification"]
    assert plan["check"] == 1 and plan["worst_cost"] == 24 and plan["steps"][0]["case"] == "wide"
    split = rows + [_reading("A", "S1"), _reading("B", "S2")]
    plan = decisions.analyze(spec, split)["verification"]
    assert plan["worst_cost"] == 8
    root = plan["steps"][0]
    assert [plan["steps"][root["branches"][k]]["verdict"] for k in "AB"] == ["passed", "failed"]
    assert "verification" not in decisions.analyze(spec, split + [_reading("A", "S3")])
    spec["cases"]["wide"]["cost"] = None
    blocked = decisions.analyze(spec, rows)["verification"]
    assert blocked["state"] == "inseparable" and blocked["missing"] == ["wide"]


def test_single_case_expectation_gets_its_own_plan_even_if_the_models_agree():
    spec = _study()
    spec["cases"]["normal"]["expected"] = "A"
    outcome = decisions.analyze(spec)
    plan = outcome["verification"]
    assert outcome["pending"] == ["normal"]
    assert plan["cases"] == ["normal"] and plan["worst_cost"] == 3
    assert outcome["plan"]["steps"][0]["case"] == "wide"
    assert plan["steps"][0]["case"] == "normal"
