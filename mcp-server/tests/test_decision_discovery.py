"""Can a missing condition be proposed and then falsified without changing the evidence?"""

from copy import deepcopy

import pytest

from grap_mcp.evidence import decisions


def _study():
    cases = {}
    for key, width, cold, west, cost in (
            ("reference", 400, False, False, 6), ("diverted", 401, True, True, 6),
            ("wide", 401, False, False, 5), ("cold", 400, True, False, 1),
            ("west", 400, False, True, 2), ("both", 401, False, True, 4)):
        cases[key] = dict(inputs=dict(width=width, cold=cold, west=west), cost=cost)
    return dict(question="Which parcels need review?", cases=cases,
                checks=[dict(base="reference", edit="wide", expect="hold")],
                models={"normal": dict.fromkeys(cases, "auto")})


def _read(key, value="auto", source=None):
    return dict(case=key, answer=value, source=source or key)


OBS = [_read("reference"), _read("diverted", "manual")]


def test_fits_the_smallest_exceptions_and_separates_entire_predictions():
    spec = _study()
    original = deepcopy(spec)
    result = decisions.analyze(spec, OBS, explain=True)
    assert spec == original and result["state"] == "conflict" and not result["survivors"]
    assert result["checks"][0]["verdict"] == "pending"
    discovery = result.pop("discovery")
    assert result == decisions.analyze(spec, OBS)
    assert discovery["state"] == "ambiguous"
    assert len(discovery["candidates"]) == 3
    for candidate in discovery["candidates"]:
        rule, = candidate["rules"]
        assert rule["model"] == "normal" and rule["corrected"] == ["diverted"]
        assert len(rule["conditions"]) == 1
        assert rule["before"] == "auto" and rule["after"] == "manual"
        assert candidate["answers"]["reference"] == "auto"
        assert candidate["answers"]["diverted"] == "manual"
    # Two candidates agree on the only requested effect. They still need a distinguishing test.
    plan = discovery["plan"]
    assert plan["state"] == "optimal" and plan["worst_cost"] == 3
    root = plan["steps"][0]
    assert root["case"] == "cold"
    assert plan["steps"][root["branches"]["auto"]]["case"] == "west"
    for candidate in discovery["candidates"]:
        step = root
        while "case" in step:
            answer = candidate["answers"][step["case"]]
            step = plan["steps"][step["branches"][answer]]
        assert step["hypothesis"] == candidate["id"]


def test_holdout_only_tests_frozen_forecasts_even_when_every_candidate_fails():
    spec = _study()
    initial = decisions.analyze(spec, OBS, explain=True)["discovery"]
    cold, west, wide = _read("cold"), _read("west", "manual"), _read("wide")
    after = decisions.analyze(spec, OBS, explain=True, holdout=[cold])["discovery"]
    assert len(after["survivors"]) == 2 and after["plan"]["steps"][0]["case"] == "west"
    tested = decisions.analyze(spec, OBS, explain=True, holdout=[cold, west])
    final = tested["discovery"]
    assert tested["state"] == "conflict" and final["state"] == "proposed"
    survivor, = [c for c in final["candidates"] if c["survives"]]
    assert survivor["answers"]["both"] == "manual"
    assert final["challenge"]["case"] == "both" and final["challenge"]["answer"] == "manual"
    assert final["challenge"]["control"] == "west"
    assert survivor["holdout"]["matched"] == [1, 2]
    refuted = decisions.analyze(spec, OBS, explain=True, holdout=[cold, _read("west"), wide])["discovery"]
    assert refuted["state"] == "refuted" and "plan" not in refuted
    for result in (after, final, refuted):
        for fitted, new in zip(initial["candidates"], result["candidates"], strict=True):
            for field in ("id", "answers", "rules", "fit_faults"):
                assert fitted[field] == new[field]
    # A new fit would find a conjunction. It must not be slipped into validation.
    revised = decisions.analyze(spec, OBS + [cold, _read("west"), wide], explain=True)["discovery"]
    assert all(len(c["rules"][0]["conditions"]) == 2 for c in revised["candidates"])


