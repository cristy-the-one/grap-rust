"""Freeze a contextual explanation before checking fresh runs."""

from copy import deepcopy

import pytest

from grap_mcp.evidence import context_search


PROFILE = dict(target="submit", sensors=["backlog", "economy"], costs={"value.backlog": 4})


def _run(name, rows, split="train"):
    steps = [dict(line=i, us=us, event=event, output=value) for i, (us, event, value) in enumerate(rows, 1)]
    return dict(id=name, split=split, steps=steps)


def _queue(name, retries, load, economy, answer, split="train"):
    rows = [(20, "retry", 0), (30, "ready", 0), (40, "backlog", load),
            (45, "economy", economy), (50, "submit", answer)]
    if retries == 2:
        rows.insert(0, (10, "retry", 0))
    return _run(name, rows, split)


def _training():
    return [_queue("a", 1, 2, 0, 0), _queue("b", 1, 9, 1, 0),
            _queue("c", 2, 3, 0, 0), _queue("d", 2, 8, 1, 1),
            _queue("e", 1, 3, 0, 0), _queue("f", 1, 8, 1, 0),
            _queue("g", 2, 2, 0, 0), _queue("h", 2, 9, 1, 1)]


def test_sparse_runs_cannot_exclude_a_single_value_exception():
    fit = context_search.analyze(dict(runs=_training()[:4]), PROFILE)["fit"]
    point, = [c for c in fit["candidates"] if c["variables"] == ["value.backlog"]]
    assert point["cost"] == 4 and len(point["terms"]) == 2
    assert context_search.predict(point, {"value.backlog": 8}) == 1
    assert context_search.predict(point, {"value.backlog": 9}) == 0


def test_identify_both_dependencies_and_show_why_each_measurement_matters():
    data = dict(runs=_training())
    before = deepcopy(data)
    study = context_search.analyze(data, PROFILE)
    assert data == before
    assert study["state"] == "ambiguous"
    fit = study["fit"]
    assert fit["pairs"] == 12 and fit["minimum_cost"] == 2
    mode, load = fit["candidates"]
    assert mode["variables"] == ["count.retry", "value.economy"]
    assert load["variables"] == ["count.retry", "value.backlog"] and load["cost"] == 5
    assert load["terms"][1] == dict(variable="value.backlog", low=3, high=8)
    for candidate in (mode, load):
        assert len(candidate["table"]) == 4
        witnesses = candidate["witnesses"]
        assert len(witnesses) == 2
        for term, witness in enumerate(witnesses):
            left, right = [study["training"][k] for k in witness]
            assert left["output"] != right["output"]
            a, b = [context_search.signature(candidate, r["values"]) for r in (left, right)]
            assert [i for i in range(len(a)) if a[i] != b[i]] == [term]


def test_test_only_predictions_cannot_change_training_or_silently_fill_unseen_ranges():
    initial = context_search.analyze(dict(runs=_training()), PROFILE)
    test = _queue("fresh", 2, 9, 0, 1, "holdout")
    result = context_search.analyze(dict(runs=_training() + [test]), PROFILE)
    assert result["fit"] == initial["fit"] and result["state"] == "matched"
    mode, load = result["holdout"]["scores"]
    assert mode["state"] == "refuted" and mode["failures"][0]["predicted"] == 0
    assert load["state"] == "matched" and result["holdout"]["recommendation"] == "H2"
    test["steps"][3]["output"] = 6
    unknown = context_search.analyze(dict(runs=_training() + [test]), PROFILE)
    assert unknown["state"] == "unmodeled"
    assert unknown["holdout"]["scores"][1]["unknown"] == [0]
    assert unknown["holdout"]["recommendation"] is None


