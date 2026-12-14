"""Predict alternative mechanisms before asking for a measurement."""

from copy import deepcopy
from itertools import product
from random import Random

import pytest

from grap_mcp.evidence import explanation, identification, identification_files, mechanism_probes
from grap_mcp.evidence.change_mechanisms import Machine
from grap_mcp.evidence.investigation_files import read_json
from tests.test_decisions_cli import ROOT


P = ROOT / "examples"
FIXTURE = {"load_one": dict(state=1, cost=6, instruction="Set the counter to one independently.")}


def queue():
    folder = P / "identification"
    learner = identification.Session(read_json(folder / "queue.json"), budget=84)
    identification_files.continue_study(learner, None, [folder / "queue.csv"])
    cert = learner.certificate()
    runs = list(identification_files._runs(cert["profile"], [P / "learning-under-change" / name
                                                           for name in ("early.csv", "later.csv")]))
    return cert, runs


def answer(study, values, source="test"):
    study.submit(study.request["id"], values, source=source)


def test_one_trial_separates_changed_preparation_from_changed_rules():
    cert, runs = queue()
    study = explanation.Session(cert, runs, max_faults=1, budget=15)
    report = study.report()
    assert len(report["survivors"]) == 4 and len(report["groups"]) == 3
    assert {m["edit"]["kind"] for m in report["candidates"]} == {"start", "output", "destination"}
    assert report["next"]["worst_cost"] == 7
    assert study.request["inputs"] == ["submit", "retry", "submit"]
    assert study.request["preparation"] == "default"
    assert study.request["steps"] == [dict(event="submit", us=10), dict(event="retry", us=15),
                                      dict(event="submit", us=25)]
    for candidate in report["candidates"]:
        assert candidate["after"] == [2, 4] and candidate["faults"] == 1
    answer(study, [0, 0, 1])
    report = study.report()
    assert report["state"] == "equivalent" and len(report["survivors"]) == 2
    assert report["suggestion"]["state"] == 1 and report["suggestion"]["inputs"] == ["submit"]
    assert not study.request
    study.add_fixtures(FIXTURE)
    assert study.request["preparation"] == "load_one" and study.request["cost"] == 8
    answer(study, [1], "independent")
    report = study.report()
    assert report["state"] == "isolated" and report["spent"] == 15
    winner, = [c for c in report["candidates"] if c["id"] in report["survivors"]]
    assert winner["edit"] == dict(kind="output", state=1, input="submit", before=0, after=1)
    assert explanation.replay(study.journal()).report() == report
    assert (cert, runs) == queue()


def test_preserve_disjoint_boundary_costs_and_reject_a_second_bad_run():
    study = explanation.Session(*queue(), max_faults=1, budget=15)
    answer(study, [0, 3, 0])
    report = study.report()
    assert report["state"] == "no_match" and not report["survivors"]
    assert report["history"][0]["remaining"] == []


def test_new_failure_requires_an_independent_confirmation_against_the_frozen_table():
    study = explanation.Session(*queue(), max_faults=1, budget=7)
    answer(study, [0, 0, 0])
    assert study.report()["state"] == "budget"
    study.extend(5)
    assert study.request["inputs"] == ["retry", "submit"]
    assert study.report()["next"]["purpose"] == "confirm"
    answer(study, [0, 1], "repeat")
    assert study.report()["state"] == "isolated"
    assert study.report()["support"] == ["repeat"]


def test_do_not_attribute_a_stationary_model_gap_or_a_return_to_baseline():
    cert, runs = queue()
    assert explanation.Session(cert, runs[:4], max_faults=1, budget=20).report()["state"] == "stationary_possible"
    reverted = [dict(r, source="again-" + r["source"]) for r in runs[:2]]
    result = explanation.Session(cert, runs + reverted, max_faults=1, budget=20).report()
    assert result["state"] == "original_possible"
    assert not result["survivors"] and "next" not in result


def test_restart_edit_requires_new_controls_and_repeats_under_one_fault():
    folder = P / "imperfect-resets"
    learner = identification.Session(read_json(folder / "flag.json"), budget=117)
    identification_files.continue_study(learner, None, [folder / "retained.csv"])
    runs = [dict(source=str(i), inputs=["set", "restart", "read"], outputs=[0, 0, int(i < 2)]) for i in range(5)]
    study = explanation.Session(learner.certificate(), runs, max_faults=1, budget=17)
    assert study.request["inputs"] == ["set", "read"]
    assert study.report()["next"]["worst_cost"] == 12
    answer(study, [0, 1], "first")
    answer(study, [0, 1], "second")
    assert study.report()["next"]["purpose"] == "confirm"
    assert study.request["inputs"] == ["set", "restart", "read"]
    answer(study, [1, 0, 1], "bad")
    assert study.report()["state"] == "budget"
    study.extend(1)
    answer(study, [0, 0, 0], "third")
    final = study.report()
    assert final["state"] == "isolated" and final["support"] == ["third"]
    selected, = [c for c in final["candidates"] if c["id"] in final["survivors"]]
    assert selected["after"] == [2]  # the bad fresh run rules out both outer cuts
    assert selected["edit"] == dict(kind="destination", state=1, input="restart", before=1, after=0)


def test_outside_the_single_edit_family_and_arbitrary_integer_outputs():
    cert, _ = queue()
    run = dict(inputs=["retry", "submit"], outputs=[-77, -78], source="unexpected")
    study = explanation.Session(cert, [run], max_faults=0, budget=10)
    assert study.report()["state"] == "no_match"
    run["outputs"][1] = 0
    study = explanation.Session(cert, [run], max_faults=0, budget=10)
    assert study.report()["next"]["purpose"] == "confirm"
    answer(study, [-77])
    assert study.report()["state"] == "isolated"