def test_expectations_and_inconclusive_results_never_supply_missing_answers():
    spec = _study()
    spec["cases"]["cold"]["expected"] = "unexpected"
    d = decisions.analyze(spec, OBS, explain=True, holdout=[_read("cold", None)])["discovery"]
    assert d["state"] == "ambiguous" and len(d["candidates"]) == 3
    assert all(c["holdout"]["inconclusive"] == [1] for c in d["candidates"])
    assert d["plan"]["control"] == "reference"
    with pytest.raises(ValueError, match="fresh"):
        decisions.analyze(spec, OBS, explain=True, holdout=[_read("west", source="diverted")])
    with pytest.raises(ValueError, match="holdout"):
        decisions.analyze(spec, OBS, holdout=[_read("west")])


def test_equivalent_conditions_yield_one_table_and_a_prospective_controlled_edit():
    spec = _study()
    # Among the listed parcels, west and cold are perfectly correlated.
    for key in ("cold", "west", "both"):
        del spec["cases"][key]
        del spec["models"]["normal"][key]
    d = decisions.analyze(spec, OBS + [_read("wide")], explain=True)["discovery"]
    only, = d["candidates"]
    assert len(only["rules"]) == 2 and "plan" not in d
    edit = d["contrast"]
    assert edit["base"] == "diverted" and edit["requires"] == "auto"
    assert sorted(edit["predictions"].values()) == ["auto", "manual"]
    start = spec["cases"][edit["base"]]["inputs"]
    assert [k for k in start if start[k] != edit["inputs"][k]] == [edit["field"]]
    assert all(edit["inputs"] != r["inputs"] for r in spec["cases"].values())


def test_scopes_and_unavailable_experiments_are_reported_without_picking_a_winner():
    spec = _study()
    for case in spec["cases"].values():
        case["cost"] = None
    d = decisions.analyze(spec, OBS, explain=True)["discovery"]
    assert d["plan"]["state"] == "inseparable" and d["plan"]["missing"]
    limited = decisions.analyze(spec, OBS, explain=True, budget=1)["discovery"]
    assert limited["state"] == "limited" and "candidates" not in limited
    assert decisions.analyze(spec, OBS[:1], explain=True)["discovery"]["state"] == "unneeded"
    bad = OBS + [_read("diverted", "auto", "other")]
    assert decisions.analyze(spec, bad, explain=True)["discovery"]["state"] == "inconsistent"
    wrong = OBS + [_read("cold", "quarantine")]
    assert decisions.analyze(spec, wrong, explain=True)["discovery"]["state"] == "no_match"
    del spec["models"]
    assert decisions.analyze(spec, OBS, explain=True)["discovery"]["state"] == "no_models"


def test_repeated_fresh_tests_and_shared_faults_under_partial_predictions():
    spec = _study()
    spec["uncertainty"] = dict(outcomes=["auto", "manual"], upper_bounds=[10], max_faults=1)
    del spec["models"]["normal"]["both"]
    bad = _read("diverted", {"low": 11, "high": 12}, "timer")
    first = decisions.analyze(spec, OBS + [OBS[-1]], explain=True)
    assert first["discovery"]["state"] == "unneeded"
    rows = OBS + [bad, _read("reference", "auto", "ref2")]
    d = decisions.analyze(spec, rows, explain=True)["discovery"]
    assert d["state"] == "ambiguous" and d["plan"]["worst_cost"] > 3
    same = [_read("cold", "manual", "X"), _read("west", "manual", "X")]
    after = decisions.analyze(spec, rows, explain=True, holdout=same)["discovery"]
    assert all(c["survives"] and c["faults"] == 1 for c in after["candidates"])
    lost = decisions.analyze(spec, rows, explain=True, holdout=same + [_read("cold", "manual", "Y")])
    assert all(c["survives"] == (c["answers"]["cold"] == "manual") for c in lost["discovery"]["candidates"])


