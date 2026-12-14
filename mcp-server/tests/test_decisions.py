"""Public reasoning results for decisions across a finite set of alternatives."""

from grap_mcp.evidence import decisions


def _routing():
    return dict(
        question="Which queue receives this item?",
        cases={
            "normal": {"inputs": {"priority": 0, "region": "west", "tag": "a"}},
            "urgent": {"inputs": {"priority": 1, "region": "west", "tag": "a"}},
            "remote": {"inputs": {"priority": 0, "region": "east", "tag": "a"}},
            "rename": {"inputs": {"priority": 0, "region": "west", "tag": "b"}},
        },
        models={
            "regional": dict(normal="blue", urgent="green", remote="green", rename="blue"),
            "global": dict(normal="green", urgent="blue", remote="green", rename="green"),
        },
    )


def test_single_edits_preserve_the_link_between_each_models_two_answers():
    result = decisions.analyze(_routing())
    assert result["state"] == "open"
    rows = {r["field"]: r for r in result["checks"]}
    assert set(rows) == {"priority", "region", "tag"}
    assert rows["priority"]["effect"] == "change" and rows["tag"]["effect"] == "hold"
    assert rows["region"]["effect"] == "depends"
    assert rows["region"]["alternatives"] == [
        dict(before="blue", after="green", models=["regional"]),
        dict(before="green", after="green", models=["global"])]
    assert all(r["basis"] == "models" and r["observed"] is None for r in rows.values())


def test_partial_evidence_can_settle_the_effect_without_measuring_the_pair():
    evidence = [dict(case="urgent", answer="green", source="trace 42")]
    result = decisions.analyze(_routing(), evidence)
    assert result["state"] == "resolved" and result["survivors"] == ["regional"]
    assert result["excluded"] == {"global": ["urgent"]}
    region = next(r for r in result["checks"] if r["field"] == "region")
    assert region["effect"] == "change" and region["basis"] == "models"
    assert region["support"] == ["urgent"] and region["missing"] == ["normal", "remote"]
    assert result["checks"][0]["support"] == []
    assert decisions.analyze(_routing())["state"] == "open"


def test_inconsistent_models_keep_the_measured_refutation_and_a_small_conflict():
    study = _routing()
    study["checks"] = [dict(base="normal", edit="urgent", expect="change")]
    evidence = [dict(case=k, answer=v, source="bench") for k, v in
                (("remote", "green"), ("normal", "blue"), ("urgent", "blue"))]
    result = decisions.analyze(study, evidence)
    assert result["state"] == "conflict" and not result["survivors"]
    assert result["conflict"] == dict(kind="no_model", cases=["normal", "urgent"])
    check, = result["checks"]
    assert check["basis"] == "observed" and check["effect"] == "hold" and check["verdict"] == "failed"
    for missing in ("normal", "urgent"):
        subset = [r for r in evidence if r["case"] != missing]
        assert decisions.analyze(study, subset)["survivors"]


def _gate():
    cases = {}
    for key, signed, reviewed, preview, cost in (
            ("ready", True, True, False, 6), ("unsigned", False, True, False, 6),
            ("unreviewed", True, False, False, 6), ("try_unsigned", False, True, True, 1),
            ("try_unreviewed", True, False, True, 2), ("preview", True, True, True, 1)):
        cases[key] = dict(inputs=dict(signed=signed, reviewed=reviewed, preview=preview), cost=cost)
    models = {k: dict(zip(cases, values)) for k, values in {
        "both": "YNNNNY", "legacy": "YNNNNN", "signature": "YNYNYY", "review": "YYNYNY"}.items()}
    checks = [dict(base="ready", edit=k) for k in ("unsigned", "unreviewed")]
    return dict(question="Admit this build?", cases=cases, models=models, checks=checks)


