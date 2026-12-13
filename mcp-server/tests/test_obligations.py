"""Falsify the obligation assessor with tiny independent, synthetic archives."""

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pygrap
import pytest

from grap_mcp.evidence.obligations import assess, load_plan
from grap_mcp.evidence.verification import Verification
from tests.test_evidence import REQ, TEST, XML, api, archive, artifact, corpus


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def plan_for(tmp_path, *, test=TEST, **changes):
    line = next(n for n, s in enumerate(test.splitlines(), 1) if "== ResultCode.SUCCESS" in s)
    check = dict(id="min", claim="Accept size two.", test="t::TestPower::test_size",
                 fixture="size", values=[2], assertions=[line])
    check.update(changes)
    data = dict(version=1, project="demo", files={"t": dict(path="t.py", sha256=digest(test))},
                requirements={"R1": dict(text_sha256=digest("The buffer has a configurable size."),
                                         checks=[check])})
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return load_plan(path)


def run(tmp_path, plan, files=None, *, run_id=None, shards=False):
    path = str(tmp_path / "graph")
    graph = pygrap.ShardedGraph(path, 3) if shards else pygrap.IndexedKnowledgeGraph(path)
    return assess(Verification(graph, files or corpus()), plan, requirement="R1", run_id=run_id)


def first(data):
    return data["obligations"][0]["checks"][0]


def direct(run_id, cases):
    log = "python -m pytest\n" + "".join(
        f"t.py::TestPower::test_size[{parameter}] {status}\n" for parameter, status in cases)
    return [api(run_id), artifact("logs/direct", "ci_job_log", log, run_id)]


def test_graph_evidence_has_per_case_locations_and_does_not_count_cached_passes(tmp_path):
    plan = plan_for(tmp_path)
    local = run(tmp_path, plan)
    assert local == run(tmp_path, plan, shards=True)
    assert local["open_requirements"] == 0
    check = first(local)
    assert check["state"] == "sample_passed"
    assert check["expected_return_code"] == "SUCCESS"
    assert check["fixture_line"] < check["assertions"][0]
    direct_run, cached = check["observations"]
    assert direct_run["origin"] == "executed" and cached["origin"] == "cached"
    assert direct_run["cases"][0]["source"]["line"] == 2
    assert direct_run["cases"][0]["input"]["value"] == 2
    assert cached["cases"][0]["source"]["testcase"] == 1
    assert first(run(tmp_path, plan, run_id=78))["state"] == "no_execution"


def test_repeated_passes_cannot_replace_missing_input_or_pool_across_runs(tmp_path):
    plan = plan_for(tmp_path, values=[2, 4])
    files = corpus()[:3] + direct(11, [("1-1-2", "PASSED"), ("1-2-2", "PASSED")])
    files += direct(12, [(2, "PASSED")])
    result = first(run(tmp_path, plan, files))
    assert result["state"] == "partial_inputs"
    assert [r["missing_values"] for r in result["observations"]] == [[4], [2]]
    files += direct(13, [(1, "PASSED"), (2, "PASSED")])
    assert first(run(tmp_path, plan, files))["state"] == "sample_passed"


@pytest.mark.parametrize("outcomes,state", [
    (["PASSED", "FAILED"], "mixed_results"), (["FAILED"], "failed_check"),
    (["PASSED", "SKIPPED"], "inconclusive"), (["XFAIL"], "inconclusive"),
    (["XPASS"], "inconclusive"), (["ERROR"], "failed_check"),
])
def test_abnormal_results_do_not_turn_green(tmp_path, outcomes, state):
    files = corpus()[:3] + direct(7, [(1, status) for status in outcomes])
    result = run(tmp_path, plan_for(tmp_path), files)
    assert result["open_requirements"] == 1
    assert first(result)["state"] == state


def test_conflicting_junit_id_blocks_use_of_a_passing_observation(tmp_path):
    files = corpus()[:3] + [api(1), artifact("artifact/tests/cit/test.xml", "junit_xml",
                                           XML.replace('value="R1"', 'value="R2"'), 1),
                           artifact("logs/bazel", "ci_job_log",
                                    "//tests:cit PASSED\nExecuted 1 out of 1 test", 1)]
    assert first(run(tmp_path, plan_for(tmp_path), files))["state"] == "link_mismatch"


def test_missing_case_is_distinct_from_missing_result_and_unknown_input(tmp_path):
    plan = plan_for(tmp_path, values=[3])
    check = first(run(tmp_path, plan))
    assert check["state"] == "missing_case" and check["missing_from_definition"] == [3]
    assert first(run(tmp_path, plan_for(tmp_path, values=[4]), run_id=78))["state"] == "not_observed"
    assert first(run(tmp_path, plan_for(tmp_path, fixture="different")))["state"] == "unknown_input"


