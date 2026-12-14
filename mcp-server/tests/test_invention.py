"""Experiments invented from explicit input domains, with no answers assumed for measurements."""

from copy import deepcopy

import pytest

from grap_mcp.evidence import investigation
from tests.test_investigation import observation, question


def _aliased():
    spec = question("diversion")
    keys = ["reference", "diverted", "wide"]
    spec["cases"] = {k: spec["cases"][k] for k in keys}
    spec["models"] = {"normal": dict.fromkeys(keys, "auto")}
    initial = [observation(key, "manual" if key == "diverted" else "auto", key) for key in keys]
    profile = dict(vary={"chilled": [False, True], "station": ["east", "west"]},
                   project={"normal": []}, cost=2)
    return spec, initial, profile


def test_invention_breaks_an_alias_then_checks_a_new_consequence():
    spec, initial, profile = _aliased()
    original = deepcopy((spec, initial, profile))
    closed = investigation.Session(spec, initial, budget=4).report()
    assert closed["state"] == "unconfirmed"
    assert len(closed["generations"][0]["proposals"][0]["rules"]) == 2

    study = investigation.Session(spec, initial, budget=4, invent=profile)
    assert (spec, initial, profile) == original
    first = study.report()["next"]
    assert first["case"] not in spec["cases"]
    assert first["purpose"] == "distinguish" and first["invention"]["separated_pairs"] == 1
    assert set(a[0] for a in first["forecast"].values()) == {"auto", "manual"}
    requests = []

    def station(request):
        assert request["case"] not in spec["cases"] and request["cost"] == 2
        requests.append(request)
        return observation(request["case"], "manual" if request["inputs"]["station"] == "west" else "auto",
                           request["id"])

    report = study.run(station)
    assert report["state"] == "resolved" and report["spent"] == 4
    assert [r["purpose"] for r in report["history"]] == ["distinguish", "challenge"]
    assert requests[0]["inputs"] != requests[1]["inputs"]
    assert len(report["assessment"]["checks"]) == 1
    assert report["invention"]["added"] == 5
    assert investigation.replay(study.journal()).report() == report


def _boundary(low=0, high=64, step=1):
    cases = {"start": dict(inputs={"zone": "blue", "size": low}),
             "end": dict(inputs={"zone": "blue", "size": high})}
    spec = dict(question="Where does handling change?", cases=cases)
    initial = [observation("start", "local", "first"), observation("end", "remote", "last")]
    design = dict(boundaries=[dict(base="start", edit="end", step=step, cost=2)])
    return spec, initial, design


def test_locate_every_switch_on_a_grid_in_six_experiments_without_creating_a_model():
    spec, initial, design = _boundary()
    for switch in range(1, 65):
        session = investigation.Session(spec, initial, budget=12, invent=design)
        assert session.request["inputs"] == {"zone": "blue", "size": 32}
        assert session.report()["next"]["forecast"] == {}
        report = session.run(lambda r: observation(r["case"], "local" if r["inputs"]["size"] < switch else "remote",
                                                   r["id"]))
        bound, = report["invention"]["boundaries"]
        assert report["state"] == "resolved" and bound["state"] == "located"
        assert bound["low"]["value"] == switch - 1 and bound["high"]["value"] == switch
        assert report["spent"] == 12 and len(report["history"]) == 6
        assert len(report["assessment"]["checks"]) == 1
        assert investigation.replay(session.journal()).report() == report


def test_large_range_is_lazy_and_can_find_a_nonmonotone_three_label_transition():
    spec, initial, design = _boundary(-2**28, 2**28, 2)
    session = investigation.Session(spec, initial, budget=60, invent=design)
    assert session.request["inputs"]["size"] == 0
    assert len(session.catalog()["cases"]) == 3

    def observe(request):
        size = request["inputs"]["size"]
        label = "local" if size < -4 or 4 <= size <= 10 else "other" if size <= 2 else "remote"
        return observation(request["case"], label, request["id"])

    report = session.run(observe)
    edge, = report["invention"]["boundaries"]
    assert edge["high"]["value"] - edge["low"]["value"] == 2
    assert edge["high"]["answer"] != edge["low"]["answer"]
    assert report["spent"] <= 56


