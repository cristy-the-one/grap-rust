"""Separate rejected predictions from changes in measured behavior."""

from itertools import combinations, product

import pytest

from grap_mcp.evidence import change_points, changes, identification, identification_proof


def run(source, values, inputs=None):
    return dict(source=source, inputs=inputs or ["x"] * len(values), outputs=list(values))


def baseline(**options):
    menu = {k: dict(event="press", after_us=i, cost=1) for i, k in enumerate("xy", 1)}
    profile = dict(question="Did the response change?", max_states=1, inputs=menu, reset_cost=2, **options)
    study = identification.Session(profile, budget=90)
    study.run(lambda r: dict(source=r["id"], outputs=[0] * len(r["inputs"])))
    return study.certificate()


def test_a_whole_acquisition_costs_one_fault_even_if_every_step_is_wrong():
    report = changes.analyze(baseline(), [run("bad", [4, 3, 5]), run("ok", [0])], max_faults=1)
    assert report["state"] == "noise_possible"
    assert report["history"][0]["mismatch"] == dict(step=1, predicted=0, observed=4, measured=True)
    assert report["minimum_changes"] == 0
    assert report["example"]["excluded"] == ["bad"]
    assert report["model_rejected_at"] is None
    assert report["stationarity_rejected_at"] is None


def test_repeated_error_on_an_untested_continuation_can_be_a_model_gap():
    recent = [run("b", [0, 1]), run("a", [0, 1])]
    report = changes.analyze(baseline(), recent, max_faults=1)
    assert report["state"] == "model_gap_possible"
    assert report["model_rejected_at"] == 2 and report["stationarity_rejected_at"] is None
    assert not report["history"][0]["mismatch"]["measured"]
    # Repeating the event at a different gap selects a different history.
    recent.append(run("c", [0, 0], ["x", "y"]))
    assert changes.analyze(baseline(), recent)["minimum_changes"] == 0
    recent.append(run("d", [0, 0, 0]))
    report = changes.analyze(baseline(), recent)
    assert report["stationarity_rejected_at"] == 4
    assert report["boundaries"] == [[2, 3]]
    assert report["current_from"] == 4


def test_keep_all_plausible_windows_and_distinguish_detection_from_occurrence():
    recent = [run(str(n), [v]) for n, v in enumerate([0, 0, 1, 0, 1, 1])]
    report = changes.analyze(baseline(), recent, max_faults=1)
    assert report["state"] == "change_required"
    assert report["minimum_changes"] == 1
    assert report["boundaries"] == [[2, 4]]  # the gap after 3 cannot work
    assert report["stationarity_rejected_at"] == 5
    assert report["current_from"] == 5
    assert report["sensitivity"] == [3, 1]
    assert report["example"]["cuts"] == [2]
    assert report["example"]["excluded"] == ["3"]
    pair, = report["example"]["contrasts"]
    assert pair["inputs"] == ["x"] and pair["outputs"] == [0, 1]


def test_two_shifts_including_one_immediately_after_calibration_and_a_return():
    report = changes.analyze(baseline(), [run(str(n), [v]) for n, v in enumerate([1, 1, 0, 0])])
    assert report["boundaries"] == [[0], [2]]
    assert report["example"]["contrasts"][1]["outputs"] == [1, 0]
    assert report["current_from"] == 3


def _brute(old, recent, old_limit, limit):
    """Independent oracle. Try every partition and every set of bad recordings."""
    all_runs = old + recent
    def exclusions(start, size, budget):
        return [s for k in range(budget + 1) for s in combinations(range(start, start + size), k)]

    def consistent(cuts, drops):
        answers = {}
        for i, r in enumerate(all_runs):
            if i - len(old) in cuts:
                answers.clear()
            if i in drops:
                continue
            for j, value in enumerate(r["outputs"], 1):
                prefix = tuple(r["inputs"][:j])
                if answers.setdefault(prefix, value) != value:
                    return False
        return True

    attempts = list(product(exclusions(0, len(old), old_limit), exclusions(len(old), len(recent), limit)))
    for k in range(len(recent) + 1):
        solutions = []
        for cuts in combinations(range(len(recent)), k):
            for left, right in attempts:
                if consistent(cuts, left + right):
                    solutions.append((cuts, len(right), [all_runs[i]["source"] for i in left + right]))
        if solutions:
            return solutions


def test_dynamic_program_matches_exhaustive_search_including_faulty_calibration():
    old = [run("u", [0]), run("v", [0, 0]), run("w", [0, 1])]
    probes = [([0, 1], ["x", "x"]), ([0, 0], ["x", "x"]), ([1], ["x"]), ([3], ["y"])]
    for words in product(probes, repeat=4):
        recent = [run(str(n), values, inputs) for n, (values, inputs) in enumerate(words)]
        for limit in (0, 1, 2):
            expected = _brute(old, recent, 1, limit)
            result = change_points.locate(old, recent, 1, limit)
            count = len(expected[0][0])
            assert result["minimum_changes"] == count
            assert result["boundaries"] == [sorted({cuts[i] for cuts, _, _ in expected}) for i in range(count)]
            example = result["example"]
            best = min((used, cuts) for cuts, used, _ in expected)
            assert tuple(example["cuts"]) == best[1]
            assert (best[1], best[0], example["excluded"]) in expected


def test_fault_allowance_applies_across_all_intervals_and_inputs():
    recent = [run(str(n), [v]) for n, v in enumerate([0, 7, 0, 1, 1, 6, 1])]
    report = changes.analyze(baseline(), recent, max_faults=2)
    assert report["sensitivity"] == [5, 3, 1]
    assert report["example"]["excluded"] == ["1", "5"]


