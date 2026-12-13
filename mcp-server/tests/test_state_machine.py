"""Stateful laws must preserve history, elapsed time and the first mismatching observation."""

from copy import deepcopy
from hashlib import sha256
import json
import subprocess
import sys

import pygrap
import pytest

from grap_mcp.evidence.cargo_impact import load_links
from grap_mcp.evidence.cargo_laws import SOURCE, compile_laws
from grap_mcp.evidence.cargo_project import CargoProject
from grap_mcp.evidence.challenge import challenge
from grap_mcp.evidence.law_verdict import outcome
from grap_mcp.evidence.state_machine import shorter_paths
from grap_mcp.evidence.state_reduction import _choose, _compare
from grap_mcp.evidence.verification import step
from .test_cargo_impact import ROOT, cargo


METHOD = "src/lib.rs::Timer::step"
EXAMPLE = ROOT / "examples/restart-timer"
BROKEN = (EXAMPLE / "src/lib.rs").read_text(encoding="utf-8")
FIXED = BROKEN.replace('"disarm" => ()', '"disarm" => self.pulse = None')


def _timer():
    return json.loads((EXAMPLE / "rules.json").read_bytes())["laws"][0]


def _rules(root, rule):
    path = root / "rules.json"
    path.write_text(json.dumps(dict(version=1, project="timer", laws=[rule])))
    return path


@pytest.fixture
def timer(tmp_path):
    root = tmp_path / "timer"
    (root / "src").mkdir(parents=True)
    for path in ["Cargo.toml", "src/lib.rs", "links.json", "rules.json"]:
        (root / path).write_bytes((EXAMPLE / path).read_bytes())
    return root


def _compile(root, rule):
    p = CargoProject(root)
    links, _ = load_links(p, root / "links.json")
    laws, _, rust = compile_laws(p, links, _rules(root, rule))
    return laws[rule["id"]], rust


def _cli(root, out, *args, rules=None, code=0):
    proc = subprocess.run([sys.executable, ROOT / "scripts/challenge.py", root, "--profile", root / "links.json",
                           "--laws", rules or root / "rules.json", "--out", out, "--run", "--json", *args],
                          capture_output=True)
    assert proc.returncode == code, (proc.stderr, proc.stdout[-1200:])
    result = json.loads(proc.stdout)
    assert result == json.loads((out / "challenge.json").read_bytes())
    for name, digest in result.get("reduction_reports", {}).items():
        assert digest == sha256((out / "evidence/reduction" / name / "report.json").read_bytes()).hexdigest()
    assert not (root / SOURCE).exists()
    return result


def test_preview_is_history_sensitive_and_deterministic(timer, tmp_path):
    rule = _timer()
    law, rust = _compile(timer, rule)
    rule["transitions"].reverse()
    other, again = _compile(timer, rule)
    assert rust == again and law["cases"] == other["cases"]
    assert b"device.step(event, now_us)" in rust
    cases = law["cases"]
    assert all(len(c["steps"]) == 7 or c["steps"][-1]["to"] == "done" for c in cases)
    assert {c["steps"][-1]["us"] for c in cases if len(c["steps"]) == 2} == {100, 101, 102}
    prefixes = {tuple((s["event"], s["us"]) for s in c["steps"][:i])
                for c in cases for i in range(1, len(c["steps"]) + 1)}
    assert len(prefixes) == law["prefixes"] and (("arm", 1), ("disarm", 3), ("arm", 4)) in prefixes
    preview = challenge(CargoProject(timer), timer / "links.json", timer / "rules.json", tmp_path / "preview")
    assert preview["state"] == "preview" and "regression" not in preview


def test_real_snapshot_driver_is_part_of_the_captured_project():
    p = CargoProject(ROOT)
    links, _ = load_links(p, ROOT / "examples/snapshot-impact.json")
    laws, _, rust = compile_laws(p, links, ROOT / "examples/snapshot-laws.json")
    law = laws["snapshot_visibility"]
    assert len(law["cases"]) == 126 and law["prefixes"] == 218
    assert law["driver"]["path"] in p.files and b"mod adapter;" in rust
    assert p.with_test_sources({SOURCE: rust}).tests[law["test"]]["assertions"]
    assert law["driver"]["sha256"] == p.hashes[law["driver"]["path"]]