def test_cheapest_adaptive_plan_stops_at_agreement_even_with_two_surviving_policies():
    report = decisions.analyze(_gate())
    plan = report["plan"]
    assert plan["state"] == "optimal" and plan["worst_cost"] == 3
    root = plan["tree"]
    assert root["case"] == "try_unsigned"
    assert root["branches"]["Y"]["effects"] == ["hold", "change"]
    step = root["branches"]["N"]
    assert step["case"] == "try_unreviewed"
    assert step["branches"]["N"] == dict(models=["both", "legacy"], effects=["change", "change"])
    assert step["branches"]["Y"]["effects"] == ["change", "hold"]


def test_direct_observations_require_correct_endpoints_even_when_the_change_is_right():
    spec = _routing()
    del spec["models"]
    spec["cases"]["normal"]["expected"] = "blue"
    spec["cases"]["urgent"]["expected"] = "green"
    evidence = [dict(case="normal", answer="blue", source="trace 1")]
    result = decisions.analyze(spec, evidence)
    assert result["state"] == "open" and result["checks"][0]["effect"] == "unknown"
    assert result["plan"] == dict(state="direct", cases=["urgent", "remote", "rename"], blocked=[], cost=3)
    assert result["checks"][0]["verdict"] == "pending"
    evidence.append(dict(case="urgent", answer="orange", source="trace 2"))
    wrong = decisions.analyze(spec, evidence)
    assert wrong["state"] == "failed"
    assert wrong["checks"][0]["observed"] == "change" and wrong["checks"][0]["verdict"] == "failed"
    assert wrong["checks"][0]["errors"] == ["urgent"]


def test_disagreeing_readings_never_vote_or_overwrite_each_other():
    rows = [dict(case="urgent", answer=color, source=f"run {i}")
            for i, color in enumerate(("blue", "blue", "green"))]
    for evidence in (rows, list(reversed(rows))):
        result = decisions.analyze(_routing(), evidence)
        assert result["state"] == "conflict" and not result["survivors"]
        assert result["conflict"] == dict(kind="readings", cases=["urgent"])
        assert result["checks"][0]["effect"] == "unknown"
        assert result["observations"] == evidence
        assert "plan" not in result


def test_reject_confounded_pairs_stale_inputs_and_incomplete_model_tables():
    import pytest
    bad = [dict(base="urgent", edit="remote")]
    with pytest.raises(ValueError, match="one input"):
        decisions.analyze(dict(_routing(), checks=bad))
    repeated = [dict(base="normal", edit="remote"), dict(base="remote", edit="normal")]
    with pytest.raises(ValueError, match="repeated"):
        decisions.analyze(dict(_routing(), checks=repeated))
    with pytest.raises(ValueError, match="unknown case"):
        decisions.analyze(_routing(), [dict(case="removed", answer="blue", source="trace")])
    partial = _routing()
    del partial["models"]["global"]["rename"]
    with pytest.raises(ValueError, match="every case"):
        decisions.analyze(partial)
    with pytest.raises(ValueError, match="different inputs"):
        duplicate = _routing()
        duplicate["cases"]["rename"] = duplicate["cases"]["normal"]
        decisions.analyze(duplicate)
    for value in (None, float("nan"), [], {}):
        spec = _routing()
        spec["cases"]["normal"]["inputs"]["region"] = value
        with pytest.raises(ValueError, match="scalar"):
            decisions.analyze(spec)
    with pytest.raises(ValueError, match="no single"):
        decisions.analyze(dict(_routing(), checks=[]))


def test_unavailable_measurements_and_cost_limits_leave_questions_open():
    study = _gate()
    limited = decisions.analyze(study, budget=1)
    assert limited["state"] == "open" and limited["plan"] == {"state": "limited", "budget": 1}
    for key in ("unsigned", "try_unsigned"):
        study["cases"][key]["cost"] = None
    blocked = decisions.analyze(study)
    assert blocked["plan"]["state"] == "inseparable"
    assert set(blocked["plan"]["models"]) == {"both", "review"}
    assert blocked["plan"]["missing"] == ["unsigned", "try_unsigned"]
    result = decisions.analyze(study, [dict(case="unsigned", answer="Y", source="archived build")])
    assert result["state"] == "resolved" and result["survivors"] == ["review"]


