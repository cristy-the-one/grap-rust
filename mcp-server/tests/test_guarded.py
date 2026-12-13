"""Conditional transitions must be inferred, proved and queried on the same histories."""

from collections import Counter
from copy import deepcopy
import json
import random
import shutil
import subprocess

import pytest

from grap_mcp.evidence import adequacy_search, guarded_fit, joint_policy, joint_search
from grap_mcp.evidence import state_certificate as cert, state_inference, state_product, timed
from grap_mcp.evidence.cargo_impact import load_links
from grap_mcp.evidence.cargo_laws import compile_laws
from grap_mcp.evidence.cargo_project import CargoProject
from grap_mcp.evidence.interview import open_session
from grap_mcp.evidence.joint import open_joint
from grap_mcp.evidence.state_product import MAX_US
from .test_cargo_impact import ROOT, cargo
from .test_interview import _cli
from .test_joint import _brute, _small
from .test_state_machine import _cli as challenge_cli
from .test_timed import _code, _op


EXAMPLE = ROOT / "examples/guarded-timer"


def _laws(name):
    project = CargoProject(EXAMPLE)
    links, _ = load_links(project, EXAMPLE / "links.json")
    laws, _, _ = compile_laws(project, links, EXAMPLE / f"{name}.json")
    return list(laws.values())


def _guard(kind="age", slot=0, op="ge", cutoff=4):
    if kind == "mode":
        return dict(kind=kind, value=bool(slot))
    guard = dict(kind=kind, clock=slot, op=op)
    if kind == "age":
        guard["us"] = cutoff
    return guard


@pytest.mark.parametrize("name,limit,guard,cases", [
    ("age", 3, _guard(), 286),
    ("mode", 2, _guard("mode", 1), 140),
    ("order", 2, _guard("order", 1, "gt"), 70),
])
def test_conditional_updates_explain_the_previously_unfitted_cases(name, limit, guard, cases):
    laws = _laws(name)
    assert len(laws[0]["cases"]) == cases
    assert state_inference.infer(laws, 8, expanded=True)["state"] == "no_timed_fit"
    fit = state_inference.infer(laws, limit, guarded=True)
    assert not fit["guarded"]["truncated"]
    assert fit["candidates"][0]["actions"]["feed"]["guard"] == guard
    if name == "age":
        assert [p["actions"]["feed"]["guard"]["us"] for p in fit["candidates"]] == [4, 5, 6]
        assert all(p["guard_interval_us"] == [4, 6] for p in fit["candidates"])
    for candidate in fit["candidates"]:
        code, model = cert.program(candidate), laws[0]["model"]
        cert._validate_program(code, code["actions"])
        assert cert.format_for(code) == cert.GUARDED_FORMAT
        result = state_product.explore(model, code, 4096)
        assert result["state"] == "closed"
        rows = result["invariant"]
        assert cert.check_invariant(model, code, rows)["checks"] == result["checks"]
        del code["actions"]["feed"]["guard"]
        failure = state_product.explore(model, code, 4096)
        assert failure["state"] == "counterexample"
        cert.check_counterexample(model, code, failure["steps"], failure["actual"])


def test_age_search_recomputes_clock_history_after_each_boundary(monkeypatch):
    # The second feed's age depends on whether the first one was accepted.
    actions = dict(arm=_op("stamp"), feed=_op("stamp"), read=_op())
    rows = [(0, "arm", 0, 0), (1, "feed", 3, 0), (2, "feed", 5, 0), (3, "read", 6, 0)]
    for op in ("ge", "lt"):
        lo = 1
        while lo < 8:
            guard = _guard(op=op, cutoff=lo)
            states, last = guarded_fit._simulate(rows, actions, "feed", guard)
            for k in range(lo, min(last or 8, 8) + 1):
                assert guarded_fit._simulate(rows, actions, "feed", dict(guard, us=k))[0] == states
            lo = (last or 8) + 1
    _, last = guarded_fit._simulate(rows, actions, "feed", _guard(cutoff=4))
    assert last == 5
    assert [g["us"] for g in guarded_fit._thresholds(_guard(), MAX_US, 3)] == [4, MAX_US]
    monkeypatch.setattr(guarded_fit, "MAX_WORK", 1)
    limited = state_inference.infer(_laws("age"), 8, guarded=True)
    assert limited["state"] == "no_guarded_fit" and limited["guarded"]["truncated"]


def _ordered():
    code = _code()
    code["actions"]["arm"] = _op("stamp")
    code["actions"]["reset"] = _op("keep", "stamp")
    code["actions"]["gate"] = dict(_op(mode="set"), guard=_guard("order", 1, "gt"))
    code["outputs"]["gate"] = dict(kind="constant", value=0)
    code["outputs"]["read"]["branches"] = [dict(clock="startup", cuts=[], values=[v]) for v in (0, 1)]
    return code


