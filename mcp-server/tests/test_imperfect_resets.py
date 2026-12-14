"""Audit an in-band restart without assuming that it clears history."""

from copy import deepcopy
from itertools import product

import pytest

from grap_mcp.evidence import identification, identification_proof


def profile(faults=1):
    return dict(question="Does the pending flag survive a restart?", reset_cost=2, max_states=2,
                inputs={k: dict(event=k, after_us=10, cost=1) for k in ("set", "read", "restart")},
                resets=dict(test=["restart"], max_faults=faults))


def simulate(keys, behavior="retains"):
    flag, outputs = 0, []
    for key in keys:
        outputs.append(flag if key == "read" else 0)
        if key == "set":
            flag = 1
        elif key == "read":
            flag = 0
        elif behavior != "retains":
            flag = int(behavior == "reinitializes")
    return outputs


def run(study, behavior="retains", noisy=False):
    corrupted = False

    def measure(request):
        nonlocal corrupted
        assert set(request) == {"id", "steps", "inputs", "cost"}
        result = simulate(request["inputs"], behavior)
        if noisy and not corrupted and len(request["inputs"]) == 3 and request["inputs"][-2:] == ["restart", "read"]:
            corrupted = True
            result[-1] ^= 1
            return dict(outputs=result, source="interference")
        return dict(outputs=result, source=request["id"])

    return study.run(measure)


@pytest.mark.parametrize("behavior", ["retains", "restores", "reinitializes"])
def test_restart_is_an_input_whose_effect_is_learned_even_with_one_wrong_measurement(behavior):
    study = identification.Session(profile(), budget=400)
    report = run(study, behavior, noisy=True)
    assert report["state"] == "identified" and report["lower_bound"] == 2
    audit = report["resets"]["restart"]
    assert audit["effect"] == behavior
    assert report["verification"]["excluded_sources"] == ["interference"]
    assert report["verification"]["effects"] == {"restart": behavior}
    assert report["verification"]["fault_limit"] == 1
    assert identification_proof.verify(study.certificate()) == report["verification"]
    assert any(t["purpose"] == "reset_probe" for t in report["history"])
    assert audit["recovery"]["inputs"] == ([] if behavior == "restores" else ["read"])
    if behavior == "retains":
        witness = audit["witness"]
        assert witness["suffix"] == ["read"]
        assert {a["output"] for a in witness["arms"]} == {0, 1}
        assert all(len(a["sources"]) >= 2 and "interference" not in a["sources"] for a in witness["arms"])
    else:
        assert "witness" not in audit
    for keys in product(profile()["inputs"], repeat=5):
        assert identification.predict(report["model"], keys) == simulate(keys, behavior)
    assert identification.replay(study.journal()).report() == report


def test_a_direct_contrast_survives_a_budget_stop_without_claiming_universal_erasure():
    study = identification.Session(profile(), budget=0)
    while study.report()["resets"]["restart"]["effect"] == "unresolved":
        report = study.report()
        assert report["state"] == "budget"
        study.extend(report["next"]["cost"])
        run(study)
    report = study.report()
    assert report["state"] == "budget" and "model" not in report
    assert report["resets"]["restart"]["witness"]["suffix"] == ["read"]


def test_fault_allowance_counts_whole_sources_across_all_histories():
    one = dict(source="A", inputs=["set", "read"], outputs=[1, 0])
    rows = [one, dict(source="B", inputs=["set", "read"], outputs=[0, 1])]
    study = identification.Session(profile(), rows, budget=400)
    assert run(study)["verification"]["excluded_sources"] == ["A"]
    rows += [dict(source=str(i), inputs=["read"], outputs=[i]) for i in [0, 1]]
    impossible = identification.Session(profile(), rows, budget=400)
    assert impossible.report()["state"] == "conflict" and not impossible.request


def test_independent_checker_rejects_weakened_support_and_a_forged_exclusion():
    study = identification.Session(profile(), budget=400)
    run(study, noisy=True)
    proof = study.certificate()
    bad = deepcopy(proof)
    bad["profile"]["resets"]["max_faults"] += 1
    with pytest.raises(ValueError):
        identification_proof.verify(bad)
    bad = deepcopy(proof)
    bad["excluded_sources"] = []
    with pytest.raises(ValueError):
        identification_proof.verify(bad)