def test_finds_a_four_case_witness_where_one_other_input_changes_the_effect():
    spec = dict(question="Can the job preempt rendering?", cases={}, models={"cpu": {}})
    for name, priority, phase, answer in [
            ("p2_late", 2, 76, "no"), ("p2_early", 2, 75, "yes"),
            ("p0_late", 0, 76, "no"), ("p0_early", 0, 75, "no")]:
        spec["cases"][name] = dict(inputs=dict(priority=priority, phase=phase))
        spec["models"]["cpu"][name] = answer
    witnesses = decisions.analyze(spec)["interactions"]
    row, = [r for r in witnesses if r["field"] == "phase"]
    assert row == dict(field="phase", context="priority", change=["p2_late", "p2_early"],
                       hold=["p0_late", "p0_early"])
    # The same two effects across unrelated contexts are insufficient.
    for i, case in enumerate(spec["cases"].values()):
        case["inputs"]["deployment"] = "day" if i < 2 else "night"
    assert decisions.analyze(spec)["interactions"] == []


def test_weighted_plans_match_exhaustive_search_and_replay_every_branch():
    from math import inf
    from random import Random

    rng = Random(31)
    for _ in range(75):
        n = rng.randint(2, 6)
        costs = [rng.choice([1, 2, 3, 5, None]) for _ in range(5)]
        predictions = [tuple(rng.choice("ABC") for _ in costs) for _ in range(n)]
        goals = [(p[0] == p[1], p[0] == p[2]) for p in predictions]
        keys = [f"c{i}" for i in range(len(costs))]
        models = {f"m{i}": dict(zip(keys, row)) for i, row in enumerate(predictions)}
        cases = {k: dict(inputs={"level": i}, cost=costs[i]) for i, k in enumerate(keys)}
        checks = [dict(base="c0", edit=k) for k in ("c1", "c2")]
        report = decisions.analyze(dict(question="Route?", cases=cases, models=models, checks=checks))

        def exhaustive(group):
            if len({goals[i] for i in group}) == 1:
                return 0
            best = inf
            for index, cost in enumerate(costs):
                if cost is None:
                    continue
                groups = [[i for i in group if predictions[i][index] == v] for v in "ABC"]
                if sum(bool(g) for g in groups) > 1:
                    best = min(best, cost + max(exhaustive(g) for g in groups if g))
            return best

        optimum = exhaustive(range(n))
        if optimum == 0:
            assert report["state"] == "resolved"
        elif optimum == inf:
            assert report["plan"]["state"] == "inseparable"
        else:
            assert report["plan"]["worst_cost"] == optimum
            for i, row in enumerate(predictions):
                node = report["plan"]["tree"]
                cost = 0
                while "case" in node:
                    j = keys.index(node["case"])
                    cost += costs[j]
                    node = node["branches"][row[j]]
                assert f"m{i}" in node["models"] and cost <= optimum
                assert node["effects"] == ["hold" if same else "change" for same in goals[i]]


def test_an_unspecified_second_answer_does_not_pass_an_unstated_relationship():
    study = _routing()
    del study["models"]
    study["cases"]["normal"]["expected"] = "blue"
    answers = [dict(case="normal", answer="blue", source="trace 1"),
               dict(case="urgent", answer="red", source="trace 2")]
    assert decisions.analyze(study, answers)["checks"][0]["verdict"] == "unscored"


def test_expected_value_of_a_diagnostic_probe_is_checked_separately():
    study = _gate()
    study["cases"]["preview"]["expected"] = "Y"
    before = decisions.analyze(study)
    assert before["pending"] == ["preview"]
    after = decisions.analyze(study, [dict(case="preview", answer="N", source="trace 2")])
    assert after["state"] == "failed" and after["failed_cases"] == ["preview"]