def test_shared_prefixes_require_three_unobserved_modes_even_with_binary_outputs():
    runs = [_run(name, [(5, "arm", 0), (10, "read", x), (20, "read", y)])
            for name, x, y in (("normal", 0, 0), ("warm", 0, 1), ("cold", 1, 0), ("copy", 0, 0))]
    # A different initial action can reuse one of the same modes.
    runs.append(_run("alternate", [(5, "prime", 0), (10, "read", 1)]))
    study = context_search.analyze(dict(runs=runs), {"target": "read"})
    assert study["state"] == "conflict"
    assert max(map(len, study["collisions"])) == 2
    modes = study["fit"]["latent"]
    assert modes["minimum"] == 3 and modes["bits"] == 2
    assert len(set(modes["witness_runs"])) == 3
    assert set(modes["assignments"].values()) == {1, 2, 3}
    _check_mode_certificate(study)


def _check_mode_certificate(study):
    from itertools import combinations

    bound = study["fit"]["latent"]
    by_run = {}
    predicted = {}
    for row in study["training"]:
        by_run.setdefault(row["run"], {})[row["history"]] = row["output"]
        key = bound["assignments"][row["run"]], row["history"]
        assert predicted.setdefault(key, row["output"]) == row["output"]
    for a, b in combinations(bound["witness_runs"], 2):
        x, y = by_run[a], by_run[b]
        assert any(x[k] != y[k] for k in x.keys() & y.keys())


def test_modes_merge_different_input_branches_and_require_disjoint_labels_at_a_split():
    from random import Random

    rng = Random(4101)
    for _ in range(50):
        runs = [_run(f"r{i}", [(0, "read", int(i == 0)), (1, rng.choice("abc"), 0),
                                (2, "read", rng.randrange(3)), (4, "read", rng.randrange(2))])
                for i in range(14)]
        study = context_search.analyze(dict(runs=runs), {"target": "read"})
        _check_mode_certificate(study)


def test_generate_a_controlled_experiment_and_keep_the_suggested_output_blind():
    result = context_search.analyze(dict(runs=_training()), PROFILE)
    plan = result["fit"]["plan"]
    assert plan["state"] == "optimal" and plan["worst_cost"] == 6
    probe, = plan["probes"]
    assert probe["id"] == plan["tree"]["case"]
    assert probe["predictions"] == {"H1": 0, "H2": 1}
    base = _training()[probe["base"]]["steps"]
    assert all(s["us"] == t["us"] and s["event"] == t["event"] for s, t in zip(base, probe["steps"], strict=True))
    assert sum(s["output"] != t["output"] for s, t in zip(base, probe["steps"]) if "output" in t) == 1
    assert "output" not in probe["steps"][-1]
    assert set(plan["tree"]["branches"]) == {"0", "1"}


def test_missing_or_stale_sensors_are_exposed_and_omitted_from_the_fit():
    runs = _training()
    spec = dict(PROFILE, max_age_us={"economy": 4})
    initial = context_search.analyze(dict(runs=runs), spec)
    assert initial["fit"]["catalog"]["value.economy"]["missing"] == len(runs)
    assert initial["fit"]["minimum_cost"] == 5
    runs[-1]["steps"].pop(3)
    result = context_search.analyze(dict(runs=runs), spec)
    assert result["state"] == "conflict" and "latent" not in result["fit"]
    assert result["fit"]["catalog"]["value.backlog"]["missing"] == 1
    assert result["training"][-1]["values"]["value.backlog"] is None
    assert not result["fit"]["candidates"]


def test_same_timestamp_file_order_previous_events_and_reset_are_respected():
    rows = [(0, "inspect", 0), (1, "arm", 0), (1, "tap", 14), (1, "inspect", 1),
            (1, "tap", 22), (2, "inspect", 1)]
    runs = [_run("first", rows), _run("independent", rows[:1])]
    result = context_search.analyze(dict(runs=runs), dict(target="inspect", sensors=["tap"]))
    a, b, c, d = [r["values"] for r in result["training"]]
    assert a == d and a["previous"] == "START" and a["count.inspect"] == 0
    assert a["value.tap"] is None and b["value.tap"] == 14 and c["value.tap"] == 22
    assert b["previous"] == "arm" and b["gap_us"] == 0 and b["age_us.arm"] == 0
    assert c["previous"] == "inspect" and c["count.inspect"] == 2
    assert "value.inspect" not in c


