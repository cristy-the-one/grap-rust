"""Requirement mutation testing, from Rust byte spans through saved regression inputs."""

from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from grap_mcp.evidence.experiments import Experiment
from grap_mcp.evidence.mutations import Campaign, compare
from grap_mcp.evidence.replay import load_rules
from grap_mcp.evidence.rust_probes import locate
from grap_mcp.evidence.temporal import replay


ROOT = Path(__file__).parents[2]
TEMPLATES = ROOT / "scripts" / "templates"
CLI = ROOT / "scripts" / "mutate.py"
SOURCE = ROOT / "examples" / "link_monitor.rs"
RULES = ROOT / "examples" / "heartbeat-rules.json"
STRICT = ROOT / "examples" / "link-monitor-rules.json"
CHECK = "missing-heartbeat"
rust = pytest.mark.skipif(not shutil.which("rustc"), reason="requires rustc")


def invoke(folder, *options, code, source=SOURCE, profile=RULES):
    args = [sys.executable, CLI, source, "--profile", profile, "--out", folder, "--json", *options]
    proc = subprocess.run(args, capture_output=True)
    assert proc.returncode == code, (proc.stderr, proc.stdout[:300])
    report = json.loads(proc.stdout)
    assert json.loads((folder / ("report.json" if "--run" in options else "plan.json")).read_bytes()) == report
    return report


def test_ast_edits_exclude_decoys_and_keep_original_byte_offsets(tmp_path):
    p = tmp_path / "unicode.rs"
    extra = '''// café ≥ 🙂
    fn helper(&mut self, now_us: u64) {
        self.enabled = now_us >= 5;
    }
    fn disarm(&mut self, now_us: u64) {
        fn nested(t: u64) -> bool { t <= 9 }
        let text = "self.start = now_us;";
        // self.last_frame = None;
    '''
    raw = SOURCE.read_text().replace("fn disarm(&mut self, now_us: u64) {", extra).replace("\n", "\r\n").encode()
    p.write_bytes(raw)
    plan = Campaign(p, RULES, TEMPLATES, check=CHECK).describe(10)
    assert len(plan["mutants"]) == 6
    assert all("mutations" not in s for s in locate(raw))
    assert {m["function"] for m in plan["mutants"]} == {
        "LinkMonitor::arm", "LinkMonitor::disarm", "LinkMonitor::heartbeat", "LinkMonitor::link_lost"}
    for m in plan["mutants"]:
        assert raw[m["start"]:m["end"]] == m["before"].encode()
        variant = raw[:m["start"]] + m["after"].encode() + raw[m["end"]:]
        assert sha256(variant).hexdigest() == m["revision"] != plan["revision"]
    assert plan["mutants"][-1]["after"].endswith("> 300_000")
    assert p.read_bytes() == raw


def test_preview_never_compiles_or_reuses_output_and_escapes_text(tmp_path):
    p = tmp_path / "input.rs"
    raw = SOURCE.read_bytes() + b'\ncompile_error!("no build");'
    p.write_bytes(raw)
    data = json.loads(RULES.read_bytes())
    data["checks"][0]["claim"] = "<script>unsafe</script>"
    profile = tmp_path / "profile.json"
    profile.write_text(json.dumps(data))
    folder = tmp_path / "preview"
    report = invoke(folder, "--drive", CHECK, "--limit", "3", source=p, profile=profile, code=0)
    assert sorted(f.name for f in folder.iterdir()) == ["plan.json", "review.html"]
    assert report["available"] == 6 and report["max_executions"] == 4 * 13 * 2
    assert len(report["mutants"]) == 3 and "baseline" not in report
    page = (folder / "review.html").read_text(encoding="utf-8")
    assert "<script>" not in page and "&lt;script&gt;" in page
    assert subprocess.run([sys.executable, CLI, p, "--profile", profile, "--check", CHECK,
                           "--out", folder], capture_output=True).returncode == 2
    assert p.read_bytes() == raw


