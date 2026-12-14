"""State diagnosis must earn every proposed patch on uninstrumented Rust."""

from copy import deepcopy
from hashlib import sha256
import json
import shutil
import subprocess

import pygrap
import pytest

from grap_mcp.evidence import diagnosis
from grap_mcp.evidence.cargo_project import CargoProject
from grap_mcp.evidence.challenge import challenge
from grap_mcp.evidence.challenge_review import render_challenge
from grap_mcp.evidence.state_trace import instrument, intervene, proposals, sites, trace
from grap_mcp.evidence.verification import step
from .test_cargo_impact import ROOT, cargo
from .test_state_machine import BROKEN, FIXED, METHOD, _cli, _compile, _rules, _timer, timer  # noqa: F401


def _preview(timer, tmp_path, **kwargs):
    return challenge(CargoProject(timer), timer / "links.json", timer / "rules.json",
                     tmp_path / "out", diagnose=True, **kwargs)["laws"]["silence"]["diagnosis"]


def test_preview_never_runs_cargo_or_changes_the_snapshot(timer, tmp_path, monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("unexpected process"))
    data = _preview(timer, tmp_path)
    assert data["state"] == "planned" and data["fields"]["pulse"] == dict(type="Option<u64>", line=6)
    assert "baseline" not in data and not (tmp_path / "out/evidence/diagnosis").exists()
    assert (timer / "src/lib.rs").read_text() == BROKEN


@pytest.mark.parametrize("limit", [True, -1, 0, 33])
def test_bad_limit_rejected_before_output(timer, tmp_path, limit):
    with pytest.raises(ValueError, match="diagnosis limit"):
        _preview(timer, tmp_path, diagnosis_limit=limit)
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("change", [
    ('"disarm" => ()', '"disarm" if self.armed > 0 => ()'),
    ('"disarm" => ()', '"disarm" | "cancel" => ()'),
    ('"disarm" => ()', '"other" => ()'),
    ("match event", "match event.trim()"),
    ("//! Deliberately", "//! __grap_diagnose Deliberately"),
])
def test_unsupported_syntax_does_not_invent_sites(timer, tmp_path, change):
    (timer / "src/lib.rs").write_text(BROKEN.replace(*change))
    data = _preview(timer, tmp_path)
    assert data["state"] == "unsupported" and "candidates" not in data


def test_external_adapter_is_not_the_implementation(tmp_path):
    result = challenge(CargoProject(ROOT), ROOT / "examples/snapshot-impact.json", ROOT / "examples/snapshot-laws.json",
                       tmp_path / "out", diagnose=True)
    data = result["laws"]["snapshot_visibility"]["diagnosis"]
    assert data["state"] == "unsupported" and "library driver" in render_challenge(result)


def test_diagnostic_target_collision_is_preserved(timer, tmp_path):
    (timer / "tests").mkdir()
    path = timer / "tests/grap_diagnosis.rs"
    path.write_text("// belongs to the project")
    assert _preview(timer, tmp_path)["state"] == "unsupported"
    assert path.read_text() == "// belongs to the project"


def test_byte_locations_are_syntax_based_and_edits_are_confined(timer):
    source = BROKEN.replace("self.armed = now_us", "self.armed += now_us").replace(
        '"disarm" => ()', '/* \u00e9 self.pulse = None */ "disarm" => ()')
    (timer / "src/lib.rs").write_bytes(source.replace("\n", "\r\n").encode())
    law, _ = _compile(timer, _timer())
    p = CargoProject(timer)
    layout = sites(p, law)
    arms = layout["arms"]
    assert arms["arm"]["reads"] == arms["arm"]["writes"]
    assert arms["disarm"]["body"] == "()" and arms["disarm"]["empty"] and not arms["disarm"]["writes"]
    assert [r["field"] for r in arms["sample"]["reads"]] == ["pulse", "armed"]
    assert arms["pulse"]["writes"][0]["line"] == 13
    assert b"__grap_diagnose" in instrument(p, layout).files["src/lib.rs"]
    plan = dict(event="disarm", field="pulse", initial="None")
    patched, _ = intervene(p, layout, plan)
    assert patched.files["src/lib.rs"] == p.files["src/lib.rs"].replace(b'"disarm" => ()', b'"disarm" => self.pulse = None')
    with pytest.raises(ValueError, match="field value"):
        intervene(p, layout, dict(plan, initial="None; panic!()"))
    with pytest.raises(ValueError, match="escaped"):
        p.with_function_body(METHOD, b'0 } fn extra(&self) {')


_EVENTS = [
    dict(event="pulse", us=2, expect=0),
    dict(event="sample", us=101, expect=0),
]
_RAW = b"""__grap_diagnose_before pulse 2 0|None
__grap_diagnose_after 0 0|Some(2)
__grap_diagnose_before sample 101 0|Some(2)
__grap_diagnose_after 1 0|Some(2)
"""


