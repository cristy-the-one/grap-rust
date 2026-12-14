"""Identify finite controller memory from evidence without model-state hints."""

from copy import deepcopy
from itertools import product
import json
import random
import shutil
import subprocess

import pygrap
import pytest

from grap_mcp.evidence import adequacy_search, hidden, hidden_fit, joint_search
from grap_mcp.evidence import state_certificate as cert, state_inference as inference, state_product
from grap_mcp.evidence.cargo_impact import load_links
from grap_mcp.evidence.cargo_laws import compile_laws
from grap_mcp.evidence.cargo_project import CargoProject
from grap_mcp.evidence.interview import open_session
from grap_mcp.evidence.joint import open_joint
from grap_mcp.evidence.state_product import MAX_US
from grap_mcp.evidence.verification import step
from .test_cargo_impact import ROOT, cargo
from .test_interview import _cli
from .test_state_machine import _cli as challenge_cli


EXAMPLE = ROOT / "examples/link-watcher"


def _laws():
    project = CargoProject(EXAMPLE)
    links, _ = load_links(project, EXAMPLE / "links.json")
    laws, _, _ = compile_laws(project, links, EXAMPLE / "rules.json")
    return list(laws.values())


def _case(*trace):
    now, steps = 0, []
    for event, delay, output in trace:
        now += delay
        steps.append(dict(us=now, event=event, expect=output))
    return dict(steps=steps)


def _assert_fits(plan, cases):
    for case in cases:
        state = hidden.INITIAL
        for row in case["steps"]:
            event, now = row["event"], row["us"]
            assert hidden.read(plan, state, event, now) == row["expect"]
            state = hidden.advance(state, plan["actions"][event], now)


def test_five_states_from_notifications_alone_and_all_ten_separating_pairs():
    laws = _laws()
    assert [len(law["cases"]) for law in laws] == [146, 4]
    for flag in ("expanded", "guarded", "composed"):
        assert not inference.infer(laws, 8, **{flag: True})["candidates"]
    fit = inference.infer(laws, 8, hidden=True)
    stats = fit["hidden"]
    assert not stats["truncated"] and not stats["sampled"]
    assert fit["prefixes"] == 292
    # Drop every model name, transition, claim and source hint. Reverse
    # the cases and combine the two laws into a single observation set.
    cases = [dict(steps=[{k: row[k] for k in ("us", "event", "expect")} for row in case["steps"]])
             for law in laws for case in law["cases"]]
    assert inference.infer([dict(cases=cases[::-1])], 8, hidden=True) == fit
    assert [p["actions"]["good"]["cuts"] for p in fit["candidates"]] == [[2], [3], [4]]
    models = {l["model"]["id"]: l["model"] for l in laws}
    for plan in fit["candidates"]:
        assert not plan["defaults"] and plan["states"] == plan["lower_bound"] == 5
        _assert_fits(plan, cases)
        code = cert.program(plan)
        cert._validate_program(code, {"miss", "good"})
        assert cert.format_for(code) == cert.HIDDEN_FORMAT
        assert cert.check_separation(models, code, 5, plan["distinctions"]) == dict(
            states=5, minimum=5, pairs=10, exact_delays=True)
        for model in models.values():
            proof = state_product.explore(model, code, 4096)
            assert proof["state"] == "closed"
            assert cert.check_invariant(model, code, proof["invariant"])["checks"] == proof["checks"]
            proof["invariant"][0]["memory"] = False
            with pytest.raises(ValueError, match="invalid hidden state"):
                cert.check_invariant(model, code, proof["invariant"])


def test_assumed_transitions_are_disclosed_and_drop_out_with_more_evidence():
    laws = _laws()
    sparse = inference.infer(laws[:1], 2, hidden=True)
    assert sparse["hidden"]["sampled"]
    assert [p["actions"]["good"]["cuts"] for p in sparse["candidates"]] == [[2], [4]]
    assert sparse["candidates"][0]["defaults"] == [
        dict(state=i, event="good", band=0, copied_band=1) for i in range(4)]
    assert not inference.infer(laws, 2, hidden=True)["candidates"][0]["defaults"]