def test_replay_guards_and_blind_request_ownership():
    cert, runs = queue()
    study = explanation.Session(cert, runs, max_faults=1, budget=7)
    before = study.journal()
    for source in ("field-03", "queue-01"):
        with pytest.raises(ValueError, match="fresh"):
            answer(study, [0, 0, 1], source)
    with pytest.raises(ValueError, match="outstanding"):
        study.submit("stale", [0], source="unused")
    with pytest.raises(ValueError, match="output"):
        answer(study, [1])
    with pytest.raises(ValueError, match="equivalent"):
        study.add_fixtures(FIXTURE)

    def blind(request):
        assert set(request) == {"inputs", "steps", "id", "cost", "preparation"}
        request["inputs"].clear()
        request["steps"].clear()
        return None

    study.run(blind)
    assert study.journal() == before and study.request["inputs"]
    answer(study, [0, 0, 1])
    bad = study.journal()
    bad["events"][0]["request"] = "stale"
    with pytest.raises(ValueError, match="outstanding"):
        explanation.replay(bad)


@pytest.mark.parametrize("fixtures", [{}, {"default": FIXTURE["load_one"]},
    {"a": dict(FIXTURE["load_one"], state=3)}, {"a": dict(FIXTURE["load_one"], cost=True)},
    {"a": dict(FIXTURE["load_one"], instruction="")}, {"a": FIXTURE["load_one"], "b": FIXTURE["load_one"]}])
def test_require_valid_independent_preparations(fixtures):
    with pytest.raises(ValueError):
        explanation.Session(*queue(), max_faults=1, budget=8, fixtures=fixtures)


def test_limited_work_never_implies_equivalence(monkeypatch):
    monkeypatch.setattr(mechanism_probes, "MAX_WORK", 1)
    study = explanation.Session(*queue(), max_faults=1, budget=100)
    assert study.report()["state"] == "limited" and not study.request


def test_product_search_matches_all_timed_words_in_a_bounded_menu(monkeypatch):
    """Independently enumerate each resulting split, including nonuniform costs."""
    rng = Random(141)
    menu = {"fast": {"cost": 1}, "slow": {"cost": 4}}
    preparations = {"default": dict(cost=1, state=None), "pinned": dict(cost=0, state=1)}
    monkeypatch.setattr(mechanism_probes, "MAX_LENGTH", 5)
    for _ in range(60):
        models = [Machine([{k: dict(to=rng.randrange(3), output=rng.randrange(2)) for k in menu}
                           for _ in range(3)], rng.randrange(3)) for _ in range(4)]
        expected = {}
        for length in range(1, 6):
            for word in product(menu, repeat=length):
                for name, setup in preparations.items():
                    answers = [m.forecast(word, setup["state"]) for m in models]
                    partition = tuple(answers.index(v) for v in answers)
                    if len(set(partition)) == 1:
                        continue
                    cost = setup["cost"] + sum(menu[k]["cost"] for k in word)
                    trial = cost, length, name, word
                    expected[partition] = min(expected.get(partition, trial), trial)
        actual = {}
        for (length, name, word), (cost, ids) in mechanism_probes._experiments(models, preparations, menu).items():
            actual[tuple(ids.index(i) for i in ids)] = cost, length, name, word
        assert actual == expected


def test_equivalence_matches_pairwise_reachability_including_hidden_states():
    rng = Random(41)
    keys = "xy"

    def different(a, b, pinned):
        pending = [(a.start, b.start)] + ([(1, 1)] if pinned else [])
        visited = set()
        while pending:
            i, j = pending.pop()
            if (i, j) in visited:
                continue
            visited.add((i, j))
            for key in keys:
                left, right = a.rows[i][key], b.rows[j][key]
                if left["output"] != right["output"]:
                    return True
                pending.append((left["to"], right["to"]))
        return False

    for _ in range(40):
        rows = [{k: dict(output=rng.randrange(2), to=rng.randrange(3)) for k in keys} for _ in range(3)]
        models = [Machine(rows, i) for i in range(3)]
        for i in range(3):
            alternative = deepcopy(rows)
            alternative[i]["x"]["output"] ^= 1
            models.append(Machine(alternative))
        for pinned in (False, True):
            starts = dict(default=dict(state=None))
            if pinned:
                starts.update(FIXTURE)
            groups = mechanism_probes.groups(dict(enumerate(models)), starts)
            for i, j in product(range(len(models)), repeat=2):
                together = any(i in g and j in g for g in groups)
                assert together != different(models[i], models[j], pinned)


def test_partial_budget_finds_affordable_split_and_can_resume():
    study = explanation.Session(*queue(), max_faults=1, budget=4)
    assert study.request["cost"] == 4 and "partial" in study.report()["next"]
    answer(study, [0])
    assert study.report()["state"] == "budget"
    study.extend(20)
    assert study.request and explanation.replay(study.journal()).report() == study.report()


def test_confirmation_search_limit_is_an_explicit_stop(monkeypatch):
    cert, _ = queue()
    monkeypatch.setattr(mechanism_probes, "MAX_WORK", 1)
    run = dict(inputs=["retry"], outputs=[9], source="different")
    report = explanation.Session(cert, [run], max_faults=0, budget=50).report()
    assert report["state"] == "limited"