def unknown(faults=1):
    p = profile(faults)
    del p["max_states"]
    p["resets"].update(start="unknown", depth=1)
    return p


def test_a_free_running_system_needs_no_clean_start_to_disprove_erasure():
    study = identification.Session(unknown(), budget=400)
    seen = []

    def collect(request):
        keys = request["inputs"]
        assert keys.count("restart") == 2
        seen.append(keys)
        return dict(outputs=simulate(keys), source=request["id"])

    report = study.run(collect)
    assert report["state"] == "retention_detected" and "model" not in report
    assert ["restart", "read", "set", "restart", "read"] in seen
    witness = report["resets"]["restart"]["witness"]
    assert witness["suffix"] == ["read"] and all(len(a["sources"]) == 2 for a in witness["arms"])
    assert identification.replay(study.journal()).report() == report
    with pytest.raises(ValueError):
        study.certificate()


def test_single_noisy_run_or_identical_followups_never_certify_a_reset():
    initial = [dict(inputs=["restart", "read"] * 4, outputs=[0, 0, 0, 1] * 2, source="one")]
    study = identification.Session(unknown(), initial, budget=400)
    report = run(study, "restores")
    assert report["state"] == "inconclusive" and "model" not in report
    assert report["resets"]["restart"]["effect"] == "unresolved"


def test_varying_acknowledgement_is_not_persistent_state():
    cases = [dict(inputs=["restart", "read"], outputs=[i, 0], source=str(i)) for i in [0, 1]]
    study = identification.Session(unknown(0), cases, budget=0)
    assert study.report()["state"] == "budget"
    assert study.report()["resets"]["restart"]["effect"] == "unresolved"


def test_restart_output_may_depend_on_state_even_when_the_next_state_is_always_clean():
    study = identification.Session(profile(0), budget=300)

    def acknowledge(request):
        flag, outputs = 0, []
        for key in request["inputs"]:
            outputs.append(flag if key in ("restart", "read") else 0)
            flag = int(key == "set")
        return {"source": request["id"], "outputs": outputs}

    report = study.run(acknowledge)
    assert report["state"] == "identified" and report["resets"]["restart"]["effect"] == "restores"
    assert len({row["restart"]["output"] for row in report["model"]}) == 2


def test_two_reset_types_and_no_return_sequence_from_an_irreversible_state():
    p = profile(0)
    p["inputs"]["seal"] = dict(event="seal", after_us=10, cost=2)
    p["resets"]["test"].append("seal")
    study = identification.Session(p, budget=400)

    def latch(request):
        value, outputs = 0, []
        for key in request["inputs"]:
            outputs.append(value if key == "read" else 0)
            if key in ("set", "seal"):
                value = 1
        return dict(outputs=outputs, source=request["id"])

    report = study.run(latch)
    assert report["verification"]["effects"] == dict(restart="retains", seal="reinitializes")
    assert all(f["recovery"] is None for f in report["resets"].values())


def test_overly_small_bound_cannot_ignore_unconfirmed_but_incompatible_long_runs():
    p = dict(profile(1), max_states=1)
    initial = [dict(inputs=keys, outputs=simulate(keys), source=str(i))
               for i, keys in enumerate([["set", "read"], ["set", "set", "read"]])]
    study = identification.Session(p, initial, budget=400)
    report = run(study)
    assert report["state"] == "bound_exceeded" and "model" not in report
    assert report["incompatible_sources"] == ["0", "1"]
    study.raise_bound(2)
    assert run(study)["state"] == "identified"


@pytest.mark.parametrize("bad", [
    {}, {"test": [], "max_faults": 0}, {"test": ["absent"], "max_faults": 1},
    {"test": ["set", "set"], "max_faults": 0}, {"test": ["set"], "max_faults": 4},
    {"test": ["read"], "max_faults": False}, {"test": ["set"], "max_faults": 0, "depth": 2},
    {"test": ["read"], "max_faults": 1, "start": "unknown", "depth": 1},
])
def test_ambiguous_or_invalid_restart_settings_are_rejected(bad):
    with pytest.raises(ValueError):
        identification.Session(dict(profile(), resets=bad), budget=50)
