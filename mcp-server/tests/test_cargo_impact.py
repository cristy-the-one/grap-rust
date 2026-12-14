"""Cargo impact must preserve function, requirement and test identities across files."""

from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pygrap
import pytest

from grap_mcp.evidence.cargo_impact import plan, selected_profile
from grap_mcp.evidence.cargo_project import CargoProject
from grap_mcp.evidence.cargo_runner import _verdict, instrument
from grap_mcp.evidence.verification import step


ROOT = Path(__file__).parents[2]
CLI = ROOT / "scripts" / "impact.py"
TEMPLATE = (ROOT / "scripts/templates/impact_runtime.rs").read_text(encoding="utf-8")
cargo = pytest.mark.skipif(not shutil.which("cargo"), reason="requires Cargo")


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "package"
    (root / "src").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "Cargo.toml").write_text('[package]\nname="sample"\nversion="0.1.0"\nedition="2021"\n')
    (root / "src/lib.rs").write_text("""
mod model;
pub mod first;
pub mod second;
pub fn unrelated() -> i32 { 1 + 1 }
#[cfg(test)]
mod tests {
    #[test]
    fn exact() { assert_eq!(crate::first::api(12), 3); }
    #[test]
    fn unrelated() { panic!("do not select"); }
}
""")
    (root / "src/model.rs").write_bytes(
        "// café λ\r\npub fn scale(v: i32) -> i32 { v / (3 + 1) }\r\n".encode())
    (root / "src/first.rs").write_text("""
use crate::model::{scale as compute};
pub fn api(v: i32) -> i32 { via(v) }
fn via(v: i32) -> i32 {
    // bogus(v);
    compute(v)
}
""")
    (root / "src/second.rs").write_text("""
pub fn api(v: i32) -> i32 { crate::model::scale(v) }
pub fn scale(v: i32) -> i32 { v }
""")
    (root / "tests/contracts.rs").write_text("""
#[test]
fn both() {
    assert_eq!(sample::first::api(12), 3);
    assert!(sample::second::api(12) > 0);
}
#[test]
fn misses() { assert_eq!(sample::unrelated(), 2); }
""")
    profile = root / "links.json"
    profile.write_text(json.dumps(dict(version=1, project="sample", requirements=[
        dict(id="ONE", claim="Scale exactly", functions=["src/first.rs::api"],
             tests=["lib::tests::exact", "contracts::both"]),
        dict(id="TWO", claim="Return a positive score", functions=["src/second.rs::api"],
             tests=["contracts::both", "contracts::misses"]),
        dict(id="OTHER", claim="Excluded", functions=["src/lib.rs::unrelated"], tests=["lib::tests::unrelated"])
    ])))
    return root


def invoke(project, out, *options, code=0):
    args = [sys.executable, CLI, project, "--profile", project / "links.json", "--out", out,
            "--at", "src/model.rs:2", "--json", *options]
    proc = subprocess.run(args, capture_output=True)
    assert proc.returncode == code, (proc.stderr, proc.stdout[-600:])
    report = json.loads(proc.stdout)
    assert json.loads((out / ("report.json" if "--run" in options else "plan.json")).read_bytes()) == report
    return report


def test_query_cross_file_routes_and_nested_edits_without_building(project, tmp_path):
    (project / "build.rs").write_text('compile_error!("never compile during planning");')
    folder = tmp_path / "preview"
    report = invoke(project, folder)
    assert set(report["requirements"]) == {"ONE", "TWO"}
    assert report["routes"][0]["chain"] == ["src/first.rs::api", "src/first.rs::via", "src/model.rs::scale"]
    assert report["routes"][0]["lines"] == [3, 6]
    assert report["routes"][1]["chain"] == ["src/second.rs::api", "src/model.rs::scale"]
    assert set(report["tests"]) == {"lib::tests::exact", "contracts::both", "contracts::misses"}
    assert not (project / "Cargo.lock").exists() and not (project / "target").exists()
    assert [e["after"] for e in report["edits"]] == ["v * (3 + 1)", "3 - 1"]
    p = CargoProject(project)
    for edit in report["edits"]:
        raw = p.files[edit["path"]]
        assert raw[edit["start"]:edit["end"]] == edit["before"].encode()
        assert sha256(raw[:edit["start"]] + edit["after"].encode() + raw[edit["end"]:]).hexdigest() == edit["file_sha256"]
    assert b"visit(2)" in instrument(p, report, TEMPLATE)["src/model.rs"]
    assert not (folder / "report.json").exists()


def test_unmapped_files_stale_links_and_truncated_edits_are_explicit(project, tmp_path):
    p = CargoProject(project)
    with pytest.raises(ValueError, match="supported function"):
        p.at(["src/model.rs:1"])
    links = project / "links.json"
    missed = plan(p, links, p.at(["src/second.rs:3"]), tmp_path / "graph", 1)
    assert not missed["tests"] and missed["gaps"]
    limited = plan(p, links, p.at(["src/model.rs:2"]), tmp_path / "limit", 1)
    assert len(limited["edits"]) == 1 and limited["available"] == 2 and limited["gaps"]
    links.write_text(links.read_text().replace("contracts::both", "contracts::missing"))
    with pytest.raises(ValueError, match="unknown or ambiguous"):
        plan(p, links, p.at(["src/model.rs:2"]), tmp_path / "invalid", 4)