def test_separation_rejects_spliced_paths_and_missing_or_duplicate_pairs():
    laws = _laws()
    models = {l["model"]["id"]: l["model"] for l in laws}
    plan = inference.infer(laws, 1, hidden=True)["candidates"][0]
    pairs = plan["distinctions"]
    with pytest.raises(ValueError, match="lower bound"):
        cert.check_separation(models, plan, 5, pairs[1:])
    with pytest.raises(ValueError, match="duplicate"):
        cert.check_separation(models, plan, 5, [pairs[1], *pairs[1:]])
    altered = deepcopy(pairs)
    altered[0]["paths"][0][-1]["expect"] = False
    with pytest.raises(ValueError, match="invalid distinguishing input"):
        cert.check_separation(models, plan, 5, altered)
    # Both segments are legal, but no law permits this full history.
    altered = deepcopy(pairs)
    altered[0]["paths"][0] = [dict(event="good", after_us=1, expect=0),
                               dict(event="good", after_us=4, expect=0)]
    with pytest.raises(ValueError, match="single law"):
        cert.check_separation(models, plan, 5, altered)


def test_witness_using_equal_bands_does_not_claim_equal_raw_delays():
    law = dict(cases=[_case(("b", 1, 0)), _case(("a", 0, 0), ("b", 3, 1))])
    model = dict(initial="z", transitions=[
        {"from": "z", "event": "a", "after_us": 0, "to": "a", "expect": 0},
        {"from": "z", "event": "b", "after_us": 1, "to": "b", "expect": 0},
        {"from": "a", "event": "b", "after_us": 3, "to": "b", "expect": 1}])
    plan, = inference.infer([law], 1, hidden=True)["candidates"]
    assert plan["states"] == 2 and not plan["delay_intervals"]
    assert cert.check_separation({"m": model}, plan, 2, plan["distinctions"])["exact_delays"] is False


def test_silent_timed_update_splits_symbolic_successors_before_next_read():
    law = dict(cases=[_case(("read", 0, 0)), _case(("tick", 1, 0), ("read", 0, 1)),
                      _case(("tick", 4, 0), ("read", 0, 0))])
    law["model"] = dict(initial="z", terminal=["stop"], transitions=[
        {"from": "z", "event": "read", "after_us": 0, "to": "stop", "expect": 0},
        {"from": "z", "event": "tick", "after_us": 1, "to": "one", "expect": 0},
        {"from": "z", "event": "tick", "after_us": 4, "to": "none", "expect": 0},
        {"from": "one", "event": "read", "after_us": 0, "to": "stop", "expect": 1},
        {"from": "none", "event": "read", "after_us": 0, "to": "stop", "expect": 0}])
    plans = inference.infer([law], 3, hidden=True)["candidates"]
    codes = {plan["rank"]: cert.program(plan) for plan in plans}
    docs = {k: dict(controller=p, invariants={}) for k, p in codes.items()}
    pool = joint_search.families(docs, {})
    assert all(f["ranges"] == {} for f in pool)
    assert joint_search.search([law], codes, pool, [], 1, {})["state"] == "unresolved"
    q = joint_search.search([law], codes, pool, [], 2, {})["question"]
    assert q["event"] == "read" and q["after_us"] == 0
    assert q["history"] == [dict(event="tick", us=2, after_us=2, expect=0)]
    assert q["predicted"] == [0, 1, 1]
    result = adequacy_search.search([law], plans, 2)
    assert result["separated"] == 3 and not result["unresolved"]


