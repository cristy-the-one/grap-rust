"""End-to-end acquisition tests. Compile only local examples and synthetic code."""

from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from grap_mcp.evidence.instrumentation import generate
from grap_mcp.evidence.probe_review import render_plan
from grap_mcp.evidence.rust_probes import locate
from grap_mcp.evidence.temporal import SCHEMAS


ROOT = Path(__file__).parents[2]
TEMPLATES = ROOT / "scripts" / "templates"
EXAMPLES = ROOT / "examples"
HEART = EXAMPLES / "heartbeat_controller.rs"
HEART_RULES = EXAMPLES / "heartbeat-rules.json"
QUEUE = EXAMPLES / "queue_controller.rs"
LAB = EXAMPLES / "temporal-profile.json"


def compile_rust(tmp_path, data, name="example"):
    if not shutil.which("rustc"):
        pytest.skip("needs rustc for execution of the generated binary")
    source = tmp_path / f"{name}.rs"
    exe = tmp_path / f"{name}.exe"
    source.write_bytes(data)
    subprocess.run(["rustc", "--edition=2021", "-Dwarnings", source, "-o", exe], cwd=tmp_path, check=True)
    return exe


def record(exe, path, *flags, ok=True):
    env = dict(os.environ, GRAP_TRACE=str(path))
    result = subprocess.run([exe, *flags], env=env, capture_output=True)
    assert (result.returncode == 0) is ok, result.stderr
    return result.stdout


@pytest.mark.parametrize("source,profile,key", [(HEART, HEART_RULES, "REQ-42"), (QUEUE, LAB, "BUS-02")])
def test_generate_run_replay_then_replan(tmp_path, source, profile, key):
    raw = source.read_bytes()
    plan, files = generate(source, profile, TEMPLATES, requirement=key)
    assert plan["summary"] == {"instrument": 1}
    assert plan["revision"] == sha256(raw).hexdigest()
    assert plan["outputs"]["instrumented.rs"] == sha256(files["instrumented.rs"]).hexdigest()
    before = compile_rust(tmp_path, raw, "before")
    exe = compile_rust(tmp_path, files["instrumented.rs"])
    for mode, flags, state, action in [("good", [], "observed", "observed"),
                                        ("bad", ["--fault"], "violated", "investigate")]:
        trace = tmp_path / f"{mode}.json"
        assert record(exe, trace, *flags) == subprocess.check_output([before, *flags])
        original = trace.read_bytes()
        record(exe, trace, ok=False)
        assert trace.read_bytes() == original
        stream = json.loads(original)["streams"][0]
        if source == HEART:
            assert stream["events"][3] == dict(seq=4, us=500000, event="warning", active=not flags)
            assert stream["end_us"] == 600000
        else:
            assert [e["item"] for e in stream["events"][:3]] == ["11", "11", "13"]
            assert len(stream["events"]) == 6  # Final None is not a successful removal.
        follow, files = generate(source, profile, TEMPLATES, events=trace, requirement=key)
        assert not files and follow["summary"] == {action: 1}
        assert follow["checks"][0]["state"] == state
        assert not follow["checks"][0]["unseen"]
        changed = tmp_path / "changed.rs"
        changed.write_bytes(raw + b"\n")
        with pytest.raises(ValueError, match="SHA-256"):
            generate(changed, profile, TEMPLATES, events=trace)
    assert source.read_bytes() == raw


def plan_for(tmp_path, text, profile=HEART_RULES, **kwargs):
    source = tmp_path / "input.rs"
    source.write_bytes(text.encode())
    return generate(source, profile, TEMPLATES, **kwargs)


@pytest.mark.parametrize("old,new,issue", [
    ("// req-Id: REQ-42", "// req-Id: REQ-41", "Found 0"),
    ("fn arm", "async fn arm", "synchronous"),
    ("fn arm", "#[cfg(unix)]\n    fn arm", "synchronous"),
    ("fn arm", "fn arm() {} fn arm", "Found 2"),
    ("fn arm(&mut self, now_us: u64)", "fn arm(&mut self)", "mix"),
    ("fn disarm(&mut self, now_us: u64)", "fn disarm(&mut self, now_us: u32)", "u64"),
    ("self.last.is_some_and", "return self.last.is_some_and", "early returns"),
    ("self.last.is_some_and", "hidden!(); self.last.is_some_and", "early returns"),
    ("fn main", "fn other", "main"),
])
def test_never_emit_a_partial_monitor(tmp_path, old, new, issue):
    plan, files = plan_for(tmp_path, HEART.read_text().replace(old, new))
    assert not files and plan["summary"] == {"review": 1}
    assert issue in " ".join(plan["checks"][0]["issues"])


@pytest.mark.parametrize("extra", ["let alias = &mut pending;", "pending.clear();", "r#pending.clear();",
                                    "consume!(pending);", "let pending = Vec::new();"])
def test_untracked_mutation_or_escape_blocks_queue_rewrite(tmp_path, extra):
    text = QUEUE.read_text().replace("let mut output", extra + "\n    let mut output")
    plan, files = plan_for(tmp_path, text, LAB, requirement="BUS-02")
    assert not files and "aliases" in plan["checks"][0]["issues"][0]


