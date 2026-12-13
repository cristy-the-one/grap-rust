"""A divergent private field is a clue, never a new expected public output."""

from copy import deepcopy
from hashlib import sha256
import json
import subprocess

import pygrap
import pytest

from grap_mcp.evidence import distinguish as compare
from grap_mcp.evidence.cargo_impact import load_links
from grap_mcp.evidence.cargo_laws import MAX_CASES, compile_laws
from grap_mcp.evidence.cargo_project import CargoProject
from grap_mcp.evidence.challenge import challenge
from grap_mcp.evidence.challenge_review import render_challenge
from grap_mcp.evidence.diagnosis import _Suite
from grap_mcp.evidence.state_trace import intervene, sites
from grap_mcp.evidence.verification import step
from .test_cargo_impact import cargo
from .test_state_machine import _cli, _compile, _timer, timer  # noqa: F401


def _plan(timer):
    law, _ = _compile(timer, _timer())
    layout = sites(CargoProject(timer), law)
    events = ["arm", "pulse", "disarm", "arm", "sample"]
    steps = next(c["steps"] for c in law["cases"] if [s["event"] for s in c["steps"]] == events)
    split = dict(step=3, state="off", us=4, fields={"pulse": []})
    return law, layout, steps, split


def test_preview_plans_without_exploring_and_limits_are_strict(timer, tmp_path, monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("unexpected process"))
    args = (CargoProject(timer), timer / "links.json", timer / "rules.json", tmp_path / "out")
    for value in [False, 0, 129, 2.5]:
        with pytest.raises(ValueError, match="probe limit"):
            challenge(*args, distinguish=True, probe_limit=value)
    assert not args[-1].exists()
    report = challenge(*args, distinguish=True, probe_limit=3)
    assert report["state"] == "preview"
    assert report["laws"]["silence"]["diagnosis"]["comparison"] == dict(state="planned", limit=3)
    assert "3 inputs" in render_challenge(report)
    assert not list(args[-1].rglob("grap_questions.rs"))


def test_clock_alignment_is_deterministic_and_excludes_covered_inputs(timer):
    law, layout, steps, split = _plan(timer)
    known = compare._covered([law], law["function"])
    probes = compare._probes(law, steps, [split], layout, known)
    assert len(probes) == len({(p["event"], p["us"]) for p in probes}) == 9
    first = probes[0]
    assert (first["event"], first["us"], first["after_us"]) == ("sample", 101, 97)
    assert first["anchors"] == [dict(step=2, delay_us=99), dict(step=1, delay_us=100)]
    assert first["fields"] == ["pulse"]
    assert not any(p["event"] == "arm" and p["us"] == 5 for p in probes)
    law["model"]["transitions"].reverse()
    assert compare._probes(law, steps, [split], layout, known) == probes
    # Another model can name its states differently while testing the very same call sequence.
    other = dict(law, cases=[dict(steps=[*steps[:3], dict(event="sample", us=101)])])
    covered = compare._covered([law, other], law["function"])
    assert compare._probes(law, steps, [split], layout, covered) == probes[1:]


def test_no_extensions_after_terminal_depth_or_clock_overflow(timer):
    law, layout, steps, split = _plan(timer)
    for change in (dict(state="done"), dict(step=7)):
        assert not compare._probes(law, steps, [dict(split, **change)], layout, set())
    now = 2**64 - 1
    assert not compare._probes(law, [dict(s, us=now) for s in steps], [dict(split, us=now)], layout, set())


def _reset(rank, value):
    row = dict(event="tick", us=7, actual=0, after={"ready": value})
    return dict(rank=rank, state="verified", correction=dict(rows=[row]))


def test_private_difference_alone_does_not_establish_a_public_disagreement(tmp_path):
    steps = [dict(event="tick", us=7, expect=0, to="done")]
    plans = [_reset(1, "true"), _reset(2, "false")]
    split, = compare._splits(plans, steps)
    assert split["fields"]["ready"][0] == dict(value="false", ranks=[2])
    assert not list(compare._splits([plans[0], _reset(2, "true")], steps))
    for changes in [dict(us=8), dict(actual=1), dict(after={})]:
        bad = deepcopy(plans)
        bad[1]["correction"]["rows"][0].update(changes)
        with pytest.raises(ValueError):
            list(compare._splits(bad, steps))
    law = dict(function="m", model=dict(transitions=[], terminal=["done"], depth=1))
    suite = _Suite(tmp_path, 1, "hash", [], {}, b"")
    for group, state in [(plans, "unresolved"), (plans[:1], "insufficient")]:
        result = dict(candidates=group, comparison=dict(limit=4))
        compare.distinguish(suite, None, law, {}, steps, result, tmp_path)
        assert result["comparison"]["state"] == state
        if state == "unresolved":
            assert "ready" in result["comparison"]["clarification"]
            assert not result["comparison"]["questions"]
    assert not list(tmp_path.iterdir())


