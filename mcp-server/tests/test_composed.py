"""Cross-check mode inference, coupled threshold search, proof and replay."""

from copy import deepcopy
from itertools import product
import json
import random
import shutil
import subprocess

import pytest

from grap_mcp.evidence import composed_fit as fit, state_certificate as cert, state_inference, state_product, timed
from grap_mcp.evidence.cargo_impact import load_links
from grap_mcp.evidence.cargo_laws import compile_laws
from grap_mcp.evidence.cargo_project import CargoProject
from grap_mcp.evidence.interview import open_session
from grap_mcp.evidence.interview_review import guard_lines
from grap_mcp.evidence.joint import open_joint
from grap_mcp.evidence.joint_review import description
from grap_mcp.evidence.state_product import MAX_US
from .test_cargo_impact import ROOT, cargo
from .test_interview import _cli
from .test_state_machine import _cli as challenge_cli


def _laws(example):
    root = ROOT / "examples" / example
    project = CargoProject(root)
    links, _ = load_links(project, root / "links.json")
    laws, _, _ = compile_laws(project, links, root / "rules.json")
    return list(laws.values())


def _check(model, plan):
    code = cert.program(plan)
    cert._validate_program(code, code["actions"])
    assert cert.format_for(code) == cert.GUARDED_FORMAT
    result = state_product.explore(model, code, 4096)
    assert result["state"] == "closed"
    invariant = result["invariant"]
    assert cert.check_invariant(model, code, invariant)["checks"] == result["checks"]
    return invariant


def test_monitor_has_six_separate_proofs_and_two_distinct_cancellations():
    laws = _laws("fault-monitor")
    assert len(laws[0]["cases"]) == 139
    assert state_inference.infer(laws, 8, expanded=True)["state"] == "no_timed_fit"
    result = state_inference.infer(laws, 8, composed=True)
    stats = result["composed"]
    assert stats["charts"] == 1 and not stats["truncated"] and not stats["sampled"]
    plans = result["candidates"]
    pairs = []
    for plan in plans:
        assert plan["mode_probe"] == "status"
        assert plan["guard_intervals_us"] == {"qualify": [4, 6], "recover": [7, 8]}
        actions = plan["actions"]
        assert actions["inhibit"]["clocks"] == ["clear", "clear"]
        assert actions["fail"]["clocks"] == ["stamp", "clear"]
        assert actions["pass"]["clocks"] == ["clear", "stamp"]
        pairs.append(tuple(actions[e]["guard"]["us"] for e in ("qualify", "recover")))
        _check(laws[0]["model"], plan)
    assert pairs == list(product(range(4, 7), (7, 8)))
    small = state_inference.infer(laws, 2, composed=True)
    assert small["composed"]["sampled"] and not small["composed"]["truncated"]
    assert [cert.program(p) for p in small["candidates"]] == [cert.program(plans[i]) for i in (0, -1)]


def test_relay_requires_feedback_and_a_third_mode_guard():
    law, = _laws("relay-cycle")
    assert len(law["cases"]) == 259
    assert state_inference.infer([law], 8, guarded=True)["state"] == "no_guarded_fit"
    result = state_inference.infer([law], 8, composed=True)
    plan, = result["candidates"]
    assert not result["composed"]["truncated"]
    assert plan["actions"]["arm"]["guard"] == dict(kind="mode", value=False)
    assert plan["actions"]["energize"]["clocks"] == ["clear", "stamp"]
    assert plan["actions"]["release"]["clocks"] == ["stamp", "clear"]
    assert plan["guard_intervals_us"] == {"energize": [3, 3], "release": [5, 5]}
    invariant = _check(law["model"], plan)
    for event in ("arm", "energize", "release"):
        code = deepcopy(cert.program(plan))
        del code["actions"][event]["guard"]
        assert state_product.explore(law["model"], code, 4096)["state"] == "counterexample"
        with pytest.raises(ValueError):
            cert.check_invariant(law["model"], code, invariant)


def test_probe_labels_names_and_case_order_are_not_mode_hints():
    law, = _laws("relay-cycle")
    names = dict(status="alpha", energize="zz", release="xx", arm="probe")
    for case in law["cases"]:
        case["steps"] = [dict(step) for step in case["steps"]]  # cases share prefix records
        for step in case["steps"]:
            if step["event"] == "status":
                step["expect"] = -7 if step["expect"] else 42
            step["event"] = names[step["event"]]
    shuffled = dict(cases=list(reversed(law["cases"])))
    result = state_inference.infer([shuffled], 8, composed=True)
    assert result == state_inference.infer([law], 8, composed=True)
    plan, = result["candidates"]
    assert plan["mode_probe"] == "alpha"
    assert [r["values"] for r in plan["outputs"]["alpha"]["branches"]] == [[42], [-7]]
    assert plan["guard_intervals_us"] == {"zz": [3, 3], "xx": [5, 5]}