def test_both_inter_event_boundaries_and_last_u64_tick_are_exact():
    law = dict(cases=[_case(("x", t, v)) for t, v in [(0, 7), (1, -8), (MAX_US-1, -8), (MAX_US, 7)]])
    plan, = inference.infer([law], 8, hidden=True)["candidates"]
    assert plan["states"] == 1 and plan["actions"]["x"]["cuts"] == [1, MAX_US]
    _assert_fits(plan, law["cases"])
    # The second cutoff applies to this gap alone, not absolute startup time.
    assert hidden.read(plan, (0, 1), "x", MAX_US) == -8
    points = hidden_fit._points((("a", 1, MAX_US), ("b", 4, 5)), 8)
    assert len(set(points)) == 9 and points[:2] == [(1, 4), (MAX_US, 5)]


@pytest.mark.parametrize("name", ["MAX_WORK", "MAX_NODES", "MAX_ALPHABETS"])
def test_budgets_and_observational_conflicts_are_distinct(monkeypatch, name):
    law = dict(cases=[_case(("e", 0, 1)), _case(("e", 1, 2))])
    monkeypatch.setattr(hidden_fit, name, 0)
    result = inference.infer([law], 3, hidden=True)
    assert result["state"] == "no_hidden_fit" and result["hidden"]["truncated"]
    law["cases"].append(_case(("e", 1, 0)))
    assert inference.infer([law], 3, hidden=True)["state"] == "conflict"


@pytest.mark.parametrize("change", [
    lambda a, o: a["good"]["cuts"].__setitem__(0, True),
    lambda a, o: a["good"]["cuts"].__setitem__(0, 0),
    lambda a, o: a["good"]["next"].pop(),
    lambda a, o: a["miss"]["next"][0].__setitem__(0, 5),
    lambda a, o: a["miss"]["next"][0].__setitem__(0, False),
    lambda a, o: o["miss"]["values"][1].append(1),
    lambda a, o: o["miss"]["values"][0].__setitem__(0, 2**31),
    lambda a, o: o["good"].update(kind="constant"),
])
def test_bad_mealy_tables_cannot_be_certified(change):
    plan = inference.infer(_laws(), 1, hidden=True)["candidates"][0]
    code = cert.program(plan)
    change(code["actions"], code["outputs"])
    with pytest.raises(ValueError, match="state|delays"):
        cert._validate_program(code, code["actions"])


def test_minimum_size_matches_exhaustive_enumeration_of_two_state_machines():
    # Two events, two binary result values and a binary destination for
    # every cell. Each of the 256 machines supplies a different training set.
    rng = random.Random(12)
    for cells in product(range(4), repeat=4):
        cases = []
        for _ in range(6):
            state, steps = 0, []
            for _ in range(rng.randint(1, 6)):
                event = rng.randrange(2)
                state, label = divmod(cells[2 * state + event], 2)
                steps.append(("ab"[event], 0, label))
            cases.append(_case(*steps))
        one_state = any(all(outputs["ab".index(s["event"])] == s["expect"]
                            for c in cases for s in c["steps"]) for outputs in product((0, 1), repeat=2))
        fit = inference.infer([dict(cases=cases)], 8, hidden=True)
        assert fit["candidates"] and not fit["hidden"]["truncated"]
        for plan in fit["candidates"]:
            assert plan["states"] == (1 if one_state else 2)
            _assert_fits(plan, cases)


def _fixture(tmp_path):
    root = tmp_path / "device"
    (root / "src").mkdir(parents=True)
    for name in ("Cargo.toml", "links.json", "rules.json", "src/lib.rs"):
        shutil.copyfile(EXAMPLE / name, root / name)
    return root


@cargo
def test_short_training_depth_uses_real_counterexamples_to_refine_the_table(tmp_path):
    root, out = _fixture(tmp_path), tmp_path / "result"
    rules = root / "rules.json"
    content = json.loads(rules.read_bytes())
    content["laws"] = [dict(content["laws"][0], depth=6)]
    rules.write_text(json.dumps(content))
    report = challenge_cli(root, out, "--hidden", "--synthesis-limit", "2", code=1)
    data, = report["synthesis"]
    first, second = data["candidates"]
    assert first["state"] == "refuted"
    counter = first["proof"]["counterexample"]
    assert len(counter["steps"]) == 8 and len(counter["logs"]) == 2
    assert second["state"] == "verified" and second["refinements"] == [counter["test"]]
    assert second["family"] == "hidden"
    assert cert.check_file(CargoProject(root), root / "links.json", rules,
                           out / "evidence" / second["proof"]["certificate"])["link"]["checks"] == 11