def _probe(number, *outputs, prefix=3, us=100):
    return dict(number=number, prefix=prefix, us=us, responses=[
        dict(rank=i, actual=v) if v is not None else dict(rank=i, reason="unconfirmed")
        for i, v in enumerate(outputs, 1)])


def test_selects_complementary_questions_without_guessing_from_missing_runs():
    unknown = _probe(1, 0, 1, 2, None)
    a = _probe(2, 0, 0, 1, 1)
    b = _probe(3, 0, 1, 0, 1, prefix=2)
    duplicate = _probe(4, 0, 0, 1, 1, us=103)
    assert compare._select([unknown, duplicate, a, b], [1, 2, 3, 4]) == ([b, a], [])
    assert compare._select([a, unknown], [1, 2, 3, 4]) == ([a], [[1, 2], [3, 4]])
    assert compare._select([_probe(1, 1, 1)], [1, 2]) == ([], [[1, 2]])


def test_parse_only_two_matching_exact_observations(tmp_path):
    probe = dict(number=1, event="sample", us=101)
    message = b"__grap_observation 1 sample 101 -1\n"
    assert compare._observation(message, probe) == -1
    for bad in (b"", message * 2, message.replace(b"-1", b"2147483648"), message.replace(b"-1", b"1 extra"),
                message.replace(b" 1 ", b" 2 "), message.replace(b" 101 ", b" 102 "), message.replace(b"-1", b"01")):
        assert compare._observation(bad, probe) is None
    pair = dict(state="passed", trials=[dict(log="a"), dict(log="b")])
    (tmp_path / "a").write_bytes(message)
    (tmp_path / "b").write_bytes(message.replace(b"-1", b"1"))
    assert "actual" not in compare._response(probe, 2, pair, tmp_path, tmp_path)
    (tmp_path / "b").write_bytes(message)
    assert compare._response(probe, 2, pair, tmp_path, tmp_path)["actual"] == -1
    pair["state"] = "incomplete"
    assert "actual" not in compare._response(probe, 2, pair, tmp_path, tmp_path)


def test_at_suite_capacity_exports_only_the_labeled_hypothesis(timer, tmp_path):
    law, _, steps, _ = _plan(timer)
    probe = dict(_probe(1, 1, 0), event="sample", state="off", us=101, after_us=97)
    full = dict(law, definition=dict(_timer(), id="question_1"), cases=[{}] * MAX_CASES)
    suite = _Suite(tmp_path, 1, "hash", [], {"full": full}, b"")
    q = compare._question(suite, CargoProject(timer), law, steps, probe, tmp_path)
    assert not q["includes_suite"] and q["cases"] == 1
    for item in q["alternatives"]:
        rule, = json.loads((tmp_path / item["law"]).read_bytes())["laws"]
        assert rule["id"] != "question_1" and rule["transitions"][-1]["expect"] == item["value"]


def _check_runs(folder, data, comparison):
    assert sha256((folder / comparison["source"]).read_bytes()).hexdigest() == comparison["source_sha256"]
    for run in comparison["runs"]:
        path = folder / run["report"]
        assert sha256(path.read_bytes()).hexdigest() == run["sha256"]
        result = json.loads(path.read_bytes())
        assert result["inputs"]["src/lib.rs"] == data["candidates"][run["rank"] - 1]["source_sha256"]
        for probe in comparison["probes"]:
            pair = result["original"][probe["test"]]
            response = probe["responses"][run["rank"] - 1]
            assert len(response["logs"]) == len(pair["trials"]) == 2
            for log, trial in zip(response["logs"], pair["trials"]):
                assert folder / log == path.parent / trial["log"]
                raw = (folder / log).read_bytes()
                assert sha256(raw).hexdigest() == trial["sha256"]
                assert compare._observation(raw, probe) == response["actual"]


