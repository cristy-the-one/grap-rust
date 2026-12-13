"""State synthesis must infer from input/output words and verify on fresh Rust builds."""

from hashlib import sha256
import json
import subprocess

import pygrap
import pytest

from grap_mcp.evidence import state_inference as inference, state_rust
from grap_mcp.evidence.cargo_impact import load_links
from grap_mcp.evidence.cargo_laws import compile_laws
from grap_mcp.evidence.cargo_project import CargoProject
from grap_mcp.evidence.challenge import challenge
from grap_mcp.evidence.challenge_review import render_challenge
from grap_mcp.evidence.verification import step
from .test_cargo_impact import cargo
from .test_state_machine import BROKEN, METHOD, _cli, _compile, _rules, _timer, timer  # noqa: F401


def _quiet():
    model = _timer()
    for delay in (0, 96, 97, 98, 99, 100, 101, 102):
        model["transitions"].append({"from": "off", "event": "sample", "after_us": delay, "to": "done", "expect": 0})
    return model


def _preview(timer, folder, **kwargs):
    return challenge(CargoProject(timer), timer / "links.json", timer / "rules.json", folder,
                     synthesize=True, **kwargs)["synthesis"][0]


def test_preview_is_bounded_and_does_not_execute_or_adopt_a_model(timer, tmp_path, monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("unexpected process"))
    out = tmp_path / "out"
    for limit in [True, -1, 0, 9, 1.5]:
        with pytest.raises(ValueError, match="synthesis limit"):
            _preview(timer, out, synthesis_limit=limit)
    assert not out.exists()
    p = CargoProject(timer)
    result = _preview(timer, out, synthesis_limit=1)
    assert result["state"] == "planned" and result["histories"] == 81 and result["prefixes"] == 113
    assert [s["fits"] for s in result["families"]] == [0, 0, 3, 8]
    assert [s["tried"] for s in result["families"]] == [1, 64, 27, 64]
    plan, = result["candidates"]
    assert plan["family"] == "u64" and plan["outputs"]["sample"]["cutoff"] == 100
    a, b = result["families"][0]["rejection"]["histories"]
    assert a[-1]["us"] == b[-1]["us"] == 101 and a[-1]["expect"] != b[-1]["expect"]
    assert result["fits"] == 11 and "patch" not in plan and "suite" not in plan
    assert not (out / "evidence/synthesis").exists()
    assert CargoProject(timer).revision == p.revision


def test_laws_alone_determine_actions_and_threshold_even_with_renamed_events(timer):
    rule = _quiet()
    names = dict(arm="begin", pulse="update", disarm="cancel", sample="read")
    for item in rule["transitions"]:
        item["event"] = names[item["event"]]
        if item["after_us"] > 10:
            item["after_us"] += 1234
        item["expect"] = -9 if item["expect"] else 7
    law, _ = _compile(timer, rule)
    data = inference.infer([law], 8)
    assert [s["fits"] for s in data["families"]] == [0, 0, 0, 2]
    first, second = data["candidates"]
    assert first["family"] == "Option<u64>"
    assert first["actions"] == dict(begin="stamp", cancel="clear", update="refresh", read="keep")
    assert second["actions"]["update"] == "stamp"
    assert first["outputs"]["read"] == dict(kind="threshold", low=7, high=-9, minimum=1334, cutoff=1334,
                                            absent=7, absent_observed=True)
    law["cases"].reverse()
    assert data == inference.infer([law, law], 8)
    assert inference.separate([law], data["candidates"])["predicted"] == [7, -9]


def _word(*events):
    return dict(steps=[dict(event=name, us=us, expect=expect) for name, us, expect in events])


def test_conflicting_prefixes_across_laws_and_unexpressible_outputs():
    read = ("check", 7, 0)
    a = dict(cases=[_word(read, ("next", 8, 0))])
    b = dict(cases=[_word(("check", 7, 1))])
    result = inference.infer([a, b], 2)
    assert result["state"] == "conflict" and not result["candidates"]
    assert result["conflict"] == dict(inputs=[dict(event="check", us=7)], expected=[0, 1])
    rows = [_word(("check", i, i % 2)) for i in range(3)]
    result = inference.infer([dict(cases=rows)], 2)
    assert result["state"] == "no_fit" and not result["candidates"]
    assert len(result["families"][0]["rejection"]["histories"]) == 3
    with pytest.raises(ValueError, match="distinct modeled events"):
        inference.infer([dict(cases=[_word((str(i), 0, 0)) for i in range(7)])], 1)