def test_trace_needs_every_value_in_order_and_a_direct_reference(timer):
    law, _ = _compile(timer, _timer())
    layout = sites(CargoProject(timer), law)
    rows = trace(_RAW, layout, _EVENTS, [0, 1])
    plan, = proposals(layout, rows)
    assert (plan["field"], plan["event"], plan["retained"]) == ("pulse", "sample", "Some(2)")
    layout["arms"]["sample"]["reads"] = []
    assert not proposals(layout, rows)
    for raw in (_RAW * 2, _RAW[5:], _RAW.replace(b" 101 ", b" 102 "), _RAW.replace(b"after 1", b"after 0"),
                _RAW.replace(b"Some(2)", b"None", 1), _RAW.replace(b"Some(2)", b"Some(true)"),
                _RAW.replace(b"|Some(2)", b""), _RAW.replace(b"pulse", b"arm")):
        with pytest.raises(ValueError):
            trace(raw, layout, _EVENTS, [0, 1])
    changed = deepcopy(rows)
    changed[1]["after"]["pulse"] = "None"
    assert diagnosis._difference(rows, changed, plan) == 2
    changed[1]["after"]["armed"] = "1"
    with pytest.raises(ValueError, match="attributed"):
        diagnosis._difference(rows, changed, plan)
    changed[0]["before"]["armed"] = "1"
    with pytest.raises(ValueError, match="before the intervention"):
        diagnosis._difference(rows, changed, plan)


@pytest.mark.parametrize("problem", ["lock", "hash", "unstable", "blocked", "missing"])
def test_corrupt_or_unstable_runs_never_support_a_patch(timer, tmp_path, monkeypatch, problem):
    law, _ = _compile(timer, _timer())
    p = CargoProject(timer)
    layout = sites(p, law)
    focus = diagnosis._FOCUS
    p = p.with_test_sources({"tests/grap_diagnosis.rs": b"#[test] fn reproduce() {}"})

    def fake_run(project, tests, folder, timeout):
        trials = []
        for i in range(2):
            raw = _RAW.replace(b"after 1", b"after 0")
            if problem == "unstable" and i:
                raw = raw.replace(b"Some(2)", b"Some(1)")
            log = folder / f"{i}.txt"
            log.write_bytes(raw)
            trials.append(dict(state="passed", hits=[], log=log.name, sha256=sha256(raw).hexdigest()))
        report = dict(lock_sha256="same", original={focus: dict(state="passed", trials=trials)})
        if problem == "lock":
            report["lock_sha256"] = "different"
        elif problem == "hash":
            trials[0]["sha256"] = "garbage"
        elif problem == "missing":
            trials.pop()
        elif problem == "blocked":
            report["blocked"] = "something changed"
        return report

    monkeypatch.setattr(diagnosis, "run_original", fake_run)
    record = {}
    suite = diagnosis._Suite(tmp_path, 10, "same", [], {}, b"")
    with pytest.raises(ValueError):
        suite.observe(p, layout, {focus: dict(steps=_EVENTS)}, tmp_path / "test", record)
    assert "rows" not in record and not list(tmp_path.rglob("*.patch"))


def _check_artifacts(folder, data):
    for name in ["focus", "source"]:
        assert sha256((folder / data[name]).read_bytes()).hexdigest() == data[name + "_sha256"]
    records = [data["baseline"]]
    for plan in data["candidates"]:
        records.append(plan["suite"])
        assert ("patch" in plan) == (plan["state"] == "verified")
        if "patch" in plan:
            assert sha256((folder / plan["patch"]).read_bytes()).hexdigest() == plan["patch_sha256"]
            records.append(plan["correction"])
    for item in records:
        path = folder / item["report"]
        assert sha256(path.read_bytes()).hexdigest() == item["sha256"]
        for pair in json.loads(path.read_bytes())["original"].values():
            assert len(pair["trials"]) == 2
            for t in pair["trials"]:
                assert sha256((path.parent / t["log"]).read_bytes()).hexdigest() == t["sha256"]


