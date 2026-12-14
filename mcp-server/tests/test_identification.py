"""Active identification uses only reset runs requested so far."""

from copy import deepcopy
from itertools import product

import pytest

from grap_mcp.evidence import identification


def profile(bound=3):
    return dict(question="When does a queue defer work?", max_states=bound, reset_cost=2,
                inputs=dict(retry=dict(event="retry", after_us=5, cost=1),
                            submit=dict(event="submit", after_us=10, cost=2)))


def queue(inputs):
    retries, outputs = 0, []
    for key in inputs:
        outputs.append(int(key == "submit" and retries == 2))
        retries = min(2, retries + 1) if key == "retry" else 0
    return outputs


def measure(request):
    assert set(request) == {"id", "inputs", "steps", "cost"}
    return dict(source=request["id"], outputs=queue(request["inputs"]))


def test_discover_repeat_sensitive_behavior_from_no_supplied_models_or_evidence():
    session = identification.Session(profile(), budget=500)
    report = session.run(measure)
    assert report["state"] == "identified"
    assert report["lower_bound"] == report["max_states"] == 3
    assert len(report["distinctions"]) == 3
    assert any(len(p["suffix"]) == 2 for p in report["distinctions"])
    trials = report["history"]
    assert any(t.get("mismatch") for t in trials)
    assert len({tuple(t["inputs"]) for t in trials}) == len(trials)
    assert report["spent"] == sum(t["cost"] for t in trials)
    for words in product(("retry", "submit"), repeat=9):
        assert identification.predict(report["model"], words) == queue(words)
    assert identification.replay(session.journal()).report() == report


def test_a_stronger_assumption_can_hide_a_late_change_then_be_challenged():
    session = identification.Session(profile(2), budget=500)
    early = session.run(measure)
    assert early["state"] == "identified" and early["lower_bound"] == 1
    assert identification.predict(early["model"], ["retry", "retry", "submit"])[-1] == 0
    session.raise_bound(3)
    report = session.run(measure)
    assert report["state"] == "identified" and report["lower_bound"] == 3
    assert report["history"][:len(early["history"])] == early["history"]
    assert identification.replay(session.journal()).report() == report


def test_measured_lower_bound_can_disprove_the_profile():
    initial = [dict(inputs=list(w), outputs=queue(w), source=str(i)) for i, w in
               enumerate(product(("retry", "submit"), repeat=4))]
    session = identification.Session(profile(2), initial, budget=0)
    report = session.report()
    assert report["state"] == "bound_exceeded" and report["lower_bound"] == 3
    assert "model" not in report and len(report["distinctions"]) == 3
    session.raise_bound(3)
    assert session.run(measure)["state"] in ("budget", "identified")


def test_budget_pause_request_binding_exact_clocks_and_invalid_readings():
    session = identification.Session(profile(), budget=2)
    assert session.report()["state"] == "budget" and not session.request
    session.extend(8)
    q = session.request
    assert q["steps"] == [dict(event="retry", us=5)] and q["cost"] == 3
    journal = session.journal()
    for bad in ([], [0, 0], ["1"], [True], [2**31]):
        with pytest.raises(ValueError):
            session.submit(q["id"], bad, source="run")
    assert session.journal() == journal
    session.submit(q["id"], [0], source="run")
    with pytest.raises(ValueError, match="request"):
        session.submit(q["id"], [0], source="new")
    with pytest.raises(ValueError, match="source"):
        session.submit(session.request["id"], [0], source="run")
    assert session.report()["spent"] == 3
    tampered = deepcopy(session.journal())
    tampered["profile"]["inputs"]["retry"]["after_us"] = 4
    with pytest.raises(ValueError, match="request"):
        identification.replay(tampered)


def test_same_prefix_disagreement_stops_without_inventing_more_states():
    first = dict(inputs=["retry", "submit"], outputs=[0, 0], source="bench")
    second = dict(inputs=["retry"], outputs=[1], source="replay")
    session = identification.Session(profile(), [first, second], budget=200)
    report = session.report()
    assert report["state"] == "conflict" and not session.request
    assert report["conflict"]["inputs"] == ["retry"]
    assert report["conflict"]["sources"] == ["bench", "replay"]


def test_certificate_checks_behavior_and_required_continuations_without_the_planner():
    from grap_mcp.evidence import identification_proof

    study = identification.Session(profile(4), budget=500)
    study.run(measure)
    certificate = study.certificate()
    result = identification_proof.verify(certificate)
    assert result["states"] == 3 and result["max_states"] == 4
    assert result["transitions"] > 6 and result["pairs"] == 3
    assert study.report()["verification"] == result
    for change in ("table", "access", "separation", "measurement", "coverage", "overclaim"):
        bad = deepcopy(certificate)
        if change == "table":
            bad["model"][0]["submit"]["to"] = 2
        if change == "access":
            bad["access"][1] = []
        if change == "separation":
            bad["distinctions"].pop()
        if change == "measurement":
            bad["runs"][0]["outputs"][0] += 1
        if change == "coverage":
            bad["runs"].pop()
        if change == "overclaim":
            bad["profile"]["max_states"] += 1
        with pytest.raises(ValueError):
            identification_proof.verify(bad)