def test_equal_saturated_ages_preserve_stamp_order_and_ties():
    code = _ordered()
    # Both registers have saturated at age one before the comparison.
    model = dict(initial="start", terminal=["done"], transitions=[
        {"from": "start", "event": "arm", "to": "a", "expect": 0},
        {"from": "a", "event": "reset", "to": "tie", "expect": 0},
        {"from": "a", "event": "reset", "after_us": 1, "to": "new", "expect": 0},
        {"from": "tie", "event": "read", "after_us": 9, "to": "equal", "expect": 0},
        {"from": "new", "event": "read", "after_us": 8, "to": "later", "expect": 0},
        {"from": "equal", "event": "gate", "to": "off", "expect": 0},
        {"from": "later", "event": "gate", "to": "on", "expect": 0},
        {"from": "on", "event": "read", "to": "done", "expect": 1},
        {"from": "off", "event": "read", "to": "done", "expect": 0}])
    rows = state_product.explore(model, code, 20)["invariant"]
    assert cert.check_invariant(model, code, rows)["checks"] == 9
    by_state = {r["state"]: r for r in rows}
    assert by_state["later"]["memory"] == [False, 1, 1, -1]
    assert by_state["equal"]["memory"] == [False, 1, 1, 0]
    for bad in (False, 1, -1, None):
        by_state["equal"]["memory"][-1] = bad
        with pytest.raises(ValueError):
            cert.check_invariant(model, code, rows)
    # Strict and non-strict guards differ only when timestamps tie.
    alternate = deepcopy(code)
    alternate["actions"]["gate"]["guard"]["op"] = "ge"
    report = adequacy_search.search([dict(model=model)], [dict(code, rank=1), dict(alternate, rank=2)], 4)
    probe, = report["probes"]
    assert probe["predicted"] == [0, 1]
    assert [s["us"] for s in probe["history"][:2]] == [0, 0]


def test_concrete_and_saturated_execution_agree_across_guarded_writes():
    rng = random.Random(1982)
    code = _code()
    code["actions"]["read"] = dict(_op("stamp", "refresh", "toggle"), guard=_guard("order", 0, "gt"))
    code["actions"]["reset"]["guard"] = _guard(cutoff=6)
    caps = timed.limits(code)
    assert caps[0] == 6
    guards = [_guard("mode", i) for i in range(2)]
    guards += [_guard(k, i, op, 6 if i == 0 else 2) for i in range(2)
               for k, ops in (("order", ("gt", "ge")), ("age", ("lt", "ge"))) for op in ops]
    for guard in guards:
        now = 0
        stamps, memory = timed.INITIAL, (*timed.INITIAL, None)
        for i in range(100):
            delay = rng.choice([0, 1, 2, 6, 10]) if i < 99 else MAX_US - now
            now += delay
            event = "read" if i % 2 else "arm"
            action = _op(rng.choice(timed.CLOCK_ACTIONS), rng.choice(timed.CLOCK_ACTIONS),
                         rng.choice(timed.MODE_ACTIONS))
            if event == "read":
                action["guard"] = guard
            code["actions"][event] = action
            edge = dict(event=event, after_us=delay)
            actual, memory = state_product._timed_step(code, memory, edge, now, caps)
            assert actual == state_inference._read(code, stamps, event, now)
            stamps = timed.update(stamps, action, now)
            a, b = stamps[1:]
            order = None if a is None or b is None else (a > b) - (a < b)
            assert memory == (stamps[0], *(None if t is None else min(now - t, caps[j])
                                          for j, t in enumerate(stamps[1:])), order)


def test_symbolic_hidden_writes_match_all_concrete_questions():
    codes = {i: _code() for i in (1, 2, 3)}
    for i, g in enumerate((_guard(cutoff=2), _guard(op="lt", cutoff=2), _guard("mode", 0)), 1):
        codes[i]["actions"]["reset"]["guard"] = g
    pool = [joint_search._family(r, {"read.0.1": [1, 2], "read.0.2": [3, 4], "read.1.1": [1, 3]})
            for r in codes]
    concrete = [p for _, _, p in joint_policy.programs(codes, pool)]
    for exclusions in ([], [dict(events=["arm", "read"], delays=[None, None])]):
        r = joint_search.search(_small(), codes, pool, exclusions, 3, {})
        q = r["question"]
        assert q["worst_case"] == _brute(concrete, exclusions)
        counts = Counter(joint_policy._observe(p, q) for p in concrete)
        assert counts == {c["value"]: c["remaining"] for c in q["choices"]}
    assert joint_search.search(_small(), codes, pool, [], 3, {}, budget=1)["state"] == "incomplete"
    # No extra lower bound from apparently identical clock writers.
    assert not joint_policy._copies_timing(codes[1], {}, codes[2], {})


@pytest.mark.parametrize("bad", [
    None, {"kind": "mode", "value": 1}, _guard(slot=False), _guard(slot=2), _guard(cutoff=0),
    _guard(cutoff=MAX_US + 1), _guard(cutoff=True), _guard("order", 1, "lt"),
    {"kind": "order", "op": "ge", "clock": 1, "us": 1}, {"kind": "other"},
])
def test_malformed_guard_cannot_be_certified(bad):
    code = _code()
    code["actions"]["arm"]["guard"] = bad
    with pytest.raises(ValueError, match="guard|certificate"):
        cert._validate_program(code, code["actions"])