@pytest.mark.parametrize("override", [
    dict(depth=True), dict(depth=17), dict(depth=1), dict(depth=16), dict(terminal=[]),
    dict(initial="missing"), dict(initial="done"), dict(terminal=["off", "done"]),
    dict(driver="../elsewhere"), dict(driver="unknown"), dict(transitions=[]),
    dict(observations={"0": 0}), dict(observations={"01": "not canonical"}), dict(driver_sha256=None),
    dict(replay=[]), dict(replay=[dict(event="sample", after_us=99)]),
    dict(replay=[dict(event="arm", after_us=1, expect=0)]), dict(extra="arbitrary code"),
])
def test_rejects_bad_models_before_writing(timer, tmp_path, override):
    rule = dict(_timer(), **override)
    with pytest.raises(ValueError):
        challenge(CargoProject(timer), timer / "links.json", _rules(timer, rule), tmp_path / "out")
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("change", [
    dict(event='x"); panic!("'), dict(after_us=-1), dict(after_us=True), dict(after_us=2**64 - 1),
    dict(expect=True), dict(expect=2**31), dict(to="typo"), dict(rust="{}"),
])
def test_transition_validation(timer, change):
    rule = _timer()
    rule["transitions"][0].update(change)
    with pytest.raises(ValueError):
        _compile(timer, rule)


def test_determinism_and_unreachable_states(timer):
    rule = _timer()
    rule["transitions"].append(dict(rule["transitions"][-1], expect=3))
    with pytest.raises(ValueError, match="ambiguous"):
        _compile(timer, rule)
    rule["transitions"][-1]["from"] = "stranded"
    with pytest.raises(ValueError, match="unreachable"):
        _compile(timer, rule)


def _pair(message):
    trial = dict(state="assertion", hits=[], line=17, column=9, message=f"case 1: {message}")
    return dict(state="incomplete", trials=[trial, dict(trial)])


def test_preserve_failure_identity_and_inconclusive_shorter_trials(timer):
    law, _ = _compile(timer, _timer())
    case = next(c for c in law["cases"] if len(c["steps"]) == 7 and c["steps"][-1]["after_us"] == 99)
    law["cases"].insert(0, case)
    for invalid in ("step 8 sample returned 1, expected 0", "step 7 arm returned 1, expected 0",
                    "step 7 sample returned 1, expected 2", "step 7 sample returned 0, expected 0"):
        assert outcome(law, _pair(invalid)) == "incomplete" and "witness" not in law
    assert outcome(law, _pair("step 7 sample returned 1, expected 0")) == "counterexample"
    target = law["witness"]["failure"]
    paths = shorter_paths(law)
    assert all(p["steps"][-1]["after_us"] == 99 for p in paths)
    assert paths[0]["steps"][-1]["us"] == 100
    assert _compare(_pair("step 2 sample returned 3, expected 0"), paths[0], target)["state"] == "different"
    assert _compare(_pair("step 1 arm returned 1, expected 0"), paths[0], target)["state"] == "different"
    wrong_state = deepcopy(paths[0])
    wrong_state["steps"][-1]["from"] = "other"
    assert _compare(_pair("step 2 sample returned 1, expected 0"), wrong_state, target)["state"] == "different"
    unknown = _compare(None, paths[0], target)
    matched = _compare(_pair("step 3 sample returned 1, expected 0"), paths[1], target)
    assert matched["state"] == "matched"
    assert _choose(law, paths, [unknown, matched])["status"] == "bounded"