@cargo
def test_distinguishes_the_resets_and_replays_both_answers_against_both_fixes(timer, tmp_path):
    out = tmp_path / "found"
    project = CargoProject(timer)
    links, _ = load_links(project, timer / "links.json")
    original = (timer / "rules.json").read_bytes()
    report = _cli(timer, out, "--distinguish", code=1)
    assert report["state"] == "counterexample"
    assert (timer / "rules.json").read_bytes() == original and CargoProject(timer).revision == project.revision
    law = report["laws"]["silence"]
    data = law["diagnosis"]
    assert data["verified"] == 2 and data["cases"] == 81
    comparison = data["comparison"]
    assert comparison["state"] == "distinguished" and comparison["inconclusive"] == 0
    assert len(comparison["probes"]) == comparison["available"] == 9
    question, = comparison["questions"]
    assert question["includes_suite"] and question["cases"] == 82
    assert question["probe"] == 1 and "97 us" in question["prompt"]
    assert [g["ranks"] for g in question["alternatives"]] == [[2], [1]]
    assert [g["label"] for g in question["alternatives"]] == ["quiet", "warning"]
    page = (out / "review.html").read_text(encoding="utf-8")
    assert page == render_challenge(report) and "sample@101" in page and "outside the model" in page
    assert page.count("Try this expectation") == 2
    evidence = out / "evidence"
    _check_runs(evidence, data, comparison)
    graph = pygrap.IndexedKnowledgeGraph(str(evidence / "graph"))
    query = [step("tested_reset", "ResetCandidate"), step("predicts", "RequirementQuestion")]
    paths = graph.trace_paths(law["reduction"]["node"], query)["paths"]
    assert {(p[-1]["to"], p[-1]["properties"]["rank"], p[-1]["properties"]["actual"]) for p in paths} == {
        (question["node"], 1, 1), (question["node"], 2, 0)}
    for option in question["alternatives"]:
        path = evidence / option["law"]
        assert sha256(path.read_bytes()).hexdigest() == option["sha256"]
        assert json.loads(path.read_bytes())["laws"][0] == _timer()
        laws, _, _ = compile_laws(project, links, path)
        assert len(laws["silence"]["cases"]) == 81
        extra, = laws["question_1"]["cases"]
        assert [s["us"] for s in extra["steps"]] == [1, 2, 4, 101]
        assert extra["steps"][-1]["expect"] == option["value"]
        for plan in data["candidates"][:2]:
            copy, _ = intervene(project, sites(project, law), plan)
            (timer / "src/lib.rs").write_bytes(copy.files["src/lib.rs"])
            passed = plan["rank"] in option["ranks"]
            replay = _cli(timer, tmp_path / f'replay-{option["value"]}-{plan["rank"]}', rules=path,
                          code=0 if passed else 1)
            assert replay["laws"]["silence"]["state"] == "passed"
            assert replay["laws"]["question_1"]["state"] == ("passed" if passed else "counterexample")


@cargo
def test_saved_replay_expands_and_a_single_probe_still_discriminates(timer, tmp_path):
    replay = [dict(event=e, after_us=t) for e, t in [
        ("arm", 1), ("pulse", 1), ("disarm", 2), ("arm", 1), ("sample", 99)]]
    rule = dict(_timer(), replay=replay)
    rule["observations"]["0"] = "<quiet>"
    _compile(timer, rule)
    out = tmp_path / "bounded"
    report = _cli(timer, out, "--distinguish", "--probe-limit", "1", "--diagnosis-limit", "2", code=1)
    comparison = report["laws"]["silence"]["diagnosis"]["comparison"]
    assert len(comparison["probes"]) == 1 < comparison["available"]
    question, = comparison["questions"]
    assert question["cases"] == 82
    raw = json.loads((out / "evidence" / question["alternatives"][0]["law"]).read_bytes())
    assert "replay" not in raw["laws"][0]
    page = (out / "review.html").read_text(encoding="utf-8")
    assert "&lt;quiet&gt;" in page and "<quiet>" not in page


@cargo
@pytest.mark.parametrize("panic", [False, True])
def test_hidden_difference_or_rejected_call_never_invents_an_obligation(timer, tmp_path, panic):
    source = """#[derive(Default)]
pub struct Timer { held: bool }
impl Timer {
    pub fn step(&mut self, command: &str, _t: u64) -> i32 {
        match command {
            "press" => self.held = true,
            "release" => (),
            "read" => return i32::from(self.held),
            _ => unreachable!(),
        }
        0
    }
}
"""
    if panic:
        source = source.replace("match command", 'if _t > 1 { panic!("no such timing"); }\n        match command')
    (timer / "src/lib.rs").write_text(source)
    _compile(timer, dict(_timer(), depth=3, transitions=[
        dict(event="press", to="held", expect=0, after_us=1, **{"from": "off"}),
        dict(event="release", to="idle", expect=0, **{"from": "held"}),
        dict(event="read", to="done", expect=0, **{"from": "idle"})]))
    out = tmp_path / "unknown"
    result = _cli(timer, out, "--distinguish", code=1)
    data = result["laws"]["silence"]["diagnosis"]
    assert data["verified"] == 2
    comparison = data["comparison"]
    assert comparison["unseparated"] == [[1, 2]] and not comparison["questions"]
    assert comparison["state"] == ("incomplete" if panic else "unresolved")
    assert comparison["inconclusive"] == int(panic)
    assert "held" in comparison["clarification"]
    assert not list(out.rglob("if-*.json"))