def _fixture(tmp_path, name):
    root = tmp_path / "timer"
    (root / "src").mkdir(parents=True)
    for path in ["Cargo.toml", "src/lib.rs", "links.json"]:
        shutil.copyfile(EXAMPLE / path, root / path)
    shutil.copyfile(EXAMPLE / f"{name}.json", root / "rules.json")
    return root


@cargo
@pytest.mark.parametrize("name", ["mode", "order"])
def test_compiled_guard_matches_checked_witness_and_rejects_tampering(tmp_path, name):
    root = _fixture(tmp_path, name)
    out = tmp_path / "result"
    report = challenge_cli(root, out, "--guarded", "--synthesis-limit", "2", "--adequacy", code=1)
    data, = report["synthesis"]
    assert data["verified"] == 2
    assert data["adequacy"]["state"] == ("confirmed" if name == "mode" else "no_difference")
    path = out / "evidence" / data["candidates"][0]["proof"]["certificate"]
    project, profile, rules = CargoProject(root), root / "links.json", root / "rules.json"
    assert cert.check_file(project, profile, rules, path)[name]["states"] in (5, 8)
    doc = json.loads(path.read_bytes())
    assert doc["format"] == cert.GUARDED_FORMAT
    path.write_text(json.dumps(dict(doc, format=cert.TIMED_FORMAT)))
    with pytest.raises(ValueError, match="wrong proof format"):
        cert.check_file(project, profile, rules, path)
    guard = doc["controller"]["actions"]["feed"]["guard"]
    if name == "order":
        guard["op"] = "ge"
    else:
        guard["value"] = False
    path.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="source mismatch"):
        cert.check_file(project, profile, rules, path)


@cargo
def test_guard_thresholds_are_distinct_proofs_and_the_feedback_is_explained(tmp_path):
    root = _fixture(tmp_path, "age")
    base, branch = tmp_path / "base", tmp_path / "joint"
    args = ("--guarded", "--limit", "3")
    row = _cli(root, base, *args, "--run")
    assert row["context"]["guarded"] and row["state"] == "asking"
    assert "search settings changed" in _cli(root, base, "--timed", "--limit", "3", error=True)
    j = _cli(root, base, *args, "--joint", branch, "--run")
    q = j["question"]
    assert q["guard_trace"] == row["question"]["guard_trace"]
    assert [entry["taken"] for entry in q["guard_trace"]] == [True, False, False]
    assert [entry["after"][1] for entry in q["guard_trace"]] == [5, 1, 1]
    assert j["policy"]["optimal"] and j["policy"]["worst_case"] == 2
    assert len({d["proof_sha256"] for d in j["designs"]}) == 3
    assert all(f["ranges"] == {"sample.0.1": [8, 8]} for f in j["structures"])
    page = (branch / j["folder"] / "index.html").read_text(encoding="utf-8")
    assert "update skipped" in page and "update enabled" in page
    assert q["predicted"] == [0, 1, 1]


@cargo
def test_automatic_recovery_keeps_exclusions_and_replays_both_searches(tmp_path, monkeypatch):
    root = _fixture(tmp_path, "intervals")
    base, branch = tmp_path / "base", tmp_path / "joint"
    project = CargoProject(root)
    src = open_session(project, root / "links.json", root / "rules.json", base, limit=3, depth=3, expanded=True)
    src.advance()
    joint = open_joint(src, branch)
    first = joint.advance()
    second = joint.advance(first["key"] + "=exclude")
    assert second["question"]["predicted"] == [0, -7]
    saved = _cli(root, base, "--timed", "--limit", "3", "--depth", "3", "--joint", branch,
                 "--expand", "--run", "--answer", second["key"] + "=1")
    assert saved["number"] == 5 and saved["recovery"]["guarded"]
    assert [c["remaining"] for c in saved["question"]["choices"]] == [1, 2]
    with monkeypatch.context() as m:
        m.setattr(subprocess, "run", lambda *a, **k: pytest.fail("unexpected process on replay"))
        joint = open_joint(src, branch)
        assert joint.current == saved and joint.active == [saved]
        assert [r["state"] for r in joint.rounds[-3:]] == ["conflict", "no_design", "asking"]
        assert all(r["excluded"] == second["excluded"] for r in joint.rounds[1:])
        assert len({(branch / r["folder"] / "laws.json").read_bytes() for r in joint.rounds[-3:]}) == 1
        assert all(r["decision"] is None for r in joint.rounds[-2:])
    # Simulate the five-microsecond guard. Both answers are needed.
    for expected in [0, -2]:
        q = joint.current["question"]
        assert q["us"] == q["history"][-1]["us"]
        joint.advance(joint.current["key"] + f"={expected}")
    r = joint.current
    assert r["state"] == "resolved" and r["basis"]["answers"] == [5, 6]
    assert r["designs"][0]["actions"]["feed"]["guard"]["us"] == 5
    assert open_joint(src, branch).current == r