def test_exhaustive_search_against_an_independent_oracle_with_correlated_readings():
    from itertools import combinations, product
    from random import Random

    rng = Random(421)
    inputs = list(product((False, True), (1, 2, 3)))
    keys = [f"p{i}" for i in range(len(inputs))]
    conditions = [{i for i, (b, _) in enumerate(inputs) if b == expected} for expected in [True, False]]
    for boundary in (1, 2):
        conditions.append({i for i, (_, n) in enumerate(inputs) if n <= boundary})
        conditions.append({i for i, (_, n) in enumerate(inputs) if n > boundary})
    fits = 0
    for _ in range(120):
        limit = rng.randrange(2)
        original = [rng.choice("AB") for _ in keys]
        rows = [(rng.randrange(len(inputs)), rng.choice("ABC"), rng.choice("abcdef")) for _ in range(6)]
        spec = dict(question="Did it change?", models={"m": dict(zip(keys, original))},
                    cases={k: dict(inputs=dict(enabled=b, level=n)) for k, (b, n) in zip(keys, inputs)},
                    uncertainty=dict(max_faults=limit, outcomes=list("ABC")))
        result = decisions.analyze(spec, [_read(keys[i], ans, src) for i, ans, src in rows],
                                   explain=True)["discovery"]

        def faults(values):
            return len({source for index, value, source in rows if values[index] != value})

        if faults(original) <= limit:
            assert result["state"] == "unneeded"
            continue
        scores = {}
        for length in range(3):
            for guard in combinations(conditions, length):
                selected = set(range(len(inputs))).intersection(*guard)
                for old, new in product("AB", "ABC"):
                    values = tuple(new if i in selected and v == old else v for i, v in enumerate(original))
                    n = faults(values)
                    if n <= limit:
                        scores[values] = min((n, length), scores.get(values, (99, 99)))
        if not scores:
            assert result["state"] in ("inconsistent", "no_match")
            continue
        fitted = {tuple(c["answers"][k] for k in keys) for c in result["candidates"]}
        assert fitted == {v for v in scores if scores[v] == min(scores.values())}
        fits += 1
    assert fits > 10


def test_typed_inputs_and_disjoint_numeric_intervals_are_preserved():
    spec = dict(question="Typed value?", cases={f"k{i}": dict(inputs={"v": v})
                                              for i, v in enumerate([False, 0, True, 1])},
                models={"fixed": dict.fromkeys(["k0", "k1", "k2", "k3"], "auto")})
    d = decisions.analyze(spec, [_read("k0", "manual"), _read("k1")], explain=True)["discovery"]
    assert d["candidates"][0]["rules"][0]["conditions"][0]["value"] is False
    spec["cases"] = {f"k{i}": dict(inputs={"v": i}) for i in range(4)}
    readings = [_read(f"k{i}", "manual" if 1 <= i <= 2 else "auto") for i in range(4)]
    d = decisions.analyze(spec, readings, explain=True)["discovery"]
    rule, = d["candidates"][0]["rules"]
    assert [(r["op"], r["value"]) for r in rule["conditions"]] == [(">", 0), ("<=", 2)]


def test_individually_plausible_cases_can_still_require_too_many_faulty_sources():
    spec = _study()
    spec["uncertainty"] = dict(outcomes=["auto", "manual"], max_faults=1)
    rows = [_read("reference", "manual", "X"), _read("reference", "auto", "Y"),
            _read("west", "manual", "Z"), _read("west", "auto", "W")]
    result = decisions.analyze(spec, rows, explain=True)
    assert result["discovery"]["state"] == "inconsistent"
    # One shared faulty source now suffices, without changing the model.
    rows[2]["source"] = "X"
    assert decisions.analyze(spec, rows, explain=True)["discovery"]["state"] == "unneeded"


def test_an_unseen_label_cannot_leak_into_a_global_replacement():
    spec = _study()
    holdout = [_read("reference", "new", "independent")]
    result = decisions.analyze(spec, OBS[1:], explain=True, holdout=holdout)["discovery"]
    assert result["state"] == "refuted"
    candidate, = result["candidates"]
    assert candidate["rules"][0]["conditions"] == []
    assert set(candidate["answers"].values()) == {"manual"}
    assert candidate["holdout"]["contradicted"] == [1]