@cargo
def test_shortest_timed_regression_is_rebuilt_then_passes_after_reset(timer, tmp_path):
    out = tmp_path / "found"
    report = _cli(timer, out, code=1)
    assert report["state"] == "counterexample"
    law = report["laws"]["silence"]
    reduced = law["reduction"]
    assert reduced["status"] == "shortest" and reduced["confirmed"] and reduced["original"] == 7
    assert reduced["shorter"] == reduced["ruled_out"] > 0
    assert [(s["event"], s["us"]) for s in reduced["steps"]] == [
        ("arm", 1), ("pulse", 2), ("disarm", 4), ("arm", 5), ("sample", 104)]
    for attempt in reduced["attempts"]:
        assert len(attempt["logs"]) == 2
        assert all((out / "evidence/reduction/trials" / log).exists() for log in attempt["logs"])
    assert "Shortest reproducer" in (out / "review.html").read_text(encoding="utf-8")
    graph = pygrap.IndexedKnowledgeGraph(str(out / "evidence/graph"))
    query = [step("violated_by", "Counterexample"), step("reproduced_by", "RegressionTrace"),
             step("first", "EventStep"), step("next", "EventStep")]
    path, = graph.trace_paths(law["node"], query)["paths"]
    assert path[1]["to"] == reduced["node"] and path[-1]["properties"]["us"] == "2"
    assert len(reduced["confirmation"]["logs"]) == 2
    rules = out / report["regression"]["rules"]
    assert sha256(rules.read_bytes()).hexdigest() == report["regression"]["rules_sha256"]
    assert all(set(s) == {"event", "after_us"} for s in json.loads(rules.read_bytes())["laws"][0]["replay"])
    again = _cli(timer, tmp_path / "repeated", rules=rules, code=1)
    assert "regression" not in again and again["source_sha256"] == report["regression"]["source_sha256"]
    (timer / "src/lib.rs").write_text(FIXED)
    passed = _cli(timer, tmp_path / "fixed", rules=rules)
    assert passed["state"] == "passed" and passed["source_sha256"] == again["source_sha256"]
    measured = _cli(timer, tmp_path / "measured", "--mutate", METHOD)
    assert measured["source_sha256"] == report["source_sha256"]
    assert measured["measurements"] and all(r["state"] == "first" for r in measured["measurements"])


@cargo
def test_partial_reduction_never_claims_shortest_even_with_mutations(timer, tmp_path):
    out = tmp_path / "bounded"
    report = _cli(timer, out, "--shrink-limit", "1", "--mutate", METHOD, code=1)
    reduced = report["laws"]["silence"]["reduction"]
    assert reduced["status"] == "bounded" and reduced["confirmed"] and len(reduced["attempts"]) == 1
    assert reduced["shorter"] > reduced["ruled_out"] and not report["measurements"]
    assert "Shortest reproducer" not in (out / "review.html").read_text(encoding="utf-8")


@cargo
def test_initial_failure_without_shorter_candidates_and_internal_panic(timer, tmp_path):
    (timer / "src/lib.rs").write_text(BROKEN.replace("        0\n", "        -2\n"))
    report = _cli(timer, tmp_path / "one", code=1)
    reduction = report["laws"]["silence"]["reduction"]
    assert len(reduction["steps"]) == 1 and not reduction["attempts"] and reduction["confirmed"]
    (timer / "src/lib.rs").write_text(BROKEN.replace("        0\n", '        panic!("fake")\n'))
    invalid = _cli(timer, tmp_path / "panic", code=2)
    assert invalid["state"] == "incomplete" and "regression" not in invalid


@cargo
def test_failure_from_cross_case_state_is_not_exported_without_isolated_confirmation(timer, tmp_path):
    source = """use std::sync::atomic::{AtomicUsize, Ordering};
static STARTS: AtomicUsize = AtomicUsize::new(0);
#[derive(Default)]
pub struct Timer;
impl Timer {
    pub fn step(&mut self, _: &str, _: u64) -> i32 {
        STARTS.fetch_add(1, Ordering::SeqCst) as i32
    }
}
"""
    (timer / "src/lib.rs").write_text(source)
    _rules(timer, dict(_timer(), depth=1, transitions=[
        {"from": "off", "event": event, "to": "done", "expect": 0} for event in ("a", "b")]))
    out = tmp_path / "order"
    result = _cli(timer, out, code=2)
    reduced = result["laws"]["silence"]["reduction"]
    assert reduced["status"] == "unconfirmed" and not reduced["confirmed"]
    assert result["state"] == "incomplete" and not (out / "regression").exists()


@cargo
def test_export_preserves_adapter_and_rejects_replay_with_a_changed_driver(timer, tmp_path):
    path = timer / "tests/grap_drivers/ecu.rs"
    path.parent.mkdir(parents=True)
    path.write_text("pub type Driver = timer::Timer;\n")
    _rules(timer, dict(_timer(), driver="ecu", observations={"0": "<off>", "1": "on & active"}))
    out = tmp_path / "ecu"
    report = _cli(timer, out, code=1)
    replay = out / report["regression"]["rules"]
    assert (out / "regression/tests/grap_drivers/ecu.rs").read_bytes() == path.read_bytes()
    html = (out / "review.html").read_text(encoding="utf-8")
    assert "&lt;off&gt;" in html and "on &amp; active" in html
    path.write_text("// edited\npub type Driver = timer::Timer;\n")
    with pytest.raises(ValueError, match="SHA-256"):
        challenge(CargoProject(timer), timer / "links.json", replay, tmp_path / "edited")