def test_unicode_crlf_and_inert_decoys():
    text = ('const S: &str = r#"\n// req-Id: bogus\nfn arm() {}\n"#;\n'
            '/// 中文\n// req-Id: T-1\n#[allow(unused)]\nfn arm() { let _x = "ă"; }\n')
    raw = text.replace("\n", "\r\n").encode()
    site, = locate(raw)
    assert site["links"] == {"T-1": 6}
    assert raw[site["entry"]:site["exit"]].decode() == ' let _x = "ă"; '


def test_typed_boundaries_cover_the_replay_vocabulary(tmp_path):
    types = {str: "&str", bool: "bool", int: "u32"}
    rules = []
    code = ["#![allow(dead_code, unused_variables)]"]
    for kind, schema in SCHEMAS.items():
        rule = dict(id=kind, requirement=kind, kind=kind, claim=kind)
        if kind in ("deadline", "silence"):
            rule["limit_us"] = 10
        rules.append(rule)
        owner = "T" + kind.title().replace("_", "")
        code.extend([f"struct {owner};", f"// req-Id: {kind}", f"impl {owner} {{"])
        for event, fields in schema.items():
            params = ", ".join(f"{key}: {types[t]}" for key, t in fields.items())
            name = "r#yield" if event == "yield" else event
            code.append(f"fn {name}({params}) {{}}")
        code.append("}")
    code.append('fn main() { TSleep::sleep("a", 0); TSleep::wake("a"); }')
    profile = tmp_path / "vocabulary.json"
    profile.write_text(json.dumps(dict(version=1, project="demo", checks=rules)))
    source = "\n".join(code)
    plan, files = plan_for(tmp_path, source, profile)
    assert plan["summary"] == {"instrument": len(SCHEMAS)}
    path = tmp_path / "all.json"
    record(compile_rust(tmp_path, files["instrumented.rs"]), path)
    follow, output = plan_for(tmp_path, source, profile, events=path)
    assert not output
    assert follow["summary"] == {"observed": 1, "exercise": len(SCHEMAS) - 1}


def test_queue_preserves_owned_strings_and_blocks_cross_activation_replay(tmp_path):
    source = r'''
// req-Id: BUS-02
fn work() {
    let mut q: std::collections::VecDeque<String> = std::collections::VecDeque::new();
    q.push_front(String::from("first"));
    q.push_front(String::from("second"));
    while let Some(value) = q.pop_back() { drop(value); }
}
fn main() { work(); work(); }
'''
    plan, files = plan_for(tmp_path, source, LAB, requirement="BUS-02")
    path = tmp_path / "two.json"
    record(compile_rust(tmp_path, files["instrumented.rs"]), path)
    stream, = json.loads(path.read_bytes())["streams"]
    assert stream["lost"] > 0
    assert [e["item"] for e in stream["events"]] == ["first", "second"] * 4
    follow, _ = plan_for(tmp_path, source, LAB, requirement="BUS-02", events=path)
    assert follow["checks"][0]["state"] == "inconclusive"


def test_shared_rust_sites_escape_data_and_handle_declared_loss(tmp_path):
    identity = 'α"\\\n</script>{x}'
    rules = [dict(id=identity + i, requirement="T", kind="deadline", claim="x", limit_us=10)
             for i in ("1", "2")]
    profile = tmp_path / "profile.json"
    profile.write_text(json.dumps(dict(version=1, project=identity, checks=rules)))
    source = r'''
// req-Id: T
fn request(id: &str, now_us: u64) { let _ = (id, now_us); }
// req-Id: T
fn response(id: &str, now_us: u64) { let _ = (id, now_us); }
fn main() {
    let id = "☀\"\n\\\t";
    request(id, 12);
    response(id, if std::env::args().len() > 1 { 11 } else { 22 });
}
'''
    plan, files = plan_for(tmp_path, source, profile)
    assert "</script>" not in render_plan(plan)
    trace = tmp_path / "trace.json"
    exe = compile_rust(tmp_path, files["instrumented.rs"])
    record(exe, trace)
    data = json.loads(trace.read_bytes())
    assert data["project"] == identity and len(data["streams"]) == 2
    assert data["streams"][1]["events"][0]["id"] == '☀"\n\\\t'
    follow, _ = plan_for(tmp_path, source, profile, events=trace)
    assert follow["summary"] == {"observed": 2}
    lost = tmp_path / "lost.json"
    record(exe, lost, "--reverse-clock")
    follow, _ = plan_for(tmp_path, source, profile, events=lost)
    assert all(c["state"] == "inconclusive" and c["unseen"] == ["response"] for c in follow["checks"])


def test_cli_refuses_existing_destination(tmp_path):
    cmd = [sys.executable, ROOT / "scripts" / "instrument.py", HEART, "--profile", HEART_RULES,
           "--out", tmp_path / "review", "--json"]
    output = json.loads(subprocess.check_output(cmd))
    assert output["summary"] == {"instrument": 1}
    assert json.loads((tmp_path / "review/plan.json").read_bytes()) == output
    assert subprocess.run(cmd, capture_output=True).returncode == 2