@cargo
def test_joint_interview_proves_the_lower_bound_indexes_the_witnesses_and_replays(tmp_path, monkeypatch):
    root = _fixture(tmp_path)
    source, joint = tmp_path / "source", tmp_path / "joint"
    args = ("--hidden", "--law", "link", "--depth", "5")
    assert "separately" in _cli(root, source, *args, "--guarded", error=True)
    assert "use --joint" in _cli(root, source, *args, "--deadlines", joint, error=True)
    row = _cli(root, source, *args, "--run")
    assert row["context"]["hidden"] and row["state"] == "asking"
    assert "search settings changed" in _cli(root, source, "--law", "link", "--depth", "5", error=True)
    check = source / row["folder"] / "check"
    data, = json.loads((check / "challenge.json").read_bytes())["synthesis"]
    graph = pygrap.IndexedKnowledgeGraph(str(check / "evidence/graph"))
    page = (check / "review.html").read_text(encoding="utf-8")
    assert "At least 5 states required" in page and "Which histories" in page
    assert len(data["candidates"]) == data["verified"] == 3
    for p in data["candidates"]:
        node = p["proof"]["node"]
        moves = graph.trace_paths(node, [step("has_state", "ControllerState"),
                                         step("accepts", "ControllerTransition")])["paths"]
        assert len(moves) == 15
        pairs = graph.trace_paths(node, [step("distinguished_by", "StateDistinction"),
                                         step("compares", "ControllerState")])["paths"]
        assert len(pairs) == 20
        assert {path[-1]["to"] for path in pairs} == {path[0]["to"] for path in moves}
    project = CargoProject(root)
    base = open_session(project, root / "links.json", root / "rules.json", source, hidden=True, law="link", depth=5)
    session = open_joint(base, joint)
    first = session.advance()
    assert first["question"]["state_trace"] == row["question"]["state_trace"]
    assert first["policy"]["optimal"] and first["policy"]["worst_case"] == 2
    assert first["question"]["predicted"] == [-1, 0, 0]
    assert [r["path"] for r in first["question"]["state_trace"]] == [[0, 1, 2, 3, 4]] * 3
    assert [r["target"] for r in first["question"]["state_trace"]] == [0, 4, 4]
    second = session.advance(first["key"] + "=0")
    assert second["question"]["after_us"] == 3
    final = session.advance(second["key"] + "=-1")
    assert final["state"] == "resolved" and final["basis"]["answers"] == [1, 2]
    selected, = final["designs"]
    assert selected["actions"]["good"]["cuts"] == [3]
    folder = joint / final["folder"]
    page = (folder / "index.html").read_text(encoding="utf-8")
    assert "Selected controller" in page and "good ≥ 3 µs" in page and "-1 → S0" in page
    rules, path = folder / "laws.json", folder / "check/evidence" / selected["certificate"]
    with monkeypatch.context() as m:
        m.setattr(subprocess, "run", lambda *a, **k: pytest.fail("unexpected process on replay"))
        assert open_joint(base, joint).current == final
        details = {}
        cert.check_file(project, root / "links.json", rules, path, details=details)
        assert details == dict(states=5, minimum=5, pairs=10, exact_delays=True)
    doc = json.loads(path.read_bytes())
    assert doc["format"] == cert.HIDDEN_FORMAT
    original = deepcopy(doc)
    doc["distinctions"][0]["paths"][0][-1]["expect"] = 42
    path.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="single law"):
        cert.check_file(project, root / "links.json", rules, path)
    original["controller"]["actions"]["good"]["cuts"] = [4]
    path.write_text(json.dumps(original))
    with pytest.raises(ValueError, match="source mismatch"):
        cert.check_file(project, root / "links.json", rules, path)
