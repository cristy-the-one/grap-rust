"""Only recommend a test that recovers the same path, edit and assertion."""

from copy import deepcopy
from hashlib import sha256
import json
import shutil
import subprocess
import sys

import pygrap
import pytest

from grap_mcp.evidence.cargo_project import CargoProject
from grap_mcp.evidence.impact_archive import read_campaign
from grap_mcp.evidence.impact_candidates import _case, _layout, _matching_bytes
from grap_mcp.evidence.impact_history import compare
from grap_mcp.evidence.impact_repair import _control_failures, _proof, repair
from grap_mcp.evidence.verification import step
from .test_cargo_impact import CLI, cargo, invoke, project  # noqa: F401


def _links(root, names):
    path = root / "links.json"
    links = json.loads(path.read_bytes())
    links["requirements"][0]["tests"] = names
    path.write_text(json.dumps(links))


def _command(root, out, *options, code=0):
    args = [sys.executable, CLI.with_name("repair_impact.py"), root, "--profile", root / "links.json",
            "--baseline", root.parent / "old", "--current", root.parent / "new", "--out", out,
            "--json", *options]
    proc = subprocess.run(args, capture_output=True)
    assert proc.returncode == code, (proc.stderr, proc.stdout[-800:])
    if not proc.stdout:
        assert code == 2 and b"error:" in proc.stderr and b"Traceback" not in proc.stderr
        return proc.stderr.decode("utf-8", "replace")
    result = json.loads(proc.stdout)
    assert result == json.loads((out / "repair.json").read_bytes())
    assert b"\r\r\n" not in (out / "review.html").read_bytes()
    if result["state"] != "verified":
        assert not list(out.glob("verified*"))
    return result


def _loss(project, tmp_path, change=None):
    _links(project, ["contracts::both"])
    f = project / "tests/contracts.rs"
    text = f.read_text().replace("assert!(sample::second::api(12) > 0);", "assert_eq!(sample::second::api(12), 3);")
    oracle = "assert_eq!(\n        sample::first::api(12),\n        3\n    );"
    text = text.replace("assert_eq!(sample::first::api(12), 3);", oracle)
    f.write_text(text)
    reference = tmp_path / "trusted"
    shutil.copytree(project, reference)
    invoke(project, tmp_path / "old", "--run")
    f.write_text(text.replace(oracle, "assert!(sample::first::api(12) > 0);"))
    if change:
        change(project)
    invoke(project, tmp_path / "new", "--run", code=1)
    return reference


def test_layout_uses_byte_ranges_and_only_complete_assertion_statements():
    raw = ('// café ☕\r\nmod inner {\r\n    #[test]\r\n    fn works() {\r\n'
           '        let text = "assert!(fake)";\r\n        assert_eq!(\r\n            text, "x");\r\n'
           '        if true { assert!(true) }\r\n    }\r\n}\r\n').encode()
    layout = _layout(raw)
    case, = layout["cases"]
    assert case["scope"] == "inner::" and case["plain"]
    assert [raw[a:b] for _, _, a, b in case["statements"]] == [
        b'assert_eq!(\r\n            text, "x");', b"assert!(true)"]
    assert _matching_bytes(raw.replace(b"\r\n", b"\n"), sha256(raw).hexdigest()) == raw
    for attr in ("#[ignore]", "#[should_panic]", "#[other]"):
        flagged = _layout(f"#[test] {attr} fn unchecked() {{ assert!(true); }}".encode())
        assert not flagged["cases"][0]["plain"]
    wrapped = b"#[test] fn indirect() { let _value = assert!(true); }"
    with pytest.raises(ValueError, match="standalone"):
        _case(_layout(wrapped), dict(line=1, name="indirect", assertions=[[1, 38]]))


@cargo
def test_focused_patch_closes_two_losses_without_editing_the_checkout(project, tmp_path):
    reference = _loss(project, tmp_path)
    before = CargoProject(project)
    original_links = (project / "links.json").read_bytes()
    options = ["--reference", reference, "--baseline-sha256", sha256((tmp_path / "old/report.json").read_bytes()).hexdigest()]
    draft = _command(project, tmp_path / "draft", *options)
    assert draft["state"] == "preview" and not (tmp_path / "draft/verification").exists()
    out = tmp_path / "verified"
    report = _command(project, out, *options, "--run")
    assert report["state"] == "verified" and report["recovered"] == [0, 1]
    assert report["candidate_revision"] == draft["candidate_revision"]
    candidate, = report["candidates"]
    assert candidate["kind"] == "generate" and candidate["test"] == "contracts::grap_regression_both"
    assert "sample::first" in candidate["code"] and "sample::second" not in candidate["code"]
    assert all(t["state"] == "detected" and len(t["logs"]) == 2 for t in candidate["targets"])
    assert all(len(trials) == 2 for trials in candidate["controls"].values())
    assert CargoProject(project).revision == before.revision
    assert (project / "links.json").read_bytes() == original_links
    assert not (project / "target").exists() and not (project / "Cargo.lock").exists()
    profile = json.loads((out / "verified-profile.json").read_bytes())
    assert profile["requirements"][1:] == json.loads(original_links)["requirements"][1:]
    assert profile["requirements"][0]["tests"] == ["contracts::both", candidate["test"]]
    fresh = read_campaign(out / "verification")
    assert fresh["revision"] == report["candidate_revision"] and fresh["exit_code"] == 0
    assert compare(read_campaign(tmp_path / "old"), fresh)["summary"]["retained"] == 4
    graph = pygrap.IndexedKnowledgeGraph(str(out / "verification/graph"))
    paths = graph.trace_paths(candidate["node"], [step("recovers", "ImpactAssessment", requirement="ONE")])
    assert {edge[0]["to"] for edge in paths["paths"]} == {t["assessment"] for t in candidate["targets"]}
    html = (out / "review.html").read_text(encoding="utf-8")
    assert "verified.patch" in html and "Caught twice" in html and "Original passed twice" in html

    wrong = deepcopy(report)
    wrong["candidates"][0]["targets"][0]["line"] += 1
    assert not _proof(wrong, read_campaign(tmp_path / "new"), fresh)
    changed = deepcopy(fresh)
    changed["comparisons"][0]["state"] = "incomplete"
    with pytest.raises(ValueError, match="did not repeat"):
        _proof(report, read_campaign(tmp_path / "new"), changed)

    if shutil.which("git"):
        subprocess.run(["git", "apply", "--no-index", out / "verified.patch"], check=True, cwd=project)
        assert CargoProject(project).revision == fresh["revision"]