def test_all_binary_two_state_machines_agree_with_the_learned_model_on_the_product():
    for table in product(product(range(2), range(2)), repeat=4):
        def simulate(request):
            state, outputs = 0, []
            for key in request["inputs"]:
                state, value = table[2 * state + int(key == "submit")]
                outputs.append(value)
            return dict(outputs=outputs, source=request["id"])

        study = identification.Session(profile(2), budget=300)
        report = study.run(simulate)
        assert report["state"] == "identified"
        pending, seen = [(0, 0)], set()
        while pending:
            pair = actual, inferred = pending.pop()
            if pair in seen:
                continue
            seen.add(pair)
            for i, key in enumerate(("retry", "submit")):
                new, value = table[2 * actual + i]
                edge = report["model"][inferred][key]
                assert edge["output"] == value
                pending.append((new, edge["to"]))
        assert len({q for _, q in seen}) == len(report["model"])


def test_search_limit_still_preserves_the_measured_lower_bound(monkeypatch):
    from grap_mcp.evidence import identification_search

    session = identification.Session(profile(), budget=500)
    while session.report()["lower_bound"] < 3:
        q = session.request
        session.submit(q["id"], **measure(q))
    monkeypatch.setattr(identification_search, "MAX_WORK", 1)
    q = session.request
    session.submit(q["id"], **measure(q))
    report = session.report()
    assert report["state"] == "limited" and report["lower_bound"] == 3
    assert len(report["distinctions"]) == 3 and not session.request


def test_repeated_input_mismatch_is_charged_and_keeps_both_sources():
    session = identification.Session(profile(), budget=500)
    while len(session.request["inputs"]) == 1:
        q = session.request
        session.submit(q["id"], **measure(q))
    q = session.request
    before = session.report()
    session.submit(q["id"], [1, 0], source="different-reset")
    report = session.report()
    assert report["spent"] == before["spent"] + q["cost"] and report["state"] == "conflict"
    assert report["conflict"]["sources"] == [before["history"][0]["source"], "different-reset"]
    assert identification.replay(session.journal()).report() == report


def test_ambiguous_destinations_require_a_measured_continuation_when_a_long_run_refutes_the_table():
    seed = dict(source="long", inputs=["retry", "retry", "submit"], outputs=[0, 0, 1])
    session = identification.Session(profile(), [seed], budget=200)
    report = session.run(measure)
    assert report["state"] == "identified"
    repair = next(t for t in report["history"] if t["purpose"] == "refine")
    assert repair["counterexample"] == seed["inputs"] and repair["counterexample_source"] == "long"
    assert repair["source"] != "long"
    assert repair["inputs"] == ["retry", "submit"]


def test_prefer_measured_distinctions_that_are_cheaper_to_repeat():
    plan = profile(1)
    plan["inputs"]["submit"]["cost"] = 20
    initial = [dict(inputs=["retry"] * 3, outputs=[0, 0, 1], source="cheap"),
               dict(inputs=["submit"], outputs=[0], source="reset"),
               dict(inputs=["retry", "submit"], outputs=[0, 1], source="expensive")]
    study = identification.Session(plan, initial, budget=0)
    assert study.report()["state"] == "bound_exceeded"
    pair, = study.report()["distinctions"]
    assert pair["suffix"] == ["retry", "retry"]


def test_separation_requests_show_both_expected_answers_only_in_the_review():
    study = identification.Session(profile(), budget=500)
    while study.report()["next"]["purpose"] != "separate":
        q = study.request
        study.submit(q["id"], **measure(q))
    assert "predictions" not in study.request
    assert sorted(study.report()["next"]["predictions"]) == [0, 1]


@pytest.mark.parametrize("bad", [
    {"max_states": True}, {"max_states": 0}, {"max_states": 9}, {"reset_cost": -1},
    {"inputs": {}}, {"inputs": {"a": dict(event="unknown", after_us=0, cost=0)}},
    {"inputs": {"a": dict(event="x", after_us=0, cost=True)}},
    {"inputs": {"a": dict(event="x", after_us=0, cost=2), "b": dict(event="x", after_us=0, cost=1)}},
    {"inputs": {"a": dict(event="x", after_us=2**64, cost=1)}},
    {"inputs": {"a": dict(event="bad name", after_us=0, cost=1)}}, {"suggested_model": {}},
])
def test_bad_profiles_fail_before_any_measurement(bad):
    with pytest.raises(ValueError):
        identification.Session(dict(profile(), **bad), budget=500)


def test_partial_coverage_and_run_limits_never_publish_the_full_claim(monkeypatch):
    partial = identification.Session(profile(3), budget=27)
    report = partial.run(measure)
    assert report["state"] == "budget" and report["verified_through"] == 2
    assert "model" not in report
    with pytest.raises(ValueError, match="incomplete"):
        partial.certificate()
    monkeypatch.setattr(identification, "MAX_RUNS", 6)
    capped = identification.Session(profile(3), budget=500)
    report = capped.run(measure)
    assert report["state"] == "limited" and report["spent"] == 27 and not capped.request


def test_measurement_provider_cannot_mutate_the_pending_inputs_or_see_predictions():
    session = identification.Session(profile(1), budget=7)

    def mutate(request):
        request["inputs"].clear()
        request["steps"][0]["us"] = 0
        request["cost"] = 0
        return None

    trial = session.request
    assert session.run(mutate)["state"] == "waiting"
    assert session.request == trial and not session.journal()["events"]
    report = session.run(measure)
    assert report["state"] == "identified" and report["spent"] == 7
    report["model"].clear()
    assert session.report()["model"]