def test_skip_excluded_points_and_honor_existing_case_cost_and_budget():
    spec, initial, design = _boundary(0, 8)
    spec["cases"]["locked"] = dict(inputs={"zone": "blue", "size": 4}, cost=None)
    spec["cases"]["expensive"] = dict(inputs={"zone": "blue", "size": 5}, cost=9)
    spec["checks"] = [dict(base="start", edit="end")]
    design["exclude"] = [dict(size=3, zone="blue")]
    session = investigation.Session(spec, initial, budget=2, invent=design)
    assert session.request["inputs"]["size"] == 2
    session.submit(session.request["id"], observation(session.request["case"], "local", "third"))
    assert session.report()["state"] == "budget"
    session.extend(2)
    assert session.request["inputs"]["size"] == 6
    assert investigation.replay(session.journal()).report() == session.report()


def test_projection_only_extends_observed_signatures_and_freezes_automatic_checks():
    from grap_mcp.evidence import invention

    cases = dict(a=dict(inputs=dict(tool="small", mode="a", temp=1), cost=None),
                 b=dict(inputs=dict(tool="large", mode="a", temp=1)),
                 c=dict(inputs=dict(tool="small", mode="b", temp=2)))
    spec = dict(question="Which tool?", cases=cases, models={"size": {"a": "x", "b": "y", "c": "x"}})
    profile = dict(vary={"tool": ["small", "large", "absent"], "mode": ["a", "b"]},
                   project={"size": ["tool"]}, cost=4, exclude=[dict(tool="large", mode="b")])
    expanded, info = invention.prepare(spec, profile)
    assert info == dict(added=3, existing=3, excluded=2, uncovered=4)
    assert expanded["checks"] == [dict(base="a", edit="b")]
    assert expanded["cases"]["a"]["cost"] is None
    for key, case in expanded["cases"].items():
        assert expanded["models"]["size"][key] == ("x" if case["inputs"]["tool"] == "small" else "y")
    profile["project"]["size"] = []
    with pytest.raises(ValueError, match="contradicts"):
        invention.prepare(spec, profile)


@pytest.mark.parametrize("bad", [
    {"project": {}}, {"project": {"normal": ["other"]}}, {"project": {"normal": "x"}},
    {"vary": {"station": ["east", "east"]}}, {"vary": {"zone": [0]}}, {"vary": {}},
    {"cost": False}, {"cost": 0}, {"exclude": [{}]}, {"exclude": [{"zone": "east"}]},
    {"injection": None}, {"vary": {"station": list(range(65)), "chilled": list(range(70))}},
])
def test_bad_profiles_are_rejected_before_sampling(bad):
    spec, initial, profile = _aliased()
    with pytest.raises(ValueError):
        investigation.Session(spec, initial, invent=dict(profile, **bad), budget=10)


def test_same_endpoint_answers_are_not_proof_of_a_constant_response():
    spec, initial, profile = _boundary()
    initial[1]["answer"] = "local"
    session = investigation.Session(spec, initial, invent=profile, budget=10)
    assert session.report()["state"] == "unbracketed"
    assert session.request is None


def test_never_skip_an_exclusion_even_if_the_only_remaining_step_would_finish():
    spec, initial, profile = _boundary(0, 2)
    profile["exclude"] = [dict(size=1)]
    session = investigation.Session(spec, initial, invent=profile, budget=10)
    assert not session.request and session.report()["state"] == "blocked"


def test_correlated_readings_cannot_create_an_endpoint_and_repeats_cost_money():
    spec, initial, profile = _boundary(0, 2)
    spec["uncertainty"] = dict(outcomes=["local", "remote"], max_faults=1)
    initial += [observation("start", "local", "start-repeat"), observation("end", "remote", "end-repeat")]
    session = investigation.Session(spec, initial, invent=profile, budget=8)
    q = session.request
    session.submit(q["id"], observation(q["case"], "local", "A"))
    assert session.request["case"] == q["case"] and session.request["id"] != q["id"]
    with pytest.raises(ValueError, match="fresh"):
        session.submit(session.request["id"], observation(q["case"], "local", "A"))
    session.submit(session.request["id"], observation(q["case"], "remote", "B"))
    assert session.report()["state"] == "waiting"
    session.submit(session.request["id"], observation(q["case"], "remote", "C"))
    assert session.report()["state"] == "resolved" and session.report()["spent"] == 6