def test_constant_flag_and_sparse_time_have_distinct_representations():
    flag = dict(cases=[_word(("read", 1, 0)), _word(("enable", 0, 0), ("read", 1, 1))])
    first = inference.infer([flag], 2)["candidates"][0]
    assert first["family"] == "bool" and first["actions"]["enable"] == "set"
    assert first["outputs"]["enable"] == dict(kind="constant", value=0)
    end = 2**64 - 1
    clock = dict(cases=[_word(("read", 1, -3)), _word(("read", end, 2))])
    choice = inference.infer([clock], 1)["candidates"][0]
    assert choice["family"] == "stateless"
    assert choice["outputs"]["read"] == dict(kind="threshold", low=-3, high=2, minimum=2, cutoff=end)


@pytest.mark.parametrize("old,new", [
    ("armed: u64", "pub armed: u64"), ("#[derive(Default)]", "#[derive(Debug)]"),
    ("self.armed = now_us", "notify(now_us)"), ('"pulse" =>', '"extra" => (), "pulse" =>'),
    ('"disarm" => ()', '"disarm" => println!("log")'), ("pub fn step", "fn other() {} pub fn step"),
    ("match event", 'println!("log"); match event'),
])
def test_synthesis_declines_unrelated_behavior_or_unmodeled_arms(timer, tmp_path, old, new):
    (timer / "src/lib.rs").write_text(BROKEN.replace(old, new))
    data = _preview(timer, tmp_path / "out")
    assert data["state"] == "unsupported" and not data["candidates"]


def test_edits_use_byte_spans_preserving_other_items_and_crlf(timer):
    raw = "// \u00e9 struct Timer { fake: i32 }\n" + BROKEN.replace("//!", "//") + "\npub fn unrelated() -> u64 { 42 }\n"
    (timer / "src/lib.rs").write_bytes(raw.replace("\n", "\r\n").encode())
    law, _ = _compile(timer, _quiet())
    plan = inference.infer([law], 1)["candidates"][0]
    project = CargoProject(timer)
    layout = state_rust.inspect(project, METHOD, set(plan["actions"]))
    after = state_rust.implement(project, METHOD, layout, plan)
    before = project.files["src/lib.rs"]
    source = after.files["src/lib.rs"]
    assert source.startswith(before[:before.index(b"pub struct")])
    assert source.endswith(before[before.index(b"pub fn unrelated"):])
    assert b"\n" not in source.replace(b"\r\n", b"")
    assert b"last_event_us: Option<u64>" in source and b'self.pulse' not in source
    with pytest.raises(ValueError, match="unsupported"):
        project.with_state_fields(METHOD, "u64 } struct Escape {")


def test_fallthrough_result_and_clock_binding_are_preserved(timer):
    source = BROKEN.replace('panic!("unknown event")', '()').replace('now_us', 'at')
    (timer / "src/lib.rs").write_text(source)
    law, _ = _compile(timer, _quiet())
    plan = inference.infer([law], 1)["candidates"][0]
    project = CargoProject(timer)
    layout = state_rust.inspect(project, METHOD, set(plan["actions"]))
    assert layout["fallback"] == "0"
    raw = state_rust.implement(project, METHOD, layout, plan).files["src/lib.rs"]
    assert b"Some(start) if at - start >= 100" in raw and b"_ => 0," in raw


def _check(evidence, record, field):
    raw = (evidence / record[field]).read_bytes()
    key = field + "_sha256" if field in ("patch", "source") else "sha256"
    assert sha256(raw).hexdigest() == record[key]
    return raw