@pytest.mark.parametrize("budget", ["MAX_WORK", "MAX_POLICIES"])
def test_cut_short_is_distinct_from_contradiction_or_no_mode(monkeypatch, budget):
    laws = _laws("relay-cycle")
    short = dict(cases=[dict(steps=[dict(event="a", us=0, expect=0)])])
    other = dict(cases=[dict(steps=[dict(event="a", us=0, expect=1)])])
    assert state_inference.infer([short, other], 4, composed=True)["state"] == "conflict"
    assert not state_inference.infer([short], 4, composed=True)["composed"]["truncated"]
    monkeypatch.setattr(fit, budget, 0)
    result = state_inference.infer(laws, 4, composed=True)
    assert result["state"] == "no_composed_fit" and result["composed"]["truncated"]


def test_bounded_sampling_never_allocates_the_unsigned_clock_domain():
    assert fit._points(((1, MAX_US), (2, MAX_US)), 8) == [(1, 2)]
    pts = fit._points(((9, MAX_US - 1), (2, MAX_US - 1)), 8)
    assert len(pts) == len(set(pts)) == 8
    assert pts[:2] == [(9, 2), (MAX_US - 1, MAX_US - 1)]
    assert fit._points(((MAX_US, MAX_US), (1, 2)), 2) == [(MAX_US, 1), (MAX_US, 2)]


def _concrete(rows, ops, point):
    """Independent two-timer oracle. A taken event starts the other timer."""
    states = [(False, None, None)]
    outcomes = {"up": set(), "down": set(), "arm": set()}
    for parent, event, now, value in rows:
        mode, a, b = states[parent]
        if event == "arm":
            if not mode:
                a = now
            outcomes[event].add(not mode)
        elif event in ("up", "down"):
            k = int(event == "down")
            stamp = (a, b)[k]
            take = stamp is not None and ((now - stamp >= point[k]) == (ops[k] == "ge"))
            outcomes[event].add(take)
            if take:
                mode, a, b = (True, None, now) if event == "up" else (False, now, None)
        elif event == "view" and value != mode:
            return None
        states.append((mode, a, b))
    return states if all(len(values) == 2 for values in outcomes.values()) else None


@pytest.mark.parametrize("ops", list(product(("ge", "lt"), repeat=2)))
@pytest.mark.parametrize("start", [0, MAX_US - 24])
def test_joint_splits_partition_the_exact_feedback_paths(ops, start):
    rng = random.Random(12)
    events = ("arm", "up", "down", "view")
    pair, gate = ("up", "down"), ("arm", False)
    cols = (dict(arm="stamp", up="clear", down="stamp"), dict(up="stamp", down="clear"))
    actions = fit._actions(events, pair, cols, ops, gate)
    # Independent histories sharing prefixes, including tied timestamps.
    histories = []
    for _ in range(50):
        t = start
        steps = [dict(event="arm", us=t, expect=0)]
        for event in ["up", "arm", "down", "up", "down", rng.choice(events[:3])]:
            t += rng.randrange(5)
            steps.append(dict(event=event, us=t, expect=0))
        histories.append(dict(steps=steps))
    rows, _ = state_inference._examples([dict(cases=histories)])
    info = dict(work=0, tried=0, splits=0, truncated=False)
    boxes = list(fit._executions(rows, [fit.EITHER] * (len(rows) + 1), actions, ((1, 6), (1, 6)), info))
    assert boxes and info["splits"] and not info["truncated"]

    def compare(traces, regions):
        for point in product(range(1, 7), repeat=2):
            paths = [states for sides, states in regions if all(lo <= n <= hi for n, (lo, hi) in zip(point, sides))]
            expected = _concrete(traces, ops, point)
            assert paths == ([] if expected is None else [expected])

    compare(rows, boxes)
    # Reveal occasional state observations. Projecting each timer in
    # isolation must still preserve every viable joint execution.
    truth = _concrete(rows, ops, (2, 3))
    observed = rows + [(i, "view", rows[i - 1][2], int(truth[i][0])) for i in range(1, len(truth), 9)]
    allowed = fit._modes(observed, "view", 1, *pair)
    effects = fit._effects(observed, allowed, pair, gate)
    bounds = []
    for column, event, op in zip(cols, pair, ops):
        viable = fit._feasible(observed, effects, column, event, info)
        bounds.append(next(axis for _, kind, axis in viable if kind == op))
    projected = list(fit._executions(observed, allowed, actions, tuple(bounds), info))
    assert projected and not info["truncated"]
    compare(observed, projected)