@pytest.mark.parametrize("change", [
    {"sensors": ["submit"]}, {"max_terms": True}, {"costs": {"unknown": 3}},
    {"costs": {"count.retry": -1}}, {"max_age_us": {"sensor": 2}},
    {"modes": {"level": ["backlog", "economy"]}}, {"target": "absent"},
])
def test_bad_profiles_are_rejected(change):
    with pytest.raises(ValueError):
        context_search.analyze(dict(runs=_training()), dict(PROFILE, **change))


def test_instrument_recommendation_tracks_only_supported_alternatives_and_fresh_runs():
    training = _training()
    before = context_search.analyze(dict(runs=training), PROFILE)
    assert before["instrumentation"]["variables"] == ["count.retry", "value.economy"]
    test = _queue("check", 2, 8, 0, 1, "holdout")
    result = context_search.analyze(dict(runs=training + [test]), PROFILE)
    suggestion = result["instrumentation"]
    assert suggestion["cost"] == 5 and suggestion["variables"] == ["count.retry", "value.backlog"]
    assert result["holdout"]["new_histories"] == 1
    assert result["holdout"]["experiments"] == {"P1": [0]}
    test["steps"][4]["output"] = 1
    repeated = context_search.analyze(dict(runs=training + [test]), PROFILE)
    assert repeated["state"] == "repeated" and not repeated["holdout"]["new_histories"]
    test["steps"][-1]["output"] = 0
    collision = context_search.analyze(dict(runs=training + [test]), PROFILE)
    assert collision["state"] == "conflict" and collision["observed_modes"]["minimum"] == 2
    assert collision["instrumentation"]["state"] == "startup"
    assert collision["fit"] == before["fit"]


def test_latched_mode_survives_intervening_events_and_previous_answers_are_never_features():
    runs = [_run(str(i), [(1, a, i), (2, b, i), (3, "ready", i), (4, "test", i)])
            for i, (a, b) in enumerate((("high", "low"), ("low", "high")))]
    profile = dict(target="test", modes={"power": ["high", "low"]},
                   costs={"age_us.high": None, "age_us.low": None})
    result = context_search.analyze(dict(runs=runs), profile)
    only, = result["fit"]["candidates"]
    assert only["variables"] == ["mode.power"]
    assert [r["values"]["mode.power"] for r in result["training"]] == ["low", "high"]
    del profile["modes"]
    assert context_search.analyze(dict(runs=runs), profile)["state"] == "conflict"


def test_incomplete_search_and_missing_measurements_do_not_claim_an_optimum():
    result = context_search.analyze(dict(runs=_training()), PROFILE, budget=1)
    assert result["state"] == "limited" and result["fit"]["candidates"] == []
    assert "cost" not in result["instrumentation"]
    insufficient = context_search.analyze(dict(runs=_training()), dict(PROFILE, max_terms=1))
    assert insufficient["state"] == "no_fit" and "cost" not in insufficient["instrumentation"]
    missing = context_search.analyze(dict(runs=_training()), dict(PROFILE, max_age_us={"economy": 2, "backlog": 2}))
    assert missing["state"] == "conflict"
    assert missing["instrumentation"]["missing"] == ["value.backlog", "value.economy"]


def test_search_matches_brute_force_for_binary_sensor_sets_with_irregular_coverage():
    from itertools import combinations, product
    from random import Random

    rng = Random(9348)
    sensors = list("abcde")
    costs = {f"value.{name}": i + 1 for i, name in enumerate(sensors)}
    spec = dict(target="check", sensors=sensors, costs=costs, max_terms=3)
    for _ in range(90):
        patterns = rng.sample(list(product((0, 1), repeat=5)), rng.randint(2, 14))
        answers = [rng.randrange(2) for _ in patterns]
        runs = [_run(str(i), [(t, key, bits[t]) for t, key in enumerate(sensors)] + [(6, "check", answers[i])])
                for i, bits in enumerate(patterns)]
        valid = []
        for width in range(4):
            for subset in combinations(range(5), width):
                if any(set(prev) <= set(subset) for prev in valid):
                    continue
                groups = {}
                for bits, output in zip(patterns, answers):
                    signature = tuple(bits[k] for k in subset)
                    if groups.setdefault(signature, output) != output:
                        break
                else:
                    valid.append(subset)
        fit = context_search.analyze(dict(runs=runs), spec)["fit"]
        expected = {tuple(f"value.{sensors[k]}" for k in group) for group in valid}
        assert {tuple(c["variables"]) for c in fit["candidates"]} == expected
        if valid:
            assert fit["minimum_cost"] == min(sum(costs[k] for k in group) for group in expected)
        else:
            assert fit["state"] == "no_fit"