def test_assertions_fail_closed_on_drift_missing_source_and_early_return(tmp_path):
    plan = plan_for(tmp_path)
    assert first(run(tmp_path, plan, corpus()[:2]))["state"] == "missing_source"
    files = [artifact("r.rst", "requirement_source", REQ.replace("configurable", "fixed"))] + corpus()[1:]
    assert first(run(tmp_path, plan, files))["state"] == "stale_requirement"
    early = TEST.replace("        assert results.return_code == ResultCode.SUCCESS",
                         "        if flag:\n            return\n        assert results.return_code == ResultCode.SUCCESS")
    files = corpus()
    files[2] = artifact("t.py", "test_definition", early)
    assert first(run(tmp_path, plan, files))["state"] == "stale_test"
    assert first(run(tmp_path, plan_for(tmp_path, test=early), files))["state"] == "unconfirmed_assertion"
    assert first(run(tmp_path, plan_for(tmp_path, assertions=[999])))["state"] == "unconfirmed_assertion"
    plan["requirements"]["R1"]["checks"][0]["test"] = "t::TestAbsent::test_size"
    assert first(run(tmp_path, plan))["state"] == "missing_link"


def test_no_silent_omissions_and_no_inferred_manual_review(tmp_path):
    plan = plan_for(tmp_path)
    plan["requirements"]["absent"] = plan["requirements"]["R1"]
    checks = plan["requirements"]["R1"]["checks"]
    checks.extend([dict(id="doc", claim="Describe sizing.", review="Read the manual."),
                   dict(id="stress", claim="Sustain peak load.", proposal="Repeat at capacity.")])
    graph = Verification(pygrap.IndexedKnowledgeGraph(str(tmp_path)), corpus())
    result = assess(graph, plan)
    assert result["summary"] == {"sample_passed": 1, "review": 1, "proposed": 1}
    assert [r["state"] for r in result["obligations"]] == ["open", "unplanned", "missing_requirement"]
    assert result["open_requirements"] == 3
    with pytest.raises(ValueError, match="projects differ"):
        assess(graph, dict(plan, project="different"))


def test_reject_ambiguous_or_malformed_plans(tmp_path):
    for changes in (dict(values=[True]), dict(values=[2, 2]), dict(skip=True), dict(assertions=[])):
        with pytest.raises(ValueError):
            plan_for(tmp_path, **changes)
    path = tmp_path / "duplicate.json"
    path.write_text('{"files": {}, "files": {}}', encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate plan key"):
        load_plan(path)
    plan = plan_for(tmp_path)
    checks = plan["requirements"]["R1"]["checks"]
    checks.append(checks[0])
    path.write_text(json.dumps(plan), encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate check ID"):
        load_plan(path)


def test_cli_scoped_check_gate_and_profile_validation(tmp_path):
    script = Path(__file__).parents[2] / "scripts" / "trace_evidence.py"
    source = archive(tmp_path / "data.zip", corpus())
    plan_for(tmp_path)
    cmd = [sys.executable, str(script), str(source), "--profile", str(tmp_path / "plan.json"),
           "--gaps", "--json", "--fail-on-gap"]
    result = subprocess.run(cmd, capture_output=True)
    assert result.returncode == 1 and json.loads(result.stdout)["open_requirements"] == 1
    cmd.extend(["--requirement", "R1"])
    assert subprocess.run(cmd, capture_output=True).returncode == 0
    assert subprocess.run(cmd + ["--parameter", "2"], capture_output=True).returncode == 2
    assert subprocess.run(cmd + ["--run", "78"], capture_output=True).returncode == 1


def test_offline_review_escapes_source_data_and_refuses_overwrites(tmp_path):
    profile = plan_for(tmp_path, values=[3])
    profile["requirements"]["R1"]["checks"][0]["claim"] = "<script>bad()</script>"
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(profile), encoding="utf-8")
    source = archive(tmp_path / "data.zip", corpus())
    script = Path(__file__).parents[2] / "scripts" / "trace_evidence.py"
    report = tmp_path / "review.html"
    cmd = [sys.executable, str(script), str(source), "--profile", str(path),
           "--gaps", "--html", str(report)]
    subprocess.run(cmd, check=True)
    html = report.read_text("utf-8")
    assert "&lt;script&gt;" in html and "<script>" not in html
    assert "Missing from the fixture" in html and "unplanned" in html
    assert subprocess.run(cmd, capture_output=True).returncode == 2
    assert report.read_text("utf-8") == html


def test_sample_plan_is_valid_and_ids_are_stable():
    plan = load_plan(Path(__file__).parents[2] / "examples" / "kyron-obligations.json")
    assert len(plan["requirements"]) == 24
    queue = plan["requirements"]["comp_req__kyron_runtime__task_queue_size"]
    checks = {c["id"]: c for c in queue["checks"]}
    assert checks["minimum"]["values"] == [2]
    assert checks["adjacent"]["values"] == [3]
    assert "proposal" in checks["per-engine"]