@cargo
@pytest.mark.skipif(not shutil.which("git"), reason="requires Git")
def test_git_reference_restores_a_deleted_nested_test_and_keeps_known_gaps(project, tmp_path):
    _links(project, ["lib::tests::exact"])
    for args in (["init", "--quiet"], ["add", "src"], ["commit", "--quiet", "-m", "baseline"]):
        subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.org",
                        "-c", "commit.gpgsign=false", *args], cwd=project, check=True)
    invoke(project, tmp_path / "old", "--run", code=1)
    _links(project, ["contracts::misses"])
    path = project / "src/lib.rs"
    path.write_text(path.read_text().replace("#[test]\n    fn exact() { assert_eq!(crate::first::api(12), 3); }", ""))
    invoke(project, tmp_path / "new", "--run", code=1)
    report = _command(project, tmp_path / "verified", "--ref", "HEAD", "--run")
    assert report["candidates"][0]["test"] == "lib::tests::grap_regression_exact"
    fresh = read_campaign(tmp_path / "verified/verification")
    assert fresh["impact_exit_code"] == 1 and fresh["exit_code"] == 0
    assert not (tmp_path / "verified/verification/selected-profile.json").exists()


@cargo
def test_relink_a_dropped_detector_without_duplicating_it(project, tmp_path):
    invoke(project, tmp_path / "old", "--run", code=1)
    _links(project, ["contracts::misses"])
    invoke(project, tmp_path / "new", "--run", code=1)
    out = tmp_path / "relinked"
    report = _command(project, out, "--run")
    assert report["state"] == "verified" and report["changed_files"] == {}
    assert report["candidates"][0]["kind"] == "relink"
    assert not (out / "verified.patch").exists()
    assert report["revision"] == report["candidate_revision"]


def test_unstable_or_unrelated_control_failures_are_not_conflicts():
    cases = [dict(test="t", path="p", targets=[dict(line=4, column=5)])]
    original = dict(state="assertion", line=4, column=5, message="failed", hits=[], log="log")
    for changed in (dict(state="incomplete"), dict(message="changed"), dict(hits=["1-2"]), dict(line=9)):
        runs = [original, dict(original, **changed)]
        assert not list(_control_failures(cases, dict(original={"t": dict(trials=runs)})))
    runs = [dict(original, line=7)] * 2
    assert not list(_control_failures(cases, dict(original={"t": dict(trials=runs)})))


@cargo
@pytest.mark.parametrize("body,expected,code", [
    ("via(v) + 1", "conflict", 2),
    ("let _ = via(v); 3", "unrecovered", 1),
])
def test_no_recommendation_when_control_fails_or_mutant_still_passes(project, tmp_path, body, expected, code):
    def change(root):
        path = root / "src/first.rs"
        path.write_text(path.read_text().replace("{ via(v) }", "{ " + body + " }"))

    reference = _loss(project, tmp_path, change)
    result = _command(project, tmp_path / "rejected", "--reference", reference, "--run", code=code)
    assert result["state"] == expected and not result["recovered"]
    if expected == "conflict":
        failure, = result["control_failures"]
        assert failure["line"] == result["candidates"][0]["targets"][0]["line"]
        assert len(failure["logs"]) == 2


@cargo
def test_no_execution_from_archives_or_from_stale_or_incomparable_inputs(project, tmp_path):
    reference = _loss(project, tmp_path)
    missing = _command(project, tmp_path / "missing", "--run", code=1)
    assert "trusted" in missing["skipped"][0]["reason"]
    test = reference / "tests/contracts.rs"
    test.write_text(test.read_text() + '\ncompile_error!("wrong file");\n')
    wrong = _command(project, tmp_path / "wrong", "--reference", reference, "--run", code=1)
    assert "SHA-256" in wrong["skipped"][0]["reason"]
    assert not (tmp_path / "wrong/verification").exists()
    error = _command(project, tmp_path / "mismatch", "--current-sha256", "0" * 64, code=2)
    assert "SHA-256" in error
    baseline, current = [read_campaign(tmp_path / d) for d in ("old", "new")]
    profile = project / "links.json"
    assert repair(CargoProject(project), profile, current, current, tmp_path)["state"] == "no_loss"
    drift = deepcopy(baseline)
    drift["requirements"]["ONE"]["claim"] = "Other wording"
    assert repair(CargoProject(project), profile, drift, current, tmp_path)["state"] == "review"
    original = profile.read_bytes()
    profile.write_bytes(original + b" ")
    assert "different profile" in _command(project, tmp_path / "stale", code=2)
    profile.write_bytes(original)
    (project / "src/extra.rs").write_text("pub fn changed() {}")
    assert "snapshot" in _command(project, tmp_path / "changed", code=2)