def _copy(tmp_path, name):
    root = tmp_path / "device"
    (root / "src").mkdir(parents=True)
    for f in ("Cargo.toml", "links.json", "rules.json", "src/lib.rs"):
        shutil.copyfile(ROOT / "examples" / name / f, root / f)
    return root


@cargo
def test_challenge_builds_the_feedback_cycle_and_rejects_replaced_guard(tmp_path):
    root, out = _copy(tmp_path, "relay-cycle"), tmp_path / "review"
    report = challenge_cli(root, out, "--composed", code=1)
    data, = report["synthesis"]
    assert data["verified"] == 1 and data["state"] == "verified"
    path = out / "evidence" / data["candidates"][0]["proof"]["certificate"]
    project, profile, rules = CargoProject(root), root / "links.json", root / "rules.json"
    assert cert.check_file(project, profile, rules, path)["relay"]["checks"] == 26
    doc = json.loads(path.read_bytes())
    doc["controller"]["actions"]["release"]["guard"]["us"] = 4
    path.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="source mismatch"):
        cert.check_file(project, profile, rules, path)


@cargo
def test_interview_compares_both_guards_and_replays_without_cargo(tmp_path, monkeypatch):
    root, source, joint = _copy(tmp_path, "fault-monitor"), tmp_path / "base", tmp_path / "joint"
    args = ("--composed", "--depth", "5", "--limit", "6")
    first = _cli(root, source, *args, "--run")
    assert first["context"]["composed"] and first["state"] == "asking"
    assert "search settings changed" in _cli(root, source, "--guarded", "--depth", "5", "--limit", "6", error=True)
    project = CargoProject(root)
    base = open_session(project, root / "links.json", root / "rules.json", source, composed=True, limit=6, depth=5)
    session = open_joint(base, joint)
    row = session.advance()
    assert row["question"]["predicted"] == [0, 1, 0, 1, 0, 1]
    assert row["remaining"] == 6 and row["policy"]["optimal"] and row["policy"]["worst_case"] == 3
    entries = row["question"]["guard_trace"]
    assert len(entries) == 12
    lines = list(guard_lines(entries))
    assert len(lines) == 3 and "mode 0 → 1" in lines[0]
    assert "mode 1 → 0" in lines[1] and "update skipped" in lines[2]
    assert len({d["proof_sha256"] for d in row["designs"]}) == 6
    page = (joint / row["folder"] / "index.html").read_text(encoding="utf-8")
    assert "recover if clock 2 age ≥ 7 µs" in page and "mode 1 → 0" in page
    assert session.search_stage == "composed"
    for value, count in [(0, 3), (0, 2), (1, 1)]:
        row = session.advance(f'{row["key"]}={value}')
        assert row["remaining"] == count
    assert row["basis"]["answers"] == [1, 2, 3] and row["state"] == "resolved"
    summary = description(row["structures"][0], row["designs"][0])
    assert "qualify if clock 1 age ≥ 5 µs" in summary and "recover if clock 2 age ≥ 7 µs" in summary
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("unexpected process on replay"))
    assert open_joint(base, joint).current == row


@cargo
def test_exhausted_single_guard_search_expands_once_and_preserves_the_answer(tmp_path, monkeypatch):
    from .test_guarded import _fixture

    root, source, joint = _fixture(tmp_path, "age"), tmp_path / "base", tmp_path / "joint"
    project = CargoProject(root)
    base = open_session(project, root / "links.json", root / "rules.json", source, guarded=True, limit=3)
    base.advance()
    session = open_joint(base, joint)
    first = session.advance()
    # A third status value breaks the single-guard designs and also rules
    # out the binary-mode grammar. It is not a contradictory requirement.
    answer = first["key"] + "=42"
    last = _cli(root, source, "--guarded", "--limit", "3", "--joint", joint, "--run", "--expand", "--answer", answer)
    assert last["state"] == "no_design" and last["recovery"]["composed"]
    assert last["recovery"]["agreement"]["state"] == "consistent"
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("unexpected process on replay"))
    session = open_joint(base, joint)
    assert session.current == last and not session.can_expand
    assert [r["state"] for r in session.rounds[1:]] == ["conflict", "no_design", "no_design"]
    assert session.rounds[2]["recovery"]["guarded"]
    assert len({(joint / r["folder"] / "laws.json").read_bytes() for r in session.rounds[1:]}) == 1
