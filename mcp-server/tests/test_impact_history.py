"""A passing test or another path to the same helper must not hide a regression."""

from copy import deepcopy
from hashlib import sha256
import json
import subprocess
import sys

import pygrap
import pytest

from grap_mcp.evidence.cargo_impact import selected_profile
from grap_mcp.evidence.cargo_project import CargoProject
from grap_mcp.evidence.impact_archive import read_campaign
from grap_mcp.evidence.impact_history import compare, regression_scope
from grap_mcp.evidence.verification import step
from .test_cargo_impact import CLI, cargo, invoke, project  # noqa: F401


def _replace(path, before, after):
    text = path.read_text(encoding="utf-8")
    assert before in text
    path.write_text(text.replace(before, after), encoding="utf-8")


def _run(project, old, out, *options, code=0):
    pin = sha256((old / "report.json").read_bytes()).hexdigest().upper()
    args = [sys.executable, CLI, project, "--profile", project / "links.json", "--out", out,
            "--baseline", old, "--baseline-sha256", pin, "--json", *options]
    proc = subprocess.run(args, capture_output=True)
    assert proc.returncode == code, (proc.stderr, proc.stdout[-600:])
    report = json.loads(proc.stdout)
    assert report == json.loads((out / ("report.json" if "--run" in options else "plan.json")).read_bytes())
    return report


def _shared(project):
    links = project / "links.json"
    profile = json.loads(links.read_bytes())
    one, two, _ = profile["requirements"]
    one["functions"] += two["functions"]
    profile["requirements"] = [one]
    links.write_text(json.dumps(profile))
    _replace(project / "tests/contracts.rs", "second::api(12) > 0", "second::api(12) == 3")


def test_selection_protects_two_paths_to_one_requirement():
    report = dict(project="p", exit_code=0, tests={"a": {}, "b": {}},
                  requirements={"ONE": dict(id="ONE", tests=["a", "b"])},
                  comparisons=[dict(test=t, requirement="ONE", edit=1, route=i, state="detected")
                               for i, t in enumerate(("a", "b"), 1)])
    assert selected_profile(report)["requirements"][0]["tests"] == ["a", "b"]


@cargo
def test_same_requirement_can_lose_a_path_even_when_every_aggregate_passes(project, tmp_path):
    old, new = tmp_path / "old", tmp_path / "new"
    _shared(project)
    invoke(project, old, "--run")
    _replace(project / "tests/contracts.rs", "second::api(12) == 3", "second::api(12) > 0")
    result = _run(project, old, new, "--run", code=1)
    assert result["impact_exit_code"] == 0 and result["exit_code"] == 1
    assert all(r["state"] == "detected" for r in result["results"])
    assert not (new / "selected-profile.json").exists()
    history = result["regression"]
    assert history["changed_files"] == ["tests/contracts.rs"]
    change, = history["assertion_changes"]
    assert change["test"] == "contracts::both"
    assert change["removed"] == [dict(line=5, text="assert!(sample::second::api(12) == 3);")]
    assert change["added"] == [dict(line=5, text="assert!(sample::second::api(12) > 0);")]
    assert history["summary"] == dict(retained=2, lost=2, review=0, gained=0, fewer_detectors=0)
    losses = [c for c in history["checks"] if c["state"] == "lost"]
    for row in losses:
        assert row["chain"] == ["src/second.rs::api", "src/model.rs::scale"]
        assert row["previous"]["detectors"]["contracts::both"]["line"] == 5
        assert row["current"]["outcomes"] == {"contracts::both": "survived", "lib::tests::exact": "unreached"}
        assert "passed both times" in row["reason"]
    html = (new / "review.html").read_text(encoding="utf-8")
    assert "Verification regression" in html and "tests/contracts.rs:5" in html
    assert "api(12) &gt; 0" in html
    assert 'href="#route-2"' in html and 'href="comparison-3/1/test.txt"' in html
    graph = pygrap.IndexedKnowledgeGraph(str(new / "graph"))
    query = [step("history", "VerificationChange", state="lost"), step("previous_detector", "PriorAssertion")]
    paths = graph.trace_paths(result["nodes"]["requirements"]["ONE"], query)["paths"]
    assert {a["to"] for a, _ in paths} == {c["node"] for c in losses}
    assert {graph.get_node_text(b["to"]) for _, b in paths} == {"contracts::both"}
    paths = graph.trace_paths(result["nodes"]["baseline"], [query[0], step("observed", "ImpactAssessment")])
    assert len(paths["paths"]) == 4

    # Both directions can be reviewed from the saved campaigns alone.
    args = [sys.executable, CLI.with_name("compare_impact.py"), "--json"]
    proc = subprocess.run([*args, old, new], capture_output=True)
    assert proc.returncode == 1 and json.loads(proc.stdout)["summary"] == history["summary"]
    reverse = json.loads(subprocess.check_output([*args, new, old]))
    assert reverse["summary"] == dict(retained=2, lost=0, review=0, gained=2, fewer_detectors=0)


@cargo
def test_replacement_tests_line_shifts_new_edits_and_known_gaps(project, tmp_path):
    old = tmp_path / "baseline"
    invoke(project, old, "--run", code=1)
    _replace(project / "src/model.rs", "{ v /", "{\n    let _extra = 6 + 2;\n    v /")
    _replace(project / "tests/contracts.rs", "fn both()", "fn replacement()")
    _replace(project / "links.json", "contracts::both", "contracts::replacement")
    _replace(project / "links.json", '"lib::tests::exact", ', "")
    new = tmp_path / "new"
    result = _run(project, old, new, "--run")
    assert result["exit_code"] == 0 and result["impact_exit_code"] == 1
    assert "selected" not in result and not (new / "selected-profile.json").exists()
    history = result["regression"]
    assert history["summary"] == dict(retained=2, lost=0, review=0, gained=0, fewer_detectors=2)
    for check in history["checks"]:
        assert check["previous"]["edit"] != check["current"]["edit"]
        assert check["previous"]["line"] != check["current"]["line"]
        assert check["added_detectors"] == ["contracts::replacement"]
        assert check["removed_detectors"] == ["contracts::both", "lib::tests::exact"]
    assert compare(read_campaign(old), read_campaign(new))["exit_code"] == 0