@cargo
def test_cli_explains_restart_ranks_resets_and_exports_applicable_patches(timer, tmp_path):
    out = tmp_path / "found"
    before = CargoProject(timer).revision
    report = _cli(timer, out, "--diagnose", code=1)
    assert report["state"] == "counterexample" and before == CargoProject(timer).revision
    law = report["laws"]["silence"]
    data = law["diagnosis"]
    assert data["cases"] == 81 and data["verified"] == 2 and data["available"] == 4
    _check_artifacts(out / "evidence", data)
    assert [(p["event"], p["field"], p["state"]) for p in data["candidates"]] == [
        ("disarm", "pulse", "verified"), ("arm", "pulse", "verified"),
        ("sample", "pulse", "replay_only"), ("sample", "armed", "ineffective")]
    best, second, masked, _ = data["candidates"]
    assert best["writer"] == 2 and best["writes"][0]["line"] == 13 and best["reads"][0]["line"] == 15
    assert (best["line"], best["first_difference"], second["first_difference"]) == (14, 3, 4)
    assert data["baseline"]["rows"][-1]["before"] == {"pulse": "Some(2)", "armed": "5"}
    assert data["baseline"]["contrast"][-1]["before"]["pulse"] == "None"
    assert best["correction"]["rows"][-1]["actual"] == 0
    assert masked["refutations"][0]["number"] == 4
    page = (out / "review.html").read_text(encoding="utf-8")
    assert "Some(2)" in page and "Case 4" in page and page.count("Review patch") == 2
    graph = pygrap.IndexedKnowledgeGraph(str(out / "evidence/graph"))
    query = [step("tested_reset", "ResetCandidate"), step("last_change", "SourceStatement")]
    paths = graph.trace_paths(law["reduction"]["node"], query)["paths"]
    path, = [p for p in paths if p[0]["to"] == best["node"]]
    assert path[1]["properties"]["line"] == 13 and path[0]["properties"]["patch_sha256"] == best["patch_sha256"]
    if shutil.which("git"):
        patch = out / "evidence" / best["patch"]
        for args in (["--check"], []):
            subprocess.run(["git", "apply", "--no-index", *args, patch], cwd=timer, check=True)
        assert (timer / "src/lib.rs").read_text() == FIXED
        result = _cli(timer, tmp_path / "after", "--diagnose", "--mutate", METHOD)
        assert "diagnosis" not in result["laws"]["silence"]
        assert len(result["measurements"]) == 5 and all(m["state"] == "first" for m in result["measurements"])


@cargo
def test_single_replay_must_expand_before_verifying_and_respect_budget(timer, tmp_path):
    replay = [dict(event=e, after_us=t) for e, t in [
        ("arm", 1), ("pulse", 1), ("disarm", 2), ("arm", 1), ("sample", 99)]]
    rules = _rules(timer, dict(_timer(), replay=replay))
    report = _cli(timer, tmp_path / "replay", "--diagnose", "--diagnosis-limit", "3", rules=rules, code=1)
    law = report["laws"]["silence"]
    assert len(law["cases"]) == 1 and "reduction" not in law
    data = law["diagnosis"]
    assert data["cases"] == 81 and data["source_sha256"] != report["source_sha256"]
    assert len(data["candidates"]) == 3 < data["available"] and data["verified"] == 2
    assert data["candidates"][-1]["state"] == "replay_only"


@cargo
def test_boolean_latch_and_conflicting_prior_control(timer, tmp_path):
    (timer / "src/lib.rs").write_text("""#[derive(Default)]
pub struct Timer { latched: bool }
impl Timer {
    pub fn step(&mut self, command: &str, _t: u64) -> i32 {
        match command {
            "press" => self.latched = true,
            "release" => { /* preserve <comment> */ }
            "read" => return i32::from(self.latched),
            _ => unreachable!(),
        }
        0
    }
}
""")
    _rules(timer, dict(_timer(), depth=3, transitions=[
        dict(event="press", to="held", expect=0, **{"from": "off"}),
        dict(event="release", to="idle", expect=0, **{"from": "held"}),
        dict(event="read", to="done", expect=0, **{"from": "idle"})]))
    args = ["--diagnose", "--diagnosis-limit", "1"]
    data = _cli(timer, tmp_path / "boolean", *args, code=1)["laws"]["silence"]["diagnosis"]
    best, = data["candidates"]
    assert best["initial"] == "false" and best["state"] == "verified" and best["first_difference"] == 2
    page = (tmp_path / "boolean/review.html").read_text(encoding="utf-8")
    assert "&lt;comment&gt;" in page and "<comment>" not in page
    (timer / "tests").mkdir()
    (timer / "tests/legacy.rs").write_text("""#[test]
fn sticky() {
    let mut device = timer::Timer::default();
    device.step("press", 0);
    device.step("release", 0);
    assert!(device.step("read", 0) == 1, "sticky latch");
}
""")
    links = timer / "links.json"
    document = json.loads(links.read_bytes())
    document["requirements"][0]["tests"] = ["legacy::sticky"]
    links.write_text(json.dumps(document))
    out = tmp_path / "conflict"
    report = _cli(timer, out, *args, code=1)
    assert report["existing"]["legacy::sticky"] == "passed"
    plan, = report["laws"]["silence"]["diagnosis"]["candidates"]
    assert plan["state"] == "replay_only" and plan["refutations"][0]["test"] == "legacy::sticky"
    assert not list(out.rglob("*.patch"))