def test_reject_unsupported_scope_and_profile_extension(tmp_path):
    with pytest.raises(ValueError, match="local Rust"):
        Campaign(tmp_path / "source.zip", RULES, TEMPLATES, check=CHECK)
    with pytest.raises(ValueError, match="silence and FIFO"):
        Campaign(SOURCE, ROOT / "examples" / "temporal-profile.json", TEMPLATES, check="ack")
    with pytest.raises(ValueError, match="silence"):
        Campaign(SOURCE, ROOT / "examples" / "temporal-profile.json", TEMPLATES, drive="delivery")
    bad = json.loads(STRICT.read_bytes())
    bad["checks"][0]["after_disarm"] = True
    path = tmp_path / "rules.json"
    path.write_text(json.dumps(bad))
    with pytest.raises(ValueError, match="after_disarm"):
        load_rules(path, archive=False)


def test_disarm_rule_is_optional_and_requires_every_stop_to_be_sampled():
    def run(profile, *extra):
        rule = load_rules(profile, archive=False)["checks"][CHECK]
        steps = [("arm", 0), ("warning", 1, False), ("warning", 300000, True), *extra]
        events = [dict(event=e, seq=i, us=t, **({"active": active[0]} if active else {}))
                  for i, (e, t, *active) in enumerate(steps, 1)]
        return replay(rule, dict(lost=0, events=events, end_us=events[-1]["us"]))

    stop = ("disarm", 300001)
    off = ("warning", 300002, False)
    on = ("warning", 300003, True)
    assert run(RULES, stop, off, on)["state"] == "observed"
    assert run(STRICT)["state"] == "not_exercised"
    assert run(STRICT, stop)["state"] == "not_exercised"
    assert run(STRICT, stop, off)["state"] == "observed"
    assert run(STRICT, stop, ("arm", 300002), ("disarm", 300003), ("warning", 300004, False))["state"] == "not_exercised"
    result = run(STRICT, stop, off, on)
    assert result["state"] == "violated"
    assert result["witnesses"][0]["phase"] == "disarmed"
    assert [e["seq"] for e in result["witnesses"][0]["events"]] == [4, 6]


def test_detection_requires_a_stable_trigger_reach_and_violation():
    def trial(state="violated", trigger="t", signature="s", reached=True):
        return dict(checks={CHECK: dict(state=state, trigger=trigger, signature=signature, finding=state)},
                    reached=reached)

    pair = [trial(), trial()]
    assert compare(pair, CHECK, "t")["state"] == "killed"
    assert compare(pair, CHECK)["state"] == "incomplete"
    assert compare(pair, CHECK, "changed")["state"] == "incomplete"
    for other in (trial(signature="x"), trial(trigger="x"), trial(reached=False), trial(reached=None),
                  trial("observed"), trial("error"), trial("inconclusive"), trial("not_exercised")):
        assert compare([trial(), other], CHECK, "t")["state"] == "incomplete"
    assert compare([trial(reached=False)] * 2, CHECK, "t")["state"] == "incomplete"
    assert compare([trial("observed", reached=False)] * 2, CHECK, "t")["state"] == "unreached"


def check_artifacts(folder, data):
    page = (folder / "review.html").read_text(encoding="utf-8")
    for item in [dict(id="baseline", revision=data["revision"], outcomes=data["baseline"]), *data["mutants"]]:
        for index, result in enumerate(item["outcomes"]):
            assert f'id="{item["id"]}-{index}"' in page
            assert len(result["trials"]) == 2
            for t in result["trials"]:
                raw = (folder / item["id"] / t["capture"]).read_bytes()
                assert sha256(raw).hexdigest() == t["sha256"]
                assert json.loads(raw)["revision"] == item["revision"]
                assert t["args"] == data["inputs"][index]
                assert f'href="{item["id"]}/{t["capture"]}"' in page


