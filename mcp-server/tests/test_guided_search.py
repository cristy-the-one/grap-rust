"""Counterexamples must come from controller executions, including the reduced cases."""

from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from grap_mcp.evidence.experiments import Experiment, _signature
from grap_mcp.evidence.experiment_review import render_experiment
from grap_mcp.evidence.rust_probes import locate
from grap_mcp.evidence.search import Search
from grap_mcp.evidence.stimuli import Switches
from grap_mcp.evidence.temporal import replay


ROOT = Path(__file__).parents[2]
TEMPLATES = ROOT / "scripts" / "templates"
CLI = ROOT / "scripts" / "explore.py"
SOURCE = ROOT / "examples" / "session_controller.rs"
PROFILE = ROOT / "examples" / "heartbeat-rules.json"
PIPELINE = ROOT / "examples" / "causal_controller.rs"
CAUSAL = ROOT / "examples" / "causal-profile.json"
DRIVE = "missing-heartbeat"
rust = pytest.mark.skipif(not shutil.which("rustc"), reason="requires rustc")


def write(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_switches_require_literal_presence_predicates_in_main():
    source = b'''
fn elsewhere() { std::env::args().any(|a| a == "--outside"); }
fn main() {
    // std::env::args().any(|x| x == "--decoy");
    let s = r#"std::env::args().any(|x| x == "--inside")"#;
    arbitrary().any(|s| s == "--other");
    std::env::args().any(|x| x != "--negated");
    std::env::args().any(|x| x == "--invalid space");
    std::env::args().any(|x| "--real" == x);
    std::env::args().any(|x| x == "--also-real");
}
'''
    space = Switches(locate(source))
    assert space.locations == {"--real": 9, "--also-real": 10}
    assert list(space.candidates()) == [(), ("--real", "--also-real"), ("--real",), ("--also-real",)]
    assert not space.accepts(("--real", "--real"))
    assert not space.accepts(("--outside",))


def simulate(args, purpose, flaky):
    if "--b" not in args or flaky and purpose == "confirm":
        return dict(state="observed")
    return dict(state="violated", signature="same" if "--a" in args else "different", trigger="t")


def fake_search(budget, flaky=False):
    space = Switches([dict(owner=None, name="main", switches=[("--a", 1), ("--b", 2), ("--c", 3)])])

    def execute(number, args, purpose):
        return dict(id=number, args=list(args), purpose=purpose, checks={"X": simulate(args, purpose, flaky)})

    return Search(space, execute, budget).explore()


def test_reducer_never_substitutes_a_different_failure_on_the_same_check():
    report = fake_search(32)
    findings = {f["signature"]: f for f in report["counterexamples"]}
    assert findings["same"]["args"] == ["--a", "--b"]
    assert findings["different"]["args"] == ["--b"]
    assert all(f["status"] == "confirmed" for f in findings.values())
    assert all(f["reductions_complete"] for f in findings.values())
    assert len(report["trials"]) == 10 and report["unique_inputs"] == 8
    assert report["exit_code"] == 1


def test_missing_reply_and_late_reply_are_distinct_counterexamples():
    def signature(response):
        events = [dict(seq=1, us=0, event="request", id="R")]
        if response:
            events.append(dict(seq=2, us=response, event="response", id="R"))
        result = replay(dict(kind="deadline", limit_us=10), dict(lost=0, events=events, end_us=20))
        assert result["state"] == "violated"
        return _signature("deadline", result["witnesses"][0])

    assert signature(None) != signature(11) == signature(12)


def test_flaky_runs_do_not_become_confirmed_regressions():
    report = fake_search(32, flaky=True)
    assert report["exit_code"] == 1
    assert {f["status"] for f in report["counterexamples"]} == {"unstable"}
    job = Experiment(PIPELINE, CAUSAL, TEMPLATES)
    assert job.regressions(report) is None


def test_budget_includes_reductions_and_independent_confirmation():
    single = fake_search(1)
    assert single["budget_exhausted"] and single["exit_code"] == 2
    partial = fake_search(2)
    assert partial["exit_code"] == 1 and len(partial["trials"]) == 2
    failure, = partial["counterexamples"]
    assert failure["status"] == "unconfirmed" and not failure["reductions_complete"]


def test_plan_only_does_not_invoke_a_compiler_or_modify_source(tmp_path):
    source = tmp_path / "example.rs"
    source.write_bytes(PIPELINE.read_bytes() + b'\ncompile_error!("never compile this");\n')
    raw = source.read_bytes()
    out = tmp_path / "plan"
    cmd = [sys.executable, CLI, source, "--profile", CAUSAL, "--out", out, "--json"]
    result = json.loads(subprocess.check_output(cmd))
    assert result["domain"]["combinations"] == 8 and len(result["seeds"]) == 8
    assert result["revision"] == sha256(raw).hexdigest()
    assert {p.name for p in out.iterdir()} == {"plan.json", "instrumented.rs", "review.html"}
    assert subprocess.run(cmd, capture_output=True).returncode == 2
    assert source.read_bytes() == raw


def test_prior_capture_puts_gaps_first_and_cannot_cross_revisions(tmp_path):
    doc = dict(version=1, project="Heartbeat", revision=sha256(SOURCE.read_bytes()).hexdigest(),
               streams=[dict(id="smoke", check=DRIVE, lost=0, end_us=300001, events=[
                   dict(seq=1, us=0, event="arm"), dict(seq=2, us=299999, event="warning", active=False),
                   dict(seq=3, us=300000, event="warning", active=True),
                   dict(seq=4, us=300001, event="warning", active=True)])])
    path = write(tmp_path / "prior.json", doc)
    plan = Experiment(SOURCE, PROFILE, TEMPLATES, drive=DRIVE, events=path).describe(1)
    assert plan["domain"]["windows"][0]["missing_us"] == []
    assert plan["seeds"][0][1] == "heartbeat@1"
    doc["streams"][0]["lost"] = 1
    write(path, doc)
    plan = Experiment(SOURCE, PROFILE, TEMPLATES, drive=DRIVE, events=path).describe(1)
    assert len(plan["domain"]["windows"][0]["missing_us"]) == 3
    write(path, dict(doc, revision="not-the-source"))
    with pytest.raises(ValueError, match="SHA-256"):
        Experiment(SOURCE, PROFILE, TEMPLATES, drive=DRIVE, events=path)


def test_refuse_unknown_driver_invalid_source_and_unbound_methods(tmp_path):
    with pytest.raises(ValueError, match="silence"):
        Experiment(PIPELINE, CAUSAL, TEMPLATES, drive="resume")
    with pytest.raises(ValueError, match="local Rust"):
        Experiment(tmp_path / "archive.zip", PROFILE, TEMPLATES)
    bad = tmp_path / "edited.rs"
    bad.write_text(SOURCE.read_text().replace("now_us: u64", "now_us: u32"))
    with pytest.raises(ValueError, match="unsupported"):
        Experiment(bad, PROFILE, TEMPLATES, drive=DRIVE)


def invoke(tmp_path, name, source, profile, *options, code):
    out = tmp_path / name
    cmd = [sys.executable, CLI, source, "--profile", profile, "--out", out, "--run", "--json", *options]
    proc = subprocess.run(cmd, capture_output=True)
    assert proc.returncode == code, (proc.stderr, proc.stdout[:300])
    report = json.loads(proc.stdout)
    assert json.loads((out / "report.json").read_bytes()) == report
    return report


@rust
def test_find_a_stale_heartbeat_rearm_bug_shrink_and_retest_corrected_source(tmp_path):
    data = invoke(tmp_path, "find", SOURCE, PROFILE, "--drive", DRIVE, code=1)
    failure, = data["counterexamples"]
    assert failure["status"] == "confirmed" and failure["reductions_complete"]
    assert failure["args"] == ["arm@0", "heartbeat@1", "disarm@2", "arm@3", "warning@300002", "warning@300003"]
    assert len(data["trials"][failure["seed"] - 1]["args"]) > len(failure["args"])
    assert data["coverage"]["total"] == data["coverage"]["sampled"] == 36
    page = (tmp_path / "find" / "review.html").read_text(encoding="utf-8")
    assert 'href="report.json"' in page and 'href="regressions.json"' in page
    for t in data["trials"]:
        assert f'href="{t["capture"]}"' in page
        assert f'href="case-{t["id"]:04d}.html"' in page
    for control in failure["controls"]:
        assert data["trials"][control - 1]["checks"][DRIVE]["state"] == "observed"
    trial = data["trials"][failure["case"] - 1]
    trace = (tmp_path / "find" / trial["capture"]).read_bytes()
    assert sha256(trace).hexdigest() == trial["sha256"]
    assert json.loads(trace)["streams"][0]["events"][-2]["active"] is True
    suite = tmp_path / "find" / "regressions.json"
    assert invoke(tmp_path, "repeat", SOURCE, PROFILE, "--regress", suite, code=1)["counts"] == {"violated": 2}
    corrected = tmp_path / "fixed.rs"
    corrected.write_text(SOURCE.read_text().replace("self.armed_at = Some(", "self.last_pulse = None; self.armed_at = Some("))
    after = invoke(tmp_path, "fix", corrected, PROFILE, "--regress", suite, code=0)
    assert after["regression_of"] == data["revision"] != after["revision"]
    assert after["counts"] == {"observed": 2}
    assert not (tmp_path / "fix" / "regressions.json").exists()


@rust
def test_concurrent_switches_replay_and_share_confirmations(tmp_path):
    report = invoke(tmp_path, "concurrent", PIPELINE, CAUSAL, code=1)
    assert report["unique_inputs"] == 8
    findings = {f["check"]: f for f in report["counterexamples"]}
    assert findings["resume"]["args"] == findings["engine"]["args"] == ["--migrate"]
    assert findings["delivery"]["args"] == ["--reverse"]
    assert findings["resume"]["confirmation"] == findings["engine"]["confirmation"]
    suite = tmp_path / "concurrent" / "regressions.json"
    repeat = invoke(tmp_path, "again", PIPELINE, CAUSAL, "--regress", suite, code=1)
    assert len(repeat["trials"]) == 4 and repeat["unique_inputs"] == 2


def test_regression_file_cannot_supply_arbitrary_arguments_or_replace_the_oracle(tmp_path):
    data = dict(version=1, project="Display pipeline", profile_sha256=sha256(CAUSAL.read_bytes()).hexdigest(),
                source_sha256="a"*64, drive=False, check=None,
                tests=[dict(check="resume", args=["--other"], trigger="f"*64)])
    path = write(tmp_path / "cases.json", data)
    with pytest.raises(ValueError, match="outside"):
        Experiment(PIPELINE, CAUSAL, TEMPLATES, regress=path)
    write(path, dict(data, profile_sha256="f"*64))
    with pytest.raises(ValueError, match="profile hash"):
        Experiment(PIPELINE, CAUSAL, TEMPLATES, regress=path)
    data["tests"][0].update(args=["--migrate"], expected="observed")
    write(path, data)
    with pytest.raises(ValueError, match="exactly"):
        Experiment(PIPELINE, CAUSAL, TEMPLATES, regress=path)


@rust
def test_regression_cannot_pass_by_substituting_a_different_input(tmp_path):
    source = ROOT / "examples" / "queue_controller.rs"
    profile = ROOT / "examples" / "temporal-profile.json"
    invoke(tmp_path, "input", source, profile, "--check", "delivery", code=1)
    changed = tmp_path / "different.rs"
    changed.write_text(source.read_text().replace("if newest_first", "if false && newest_first")
                       .replace("[11, 11, 13]", "[10, 11, 12]"))
    suite = tmp_path / "input" / "regressions.json"
    report = invoke(tmp_path, "changed", changed, profile, "--regress", suite, code=2)
    assert report["counts"] == {"inconclusive": 2}
    assert report["trials"][0]["checks"]["delivery"]["changed"]


@rust
def test_program_failure_or_timeout_is_no_evidence(tmp_path):
    broken = tmp_path / "broken.rs"
    broken.write_text(SOURCE.read_text().replace("self.armed_at = Some(now_us);",
                                                'if now_us == 0 { panic!("broken"); } self.armed_at = Some(now_us);'))
    report = invoke(tmp_path, "panic", broken, PROFILE, "--drive", DRIVE, "--budget", "1", code=2)
    assert report["counts"] == {"error": 1}
    blocked = tmp_path / "blocked.rs"
    blocked.write_text(SOURCE.read_text().replace("self.armed_at = Some(now_us);",
                                                'std::thread::sleep(std::time::Duration::from_secs(3)); self.armed_at = Some(now_us);'))
    report = invoke(tmp_path, "timeout", blocked, PROFILE, "--drive", DRIVE, "--timeout", "0.1", "--budget", "1", code=2)
    assert report["trials"][0]["checks"][DRIVE]["finding"] == "program timed out"


def test_html_escapes_profile_text(tmp_path):
    data = json.loads(CAUSAL.read_bytes())
    data["project"] = "<script>unsafe</script>"
    profile = write(tmp_path / "profile.json", data)
    plan = Experiment(PIPELINE, profile, TEMPLATES).describe(2)
    page = render_experiment(plan)
    assert "<script>" not in page and "&lt;script&gt;" in page