@cargo
def test_path_no_longer_exercised_and_baseline_assertions_are_escaped(project, tmp_path):
    _shared(project)
    _replace(project / "links.json", "Scale exactly", "<script>scale</script>")
    old, new = tmp_path / "old", tmp_path / "new"
    invoke(project, old, "--run")
    _replace(project / "tests/contracts.rs", "second::api(12) == 3", "unrelated() == 2")
    result = _run(project, old, new, "--run", code=1)
    losses = [c for c in result["regression"]["checks"] if c["state"] == "lost"]
    assert len(losses) == 2 and all("None of the selected tests reached" in c["reason"] for c in losses)
    html = (new / "review.html").read_text(encoding="utf-8")
    assert "Path absent" in html and "<script>" not in html and "&lt;script&gt;" in html


@cargo
def test_claim_changes_missing_scope_duplicates_and_incomplete_evidence_require_review(project, tmp_path):
    old = tmp_path / "old"
    invoke(project, old, "--run", code=1)
    baseline = read_campaign(old)
    shifted = deepcopy(baseline)
    shifted["tests"]["contracts::both"]["assertion_lines"][0]["line"] += 1
    assert compare(baseline, shifted)["assertion_changes"] == []
    del shifted["tests"]["contracts::both"]["assertion_lines"]
    assert compare(shifted, baseline)["summary"]["retained"] == 2
    current = deepcopy(baseline)
    current["requirements"]["ONE"]["claim"] = "New contract"
    history = compare(baseline, current)
    assert history["exit_code"] == 2 and history["summary"]["review"] == 2
    assert all("wording" in c["reason"] for c in history["checks"])
    assert all(c["claim"] == "Scale exactly" and c["current_claim"] == "New contract" for c in history["checks"])
    current = deepcopy(baseline)
    current["routes"][0]["chain"].pop(1)
    assert all("Call path" in c["reason"] for c in compare(baseline, current)["checks"])
    current = deepcopy(baseline)
    current["edits"].append(dict(current["edits"][0], id=3))
    for before, after in ((baseline, current), (current, baseline)):
        history = compare(before, after)
        assert history["exit_code"] == 2 and history["summary"]["review"] == 1
        assert "Repeated expression" in history["checks"][0]["reason"]
    with pytest.raises(ValueError, match="package"):
        compare(baseline, dict(baseline, project="other"))
    with pytest.raises(ValueError, match="no demonstrated detections"):
        compare(dict(baseline, comparisons=[]), baseline)
    snapshot = CargoProject(project)
    snapshot.functions.pop("src/model.rs::scale")
    scope = regression_scope(baseline, snapshot)
    assert not scope["functions"] and "removed" in scope["gaps"][0]

    limited = _run(project, old, tmp_path / "limited", "--limit", "1", "--run", code=2)
    assert limited["regression"]["summary"]["review"] == 1
    with pytest.raises(ValueError, match="incomplete campaign"):
        read_campaign(tmp_path / "limited")
    (project / "build.rs").write_text('compile_error!("forbidden during preview");')
    preview = _run(project, old, tmp_path / "preview")
    assert preview["changes"]["baseline"]["report_sha256"] == baseline["report_sha256"]
    assert "builds" not in preview and "regression" not in preview
    blocked = _run(project, old, tmp_path / "blocked", "--run", code=2)
    assert blocked["regression"]["summary"]["review"] == 2 and "Cargo build failed" in blocked["blocked"]


@cargo
def test_audit_checks_log_identity_verdict_hits_matrix_and_external_pin(project, tmp_path):
    old = tmp_path / "old"
    original = invoke(project, old, "--run", code=1)
    path = old / "report.json"
    raw = path.read_bytes()
    assert read_campaign(old)["report_sha256"] == sha256(raw).hexdigest()
    with pytest.raises(ValueError, match="baseline pin"):
        read_campaign(old, "0" * 64)

    def rejected(change, message):
        data = deepcopy(original)
        change(data)
        path.write_text(json.dumps(data))
        with pytest.raises(ValueError, match=message):
            read_campaign(old)

    rejected(lambda d: d["comparisons"].pop(), "missing or extra")
    rejected(lambda d: d["comparisons"][0].update(state="survived"), "inconsistent trials")
    rejected(lambda d: d["comparisons"][0]["trials"][0].update(log="../other"), "unexpected log path")
    rejected(lambda d: d["comparisons"][0]["trials"][0].update(line=500), "verdict")
    rejected(lambda d: d["comparisons"][0]["trials"][0].update(hits=[]), "inconsistent trials")
    rejected(lambda d: d["results"].clear(), "campaign score")
    rejected(lambda d: d["probed"].clear(), "test list")
    rejected(lambda d: d["routes"][0]["tests"].clear(), "disagree")
    path.write_bytes(raw)
    log = old / original["comparisons"][0]["trials"][0]["log"]
    initial = log.read_bytes()
    log.write_bytes(initial + b"changed")
    with pytest.raises(ValueError, match="log hash"):
        read_campaign(old)
    log.write_bytes(b"test unrelated ... FAILED\n0 passed; 1 failed")
    rejected(lambda d: d["comparisons"][0]["trials"][0].update(sha256=sha256(log.read_bytes()).hexdigest()),
             "verdict")