@pytest.mark.skipif(not shutil.which("git"), reason="requires Git")
def test_git_diff_selects_modified_bodies_and_flags_deletions(project):
    def git(*args):
        return subprocess.check_output(["git", "-c", "user.name=Test", "-c", "user.email=t@example.org",
                                        "-c", "commit.gpgsign=false", *args], cwd=project)

    git("init", "--quiet")
    git("add", "src")
    git("commit", "--quiet", "-m", "temporary fixture")
    assert not CargoProject(project).since("HEAD")["functions"]
    source = project / "src/model.rs"
    source.write_bytes(source.read_bytes().replace(b"3 + 1", b"5 + 1"))
    p = project / "src/second.rs"
    p.write_text(p.read_text().split("pub fn scale")[0])
    before = git("status", "--short")
    snapshot = CargoProject(project)
    delta = snapshot.since("HEAD")
    assert delta["functions"] == {"src/model.rs::scale": "modified"}
    assert any("second.rs::scale" in gap for gap in delta["gaps"])
    assert not snapshot.since("HEAD", ["src/model.rs"])["gaps"]
    source.write_bytes(b"const EXTRA: i32 = 1;\n" + source.read_bytes())
    assert "outside supported functions" in CargoProject(project).since("HEAD", ["src/model.rs"])["gaps"][0]
    assert git("status", "--short") == before
    with pytest.raises(ValueError):
        snapshot.since("--help")


def test_only_exact_assertion_failures_inside_the_selected_test_count():
    case = dict(name="score", path="tests/contract.rs", line=4, end_line=12, assertions=[[8, 5]])
    text = ("test score ... FAILED\nthread 'score' panicked at tests\\contract.rs:8:5:\n"
            "assertion failed: x == 0\ntest result: FAILED. 0 passed; 1 failed;")
    assert _verdict(case, 101, text, 0)["state"] == "assertion"
    assert _verdict(case, 101, text.replace("assertion failed", "unexpected score"), 0)["state"] == "assertion"
    for other in (text.replace("8:5:", "14:5:"), text.replace("8:5:", "8:15:"),
                  text.replace("tests\\contract.rs", "src/lib.rs"), text.replace("test score", "test other")):
        assert _verdict(case, 101, other, 0)["state"] == "incomplete"
    for other in ("running 0 tests", "test score ... ignored", "test other ... ok\nok. 1 passed; 0 failed"):
        assert _verdict(case, 0, other, 0)["state"] == "incomplete"


def test_selected_profile_preserves_detections_on_both_sides_of_a_shared_edit():
    report = dict(exit_code=0, project="test", tests=["a", "b", "c"],
                  requirements={"X": dict(id="X", tests=["a", "b"]), "Y": dict(id="Y", tests=["c"])},
                  results=[dict(requirement="X", edit=1, detectors=["a", "b"]),
                           dict(requirement="X", edit=2, detectors=["b"]),
                           dict(requirement="Y", edit=1, detectors=["c"])])
    assert [r["tests"] for r in selected_profile(report)["requirements"]] == [["b"], ["c"]]
    assert selected_profile(dict(report, exit_code=1)) is None
    assert selected_profile(dict(report, exit_code=2)) is None


@cargo
def test_same_test_exercises_two_requirements_without_transferring_a_detection(project, tmp_path):
    folder = tmp_path / "run"
    before = CargoProject(project)
    data = invoke(project, folder, "--run", code=1)
    assert data["revision"] == before.revision == CargoProject(project).revision
    assert not (project / "Cargo.lock").exists() and not (project / "target").exists()
    assert all(o["state"] == "passed" for k in ("original", "probed") for o in data[k].values())
    assert len(data["comparisons"]) == 8
    for row in data["comparisons"]:
        if row["test"] == "contracts::misses":
            assert row["state"] == "unreached" and not row["trials"]
            continue
        assert row["state"] == ("detected" if row["requirement"] == "ONE" else "survived")
        assert len(row["trials"]) == 2
        for trial in row["trials"]:
            assert f'{row["edit"]}-{row["route"]}' in trial["hits"]
            assert sha256((folder / trial["log"]).read_bytes()).hexdigest() == trial["sha256"]
    graph = pygrap.IndexedKnowledgeGraph(str(folder / "graph"))
    query = [step("checks", "ImpactAssessment", incoming=True),
             step("assessment", "TestDefinition", incoming=True, state="detected")]
    nodes = data["nodes"]["requirements"]
    assert not graph.trace_paths(nodes["TWO"], query)["paths"]
    assert len(graph.trace_paths(nodes["ONE"], query)["paths"]) == 4


@cargo
def test_failed_baseline_blocks_mutation_scoring(project, tmp_path):
    f = project / "tests/contracts.rs"
    f.write_text(f.read_text().replace("api(12), 3", "api(12), 9"))
    data = invoke(project, tmp_path / "blocked", "--run", code=2)
    assert "original" in data["blocked"] and not data["probed"] and not data["comparisons"]
    assert not (project / "Cargo.lock").exists()


@cargo
def test_ignored_selected_test_is_not_a_passing_baseline(project, tmp_path):
    f = project / "tests/contracts.rs"
    f.write_text(f.read_text().replace("fn both", "#[ignore]\nfn both"))
    data = invoke(project, tmp_path / "ignored", "--run", code=2)
    assert "blocked" in data and data["original"]["contracts::both"]["state"] == "incomplete"


def test_html_escapes_user_claim(project, tmp_path):
    links = project / "links.json"
    links.write_text(links.read_text().replace("Scale exactly", "<script>unsafe</script>"))
    invoke(project, tmp_path / "review")
    html = (tmp_path / "review/review.html").read_text(encoding="utf-8")
    assert "<script>" not in html and "&lt;script&gt;" in html