def test_verify_before_tracking_and_prevent_reuse_of_acquisitions():
    cert = baseline()
    with pytest.raises(ValueError, match="fresh"):
        changes.analyze(cert, [cert["runs"][0]])
    with pytest.raises(ValueError, match="fresh"):
        changes.analyze(cert, [run("a", [1]), run("a", [2])])
    with pytest.raises(ValueError, match="max_faults"):
        changes.analyze(cert, [run("a", [1])], max_faults=True)
    cert["model"][0]["x"]["output"] = 1
    with pytest.raises(ValueError, match="invalid identification proof"):
        changes.analyze(cert, [run("b", [0])])


def test_relearn_from_latest_unambiguous_suffix_only_and_recheck_certificate():
    cert = baseline()
    recent = [run(str(n), [v]) for n, v in enumerate([0, 0, 1, 0, 1, 1])]
    result = changes.analyze(cert, recent, max_faults=1)
    session = changes.relearn(cert, result, budget=9)
    assert session.journal()["initial"] == recent[4:]
    assert session.request["inputs"] == ["y"]
    session = identification.replay(session.journal())
    with pytest.raises(ValueError, match="fresh source"):
        session.submit(session.request["id"], [0], source="3")
    values = iter([8, 0, 0])
    report = session.run(lambda r: dict(source=r["id"], outputs=[next(values)]))
    assert report["state"] == "identified" and report["spent"] == 9
    assert report["model"][0]["x"]["output"] == 1
    assert cert["model"][0]["x"]["output"] == 0
    proof = session.certificate()
    assert identification_proof.verify(proof)["fault_limit"] == 1
    assert len(proof["excluded_sources"]) == 1
    assert changes.analyze(proof, [run("next", [1])])["state"] == "consistent"
    proof["excluded_sources"].clear()
    with pytest.raises(ValueError, match="exclusions"):
        identification_proof.verify(proof)


def test_disputed_calibration_and_monitoring_have_independent_budgets():
    cert = baseline(max_faults=1)
    cert["runs"].append(run("past", [2]))
    cert["excluded_sources"] = ["past"]
    recent = [run("a", [0]), run("b", [2])]
    result = changes.analyze(cert, recent, max_faults=1)
    assert result["state"] == "noise_possible"
    assert result["example"]["excluded"] == ["past", "b"]
    with pytest.raises(ValueError, match="max_faults"):
        baseline(max_faults=1, resets=dict(test=["x"], max_faults=2))


def test_relearn_can_challenge_the_old_bound_after_new_evidence():
    cert = baseline()
    recent = [run("new", [0, 1])]
    result = changes.analyze(cert, recent)
    assert result["state"] == "model_gap_possible"
    updated = changes.relearn(cert, result, max_states=2, budget=100)
    report = updated.run(lambda r: dict(outputs=[0] + [1] * (len(r["inputs"]) - 1), source=r["id"]))
    assert report["state"] == "identified" and len(report["model"]) == 2
    assert identification_proof.verify(updated.certificate())["max_states"] == 2


def test_forecast_can_fail_well_before_a_stationary_explanation_fails():
    # Nobody tried xx in calibration. Identical histories only diverge on run 3.
    recent = [run("one", [0, 3]), run("two", [0, 3]), run("three", [0, 4])]
    report = changes.analyze(baseline(), recent)
    assert report["model_rejected_at"] == 1
    assert report["stationarity_rejected_at"] == 3
    assert report["boundaries"] == [[2]]


def test_windows_include_feasible_positions_even_when_they_cost_an_extra_fault():
    recent = [run(str(n), [v]) for n, v in enumerate([0, 0, 1, 1])]
    result = changes.analyze(baseline(), recent, max_faults=1)
    assert result["boundaries"] == [[1, 2, 3]]
    assert result["example"]["cuts"] == [2] and not result["example"]["excluded"]
    assert result["current_from"] == 4


def test_relaxing_the_bound_can_rehabilitate_a_previously_excluded_run():
    cert = baseline(max_faults=1)
    cert["runs"].append(run("past", [0, 2]))
    cert["excluded_sources"] = ["past"]
    result = changes.analyze(cert, [run("now", [0, 2])])
    assert result["baseline"]["excluded_sources"] == ["past"]
    assert result["state"] == "model_gap_possible"
    assert result["example"]["excluded"] == []


def test_change_in_restart_behavior_preserves_the_restart_experiment():
    cert = baseline(resets=dict(test=["x"], max_faults=1))
    result = changes.analyze(cert, [run("r1", [1]), run("r2", [1])])
    assert result["boundaries"] == [[0]]
    study = changes.relearn(cert, result, budget=20)
    assert cert["profile"]["resets"]["max_faults"] == 1
    assert study.journal()["profile"]["resets"] == dict(test=["x"], max_faults=0)
    report = study.run(lambda r: dict(source=r["id"], outputs=[int(k == "x") for k in r["inputs"]]))
    assert report["state"] == "identified" and report["resets"]["x"]["effect"] == "restores"


def test_maximum_timeline_and_capacity_guards():
    cert = baseline()
    recent = [run(str(i), [int(i >= 128)] * 32) for i in range(256)]
    result = changes.analyze(cert, recent, max_faults=3)
    assert result["boundaries"] == [list(range(125, 132))]
    with pytest.raises(ValueError, match="256"):
        changes.analyze(cert, [*recent, run("extra", [0])])
    recent[0] = run("extra", [0] * 33)
    with pytest.raises(ValueError, match="steps"):
        changes.analyze(cert, recent)


@pytest.mark.parametrize("bad", [True, -1, 4, 1.5, None])
def test_identification_rejects_invalid_fault_allowances_without_restart_tests(bad):
    with pytest.raises(ValueError, match="max_faults"):
        baseline(max_faults=bad)