@cargo
def test_saved_replay_expands_and_both_patches_need_a_new_question(timer, tmp_path):
    rule = _quiet()
    rule["replay"] = [dict(event=e, after_us=t) for e, t in [
        ("arm", 1), ("pulse", 1), ("disarm", 2), ("arm", 1), ("sample", 99)]]
    rule["observations"]["0"] = "<quiet>"
    _rules(timer, rule)
    out = tmp_path / "out"
    project = CargoProject(timer)
    assert not (timer / "alternatives").exists()
    result = _cli(timer, out, "--synthesize", "--distinguish", "--diagnosis-limit", "1", code=1)
    assert result["state"] == "counterexample" and len(result["laws"]["silence"]["cases"]) == 1
    assert CargoProject(timer).revision == project.revision
    data, = result["synthesis"]
    assert data["verified"] == data["fits"] == 2 and data["cases"] == 185 and data["prefixes"] == 217
    assert data["checks"] == ["grap_witness::replay_silence", "grap_laws::law_silence"]
    comparison = data["comparison"]
    assert comparison["state"] == "distinguished"
    probe, = comparison["probes"]
    assert probe["predicted"] == [0, 1] == [r["actual"] for r in probe["responses"]]
    assert [(s["event"], s["us"]) for s in [*probe["history"], probe]] == [("pulse", 1), ("sample", 101)]
    evidence = out / "evidence"
    graph = pygrap.IndexedKnowledgeGraph(str(evidence / "graph"))
    paths = graph.trace_paths(probe["node"], [step("observed_on", "StateCandidate"),
                                              step("checked_by", "TestDefinition")])["paths"]
    assert len(paths) == 4
    test_nodes = {p[-1]["to"] for p in paths}
    original, = graph.trace_paths(result["laws"]["silence"]["node"],
                                  [step("generated", "TestDefinition")])["paths"]
    assert len(test_nodes) == 2 and original[-1]["to"] not in test_nodes
    assert all(p[-1]["properties"]["test_sha256"] in data["sources"].values() for p in paths)
    assert len(graph.trace_paths(result["laws"]["silence"]["node"],
                                [step("synthesized", "StateCandidate")])["paths"]) == 2
    for plan in data["candidates"]:
        assert plan["state"] == "verified" and plan["family"] == "Option<u64>"
        _check(evidence, plan, "patch")
        source = _check(evidence, plan, "source")
        report = json.loads(_check(evidence, plan["suite"], "report"))
        assert report["inputs"]["src/lib.rs"] == sha256(source).hexdigest()
        assert set(report["original"]) == set(data["checks"])
        for test in plan["tests"]:
            assert len(test["logs"]) == 2 and all((evidence / log).exists() for log in test["logs"])
    links, _ = load_links(project, timer / "links.json")
    for option in comparison["question"]["alternatives"]:
        _check(evidence, option, "law")
        laws, _, _ = compile_laws(project, links, evidence / option["law"])
        assert sum(len(l["cases"]) for l in laws.values()) == 186
        chosen, = inference.infer(laws.values(), 2)["candidates"]
        assert chosen["actions"] == data["candidates"][option["ranks"][0] - 1]["actions"]
    page = (out / "review.html").read_text(encoding="utf-8")
    assert page == render_challenge(result)
    assert "&lt;quiet&gt;" in page and "Option&lt;u64&gt;" in page and "pulse@1" in page


@cargo
def test_linked_check_can_refute_a_fitting_design_and_no_patch_is_written(timer, tmp_path):
    # The original startup timer warns at 100. Only the plain timestamp has this behavior.
    (timer / "tests").mkdir()
    (timer / "tests/startup.rs").write_text("""#[test]
fn existing() {
    assert_eq!(timer::Timer::default().step("sample", 100), 1);
}
""")
    profile = json.loads((timer / "links.json").read_bytes())
    profile["requirements"][0]["tests"] = ["startup::existing"]
    (timer / "links.json").write_text(json.dumps(profile))
    out = tmp_path / "out"
    data, = _cli(timer, out, "--synthesize", code=1)["synthesis"]
    assert data["verified"] == 1 and "comparison" not in data
    first, second = data["candidates"]
    assert first["state"] == "verified" and first["family"] == "u64"
    assert second["state"] == "refuted" and "startup::existing" in second["reason"]
    assert "patch" not in second and len(list(out.rglob("verified.patch"))) == 1