def test_elapsed_time_and_event_age_are_separated_by_starting_at_different_times():
    runs = [_run("a", [(10, "wake", 0), (12, "ping", 0), (15, "check", 0)]),
            _run("b", [(10, "wake", 0), (12, "ping", 0), (18, "check", 1)])]
    profile = dict(target="check", costs={"gap_us": None, "age_us.ping": None})
    fit = context_search.analyze(dict(runs=runs), profile)["fit"]
    assert {tuple(c["variables"]) for c in fit["candidates"]} == {("age_us.wake",), ("elapsed_us",)}
    probe, = fit["plan"]["probes"]
    assert "reset" in probe["edit"]
    assert [s["us"] for s in probe["steps"]] == [13, 15, 18]
    assert set(probe["predictions"].values()) == {0, 1}
    test = _run("new", [(13, "wake", 0), (15, "ping", 0), (18, "check", 0)], "holdout")
    result = context_search.analyze(dict(runs=runs + [test]), profile)
    assert result["instrumentation"]["variables"] == ["age_us.wake"]
    assert result["holdout"]["experiments"] == {"P1": [0]}


def test_experiment_length_limit_is_distinct_from_observational_equivalence():
    runs = [_queue("a", 1, 0, 0, 0), _queue("b", 1, 1, 1, 1)]
    for run in runs:
        run["steps"][:0] = [dict(line=i, us=0, event="wait", output=0) for i in range(64)]
    fit = context_search.analyze(dict(runs=runs), PROFILE)["fit"]
    assert fit["state"] == "ambiguous"
    assert fit["plan"]["state"] == "limited" and fit["plan"]["skipped"] == 2


def test_previously_unseen_signal_combination_is_not_guessed():
    # Three training cells force two measurements. The fourth combination has no label.
    training = [_queue("a", 1, 0, 0, 0), _queue("b", 1, 1, 0, 1), _queue("c", 1, 0, 1, 1)]
    check = _queue("d", 1, 1, 1, 0, "holdout")
    r = context_search.analyze(dict(runs=training + [check]), PROFILE)
    assert r["state"] == "unmodeled"
    assert r["holdout"]["scores"][0]["unknown"] == [0]
    assert "candidate" not in r["instrumentation"]


def test_three_correlated_sensors_need_an_adaptive_second_experiment():
    sensors = ["a", "b", "c"]
    runs = [_run(str(answer), [(i, s, answer) for i, s in enumerate(sensors)] + [(3, "check", answer)])
            for answer in (0, 1)]
    report = context_search.analyze(dict(runs=runs), dict(target="check", sensors=sensors))
    plan = report["fit"]["plan"]
    assert plan["state"] == "optimal" and plan["worst_cost"] == 8
    probes = {p["id"]: p for p in plan["probes"]}
    for c in report["fit"]["candidates"]:
        node = plan["tree"]
        while "case" in node:
            answer = probes[node["case"]]["predictions"][c["id"]]
            node = node["branches"][str(answer)]
        assert node["models"] == [c["id"]]


def test_two_aliases_can_be_indistinguishable_for_every_permitted_experiment():
    runs = [_run(str(n), [(0, "go", 0), (n, "check", n)]) for n in (1, 2)]
    fit = context_search.analyze(dict(runs=runs), {"target": "check"})["fit"]
    # age_us.go and gap_us remain equal because "go" is the only preceding input.
    assert fit["plan"]["state"] == "partial"
    assert sorted(map(len, fit["plan"]["groups"])) == [1, 2]