@rust
def test_detect_an_unchecked_output_and_select_reusable_tests(tmp_path):
    normal = tmp_path / "normal"
    original = SOURCE.read_bytes()
    report = invoke(normal, "--drive", CHECK, "--run", code=1)
    assert report["main_counts"] == {"killed": 3, "survived": 2, "unreached": 1}
    assert report["counts"] == {"killed": 5, "survived": 1}
    assert report["additional"] == ["M003", "M004"]
    change, = [m for m in report["mutants"] if m["state"] == "survived"]
    assert change["before"] == "self.enabled = false"
    assert change["outcomes"][0]["difference"] == dict(us=400001, original=False, mutated=True)
    check_artifacts(normal, report)
    assert SOURCE.read_bytes() == original
    with pytest.raises(ValueError, match="profile hash"):
        Campaign(SOURCE, STRICT, TEMPLATES, regress=normal / "regressions.json")


@rust
def test_explicit_disarm_requirement_closes_gap_and_compressed_suite_retains_detection(tmp_path):
    folder = tmp_path / "strict"
    report = invoke(folder, "--drive", CHECK, "--run", code=0, profile=STRICT)
    assert report["main_counts"]["killed"] == 4 and report["counts"] == {"killed": 6}
    assert len(report["selection"]) == 2
    assert set().union(*(s["detects"] for s in report["selection"])) == {m["id"] for m in report["mutants"]}
    check_artifacts(folder, report)
    suite = folder / "regressions.json"
    selected = invoke(tmp_path / "selected", "--regress", suite, "--run", code=0, profile=STRICT)
    assert len(selected["inputs"]) == 3
    assert all(any(o["state"] == "killed" for o in m["outcomes"][1:]) for m in selected["mutants"])
    assert not (tmp_path / "selected" / "regressions.json").exists()
    exp = Experiment(SOURCE, STRICT, TEMPLATES, regress=suite)
    replayed = tmp_path / "replay"
    replayed.mkdir()
    assert exp.execute(replayed, 4, 5)["counts"] == {"observed": 4}


@rust
@pytest.mark.parametrize("source,profile", [("queue_controller", "temporal-profile"),
                                             ("causal_controller", "causal-profile")])
def test_fifo_distinguishes_unreached_branch_from_observed_survival(tmp_path, source, profile):
    result = invoke(tmp_path / "fifo", "--check", "delivery", "--run", code=1,
                    source=ROOT / "examples" / (source + ".rs"), profile=ROOT / "examples" / (profile + ".json"))
    assert [m["state"] for m in result["mutants"]] == ["killed", "unreached", "killed"]
    assert result["inputs"] == [[]]
    assert all(not trial["reached"] for trial in result["mutants"][1]["outcomes"][0]["trials"])


@rust
def test_failing_original_aborts_before_mutations(tmp_path):
    folder = tmp_path / "blocked"
    report = invoke(folder, "--drive", CHECK, "--run", code=2, source=ROOT / "examples" / "session_controller.rs")
    assert "blocked" in report and "counts" not in report
    assert report["baseline"][0]["state"] == "observed"
    assert any(o["state"] == "incomplete" for o in report["baseline"])
    assert not list(folder.glob("M*")) and not (folder / "regressions.json").exists()


@rust
def test_failed_process_and_truncation_cannot_pass_as_detection(tmp_path):
    short = invoke(tmp_path / "short", "--check", CHECK, "--limit", "1", "--run", code=2)
    assert short["counts"] == {"killed": 1} and short["available"] == 6
    path = tmp_path / "assert.rs"
    path.write_text(SOURCE.read_text().replace("link.arm(100);", "link.arm(100); assert!(link.enabled);"))
    broken = invoke(tmp_path / "broken", "--check", CHECK, "--limit", "1", "--run", code=2, source=path)
    assert broken["counts"] == {"incomplete": 1}
    assert "program exited" in broken["mutants"][0]["outcomes"][0]["finding"]