def test_model_never_supplies_a_direct_anchor_and_no_guess_is_made_off_grid():
    spec, initial, profile = _boundary(0, 2)
    spec["models"] = dict(prior={"start": "local", "end": "remote"})
    session = investigation.Session(spec, initial[:1], invent=profile, budget=4)
    assert session.request["case"] == "end"
    assert session.report()["next"]["forecast"] == {"prior": ["remote"]}
    session.submit(session.request["id"], initial[-1])
    assert session.request["inputs"]["size"] == 1
    assert session.report()["next"]["forecast"] == {}
    session.submit(session.request["id"], observation(session.request["case"], "neither", "extra"))
    report = session.report()
    assert report["state"] == "resolved" and not report["generations"]
    assert report["history"][-1]["direct_only"] and len(report["assessment"]["observations"]) == 2


def test_invent_a_missing_cross_for_two_named_models_that_agree_on_all_listed_inputs():
    spec, initial, profile = _aliased()
    same = {r["case"]: r["answer"] for r in initial}
    spec["models"] = {"temperature": same, "location": dict(same)}
    profile["project"] = {"temperature": ["chilled"], "location": ["station"]}
    assert investigation.Session(spec, initial, budget=3).report()["state"] == "resolved"
    session = investigation.Session(spec, initial, budget=0, invent=profile)
    assert session.report()["state"] == "budget"
    session.extend(2)
    assert session.request is not None
    choice = session.report()["next"]
    assert choice["invention"]["previously_tied"] == 1
    assert choice["forecast"]["temperature"] != choice["forecast"]["location"]
    session.submit(session.request["id"], observation(choice["case"], choice["forecast"]["location"][0], "fresh"))
    report = session.report()
    assert report["state"] == "resolved" and report["assessment"]["survivors"] == ["location"]
    assert not report["generations"] and report["spent"] == 2


def test_select_an_accessible_bracket_when_the_shortest_one_is_blocked():
    spec, initial, profile = _boundary(0, 10)
    spec["cases"]["middle"] = dict(inputs={"zone": "blue", "size": 2})
    initial.append(observation("middle", "other", "third"))
    profile["exclude"] = [dict(size=1)]
    session = investigation.Session(spec, initial, budget=6, invent=profile)
    assert session.request["inputs"]["size"] == 6


def test_boundary_readings_share_the_same_fault_allowance_across_probes():
    spec, initial, profile = _boundary(0, 4)
    spec["uncertainty"] = dict(outcomes=["local", "remote"], max_faults=1)
    initial += [observation("start", "local", "start-repeat"), observation("end", "remote", "end-repeat")]
    session = investigation.Session(spec, initial, invent=profile, budget=12)
    for size, label in [(2, "local"), (2, "remote"), (2, "remote"), (1, "local"), (1, "remote")]:
        q = session.request
        assert q["inputs"]["size"] == size
        session.submit(q["id"], observation(q["case"], label, q["id"]))
    assert session.report()["state"] == "conflict"
    assert investigation.replay(session.journal()).report() == session.report()


def test_invention_can_create_the_first_controlled_comparison():
    spec, initial, profile = _aliased()
    spec.pop("checks")
    del spec["cases"]["wide"], spec["models"]["normal"]["wide"]
    # Hold the width constant. Only station and temperature vary together.
    spec["cases"]["diverted"]["inputs"]["width_mm"] = 400
    same = {r["case"]: r["answer"] for r in initial[:2]}
    spec["models"] = {"temperature": same, "location": dict(same)}
    profile["project"] = {"temperature": ["chilled"], "location": ["station"]}
    with pytest.raises(ValueError, match="no single input change"):
        investigation.Session(spec, initial[:2], budget=2)
    session = investigation.Session(spec, initial[:2], budget=2, invent=profile)
    assert session.report()["invention"]["added"] == 2
    assert len(session.report()["assessment"]["checks"]) == 4
    request = session.request
    assert request and request["case"] not in spec["cases"]
    assert session.report()["next"]["invention"]["previously_tied"] == 1
    answer = session.report()["next"]["forecast"]["location"][0]
    session.submit(request["id"], observation(request["case"], answer, "new"))
    assert session.report()["state"] == "resolved"
    assert investigation.replay(session.journal()).report() == session.report()
