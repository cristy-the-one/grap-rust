"""Independent clocks, repeated output regions and mode-dependent timing."""

from collections import Counter
from copy import deepcopy
from itertools import product
import json

import pytest

from grap_mcp.evidence import adequacy_search, joint_policy, joint_search, state_certificate as cert
from grap_mcp.evidence import state_inference, state_product, timed, timed_fit
from grap_mcp.evidence.cargo_impact import load_links
from grap_mcp.evidence.cargo_laws import compile_laws
from grap_mcp.evidence.cargo_project import CargoProject
from grap_mcp.evidence.induction_models import with_cutoffs
from grap_mcp.evidence.interview import open_session
from grap_mcp.evidence.joint import open_joint
from grap_mcp.evidence.state_product import MAX_US
from .test_cargo_impact import ROOT, cargo
from .test_interview import _cli
from .test_joint import _brute, _small


DUAL = ROOT / "examples/dual-clock"


def _dual():
    project = CargoProject(DUAL)
    profile = DUAL / "links.json"
    rules = DUAL / "rules.json"
    links, _ = load_links(project, profile)
    laws, _, _ = compile_laws(project, links, rules)
    return list(laws.values())


def _op(a="keep", b="keep", mode="keep"):
    return dict(clocks=[a, b], mode=mode)


def _code():
    return dict(family="timed",
                actions=dict(arm=_op("stamp", "stamp"), reset=_op("keep", "stamp", "toggle"), read=_op()),
                outputs=dict(arm=dict(kind="constant", value=0), reset=dict(kind="constant", value=0),
                             read=dict(kind="regions", branches=[
                                 dict(clock=0, cuts=[2, 4], values=[0, -7, 0], absent=0),
                                 dict(clock=1, cuts=[3], values=[0, 1], absent=0)])))


def test_separate_clocks_are_necessary_and_the_bounds_are_exact(monkeypatch):
    laws = _dual()
    assert len(laws[0]["cases"]) == 170
    assert state_inference.infer(laws, 8)["state"] == "no_fit"
    search = state_inference.infer(laws, 8, expanded=True)
    assert not search["timed"]["truncated"]
    code = cert.program(search["candidates"][0])
    assert code["actions"]["start"] == _op("stamp", "stamp")
    assert code["actions"]["feed"] == _op("keep", "stamp")
    assert code["actions"]["toggle"] == _op(mode="toggle")
    model = laws[0]["model"]
    explored = state_product.explore(model, code, 5)
    assert explored["state"] == "closed" and explored["states"] == 5
    rows = explored["invariant"]
    assert cert.check_invariant(model, code, rows)["checks"] == 40
    bounds = timed.ranges(dict(controller=code, invariants=dict(phases=rows)), {"phases": model})
    assert bounds == {"session.0.1": [5, 5], "session.0.2": [10, 10],
                      "silence.0.1": [8, 8], "silence.1.1": [4, 4]}
    for key, (cut, _) in bounds.items():
        for offset in (-1, 1):
            wrong = with_cutoffs(code, {key: cut + offset})
            failure = state_product.explore(model, wrong, 50)
            assert failure["state"] == "counterexample"
            cert.check_counterexample(model, wrong, failure["steps"], failure["actual"])
    assert state_product.explore(model, code, 4)["state"] == "incomplete"
    monkeypatch.setattr(timed_fit, "MAX_WORK", 1)
    limited = state_inference.infer(laws, 8, expanded=True)
    assert limited["state"] == "no_timed_fit" and limited["timed"]["truncated"]


def test_saturation_matches_timestamp_execution_for_all_writers_and_both_modes():
    code = _code()
    caps = timed.limits(code)
    for mode, a, b, delay in product([False, True], [None, 0, 9], [None, 1, 10], [0, 1, 2, 4, MAX_US - 10]):
        stored = mode, a, b
        now = 10 + delay
        edge = dict(event="read", after_us=delay)

        def capped(state, time):
            return state[0], *(None if t is None else min(time - t, caps[i]) for i, t in enumerate(state[1:]))

        for first, second, switch in product(timed.CLOCK_ACTIONS, timed.CLOCK_ACTIONS, timed.MODE_ACTIONS):
            op = code["actions"]["read"] = _op(first, second, switch)
            result, after = state_product._timed_step(code, capped(stored, 10), edge, now, caps)
            assert result == state_inference._read(code, stored, "read", now)
            assert after == capped(timed.update(stored, op, now), now)


def test_zero_delay_cycles_and_the_last_nonwrapping_tick():
    code = _code()
    branches = code["outputs"]["read"]["branches"]
    branches[0] = dict(clock="startup", cuts=[MAX_US], values=[0, -7])
    branches[1] = dict(clock=1, cuts=[1], values=[0, -7], absent=0)
    model = dict(initial="start", terminal=["done"], transitions=[
        {"from": "start", "event": "arm", "after_us": MAX_US - 1, "to": "live", "expect": 0},
        {"from": "live", "event": "reset", "to": "live", "expect": 0},
        {"from": "live", "event": "read", "to": "done", "expect": 0},
        {"from": "live", "event": "read", "after_us": 1, "to": "done", "expect": -7},
        {"from": "live", "event": "read", "after_us": 2, "to": "done", "expect": 123}])
    result = state_product.explore(model, code, 3)
    assert result["overflow"] == 2 and result["state"] == "closed"
    rows = result["invariant"]
    assert cert.check_invariant(model, code, rows)["overflow"] == 2
    assert timed.ranges(dict(controller=code, invariants={"m": rows}), {"m": model}) == {
        "read.0.1": [MAX_US, MAX_US], "read.1.1": [1, 1]}
    for bad in ([1, 0, 0], [False, 1, 0], [False, None], [False, 0, True]):
        edited = deepcopy(rows)
        edited[1]["memory"] = bad
        with pytest.raises(ValueError):
            cert.check_invariant(model, code, edited)
    rows[-1]["via"][0] = 0
    with pytest.raises(ValueError):
        cert.check_invariant(model, code, rows)


def test_non_monotone_startup_levels_and_an_unrepresentable_fifth_region():
    cases = [dict(steps=[dict(event="read", us=t, expect=v)])
             for t, v in enumerate([0, -1, 0, 1, 0])]
    fit = state_inference.infer([dict(cases=cases[:4])], 8, expanded=True)
    rule, = fit["candidates"][0]["outputs"]["read"]["branches"]
    assert rule == dict(clock="startup", cuts=[1, 2, 3], values=[0, -1, 0, 1])
    assert state_inference.infer([dict(cases=cases)], 8, expanded=True)["state"] == "no_timed_fit"
    cases[-1]["steps"][0]["us"] = 3
    assert state_inference.infer([dict(cases=cases)], 8, expanded=True)["state"] == "conflict"


@pytest.mark.parametrize("change", [
    {"cuts": [2, 2]}, {"cuts": [4, 2]}, {"cuts": [0, 2]}, {"cuts": [True, 4]},
    {"clock": False}, {"clock": 2}, {"absent": 2**31}, {"values": [0, 0, 1]}, {"values": [0, 1]},
    {"values": [0, 1, True]}, {"cuts": [2, 4, 5, 6], "values": [0, 1, 0, 1, 0]},
])
def test_checker_rejects_malformed_timing_instructions(change):
    code = _code()
    code["outputs"]["read"]["branches"][0].update(change)
    with pytest.raises(ValueError):
        cert._validate_program(code, code["actions"])


def test_symbolic_clock_cells_and_split_counts_match_exhaustive_enumeration():
    codes = {1: _code(), 2: _code()}
    codes[2]["actions"]["reset"] = _op("stamp", "keep", "set")
    codes[2]["outputs"]["read"]["branches"][1]["values"] = [0, -7]
    ranges = {"read.0.1": [1, 2], "read.0.2": [3, 4], "read.1.1": [1, 3]}
    all_programs = [joint_search._family(i, ranges) for i in codes]
    cuts = [dict(events=["arm", "read"], delays=[None, None]),
            dict(events=["reset", "read"], delays=[0, None])]
    for pool in (all_programs, all_programs[:1]):
        concrete = list(joint_policy.programs(codes, pool))
        for blocked in ([], cuts):
            laws = _small()
            first = joint_search.search(laws, codes, pool, blocked, 3, {})
            q = first["question"]
            assert q["worst_case"] == _brute([p for _, _, p in concrete], blocked)
            counts = Counter(joint_policy._observe(p, q) for _, _, p in concrete)
            assert counts == {c["value"]: c["remaining"] for c in q["choices"]}
            for choice in q["choices"]:
                chosen = list(joint_policy.programs(codes, choice["structures"]))
                assert chosen == [entry for entry in concrete if joint_policy._observe(entry[2], q) == choice["value"]]
            policy, _ = joint_policy.build(first, laws, dict(laws[0], requirement="TIMER"), codes, blocked, 3, 10)
            assert policy["resolved"] == len(concrete)
            assert policy["worst_case"] >= policy["lower_bound"]
    early = with_cutoffs(codes[1], {"read.0.1": 1, "read.0.2": 3})
    for delay, expected in [(1, (0, -7)), (3, (-7, 0))]:
        steps = [dict(event="arm", us=0, after_us=0), dict(event="read", us=delay, after_us=delay)]
        assert adequacy_search._probe([codes[1], early], steps, expected, {})["interval_us"] == [delay, delay]


def test_an_extra_structural_question_requires_a_copy_for_every_informative_answer():
    code, rival = _code(), _code()
    rival["outputs"]["read"]["branches"].pop()
    f = joint_search._family(1, {"read.0.1": [1, 2], "read.0.2": [3, 4], "read.1.1": [3, 3]})
    g = joint_search._family(2, {"read.0.1": [1, 2], "read.0.2": [3, 4]})
    check = joint_policy._copies_timing
    assert check(code, f["ranges"], rival, g["ranges"])
    assert not check(code, dict(f["ranges"], **{"read.1.1": [2, 3]}), rival, g["ranges"])
    assert not check(code, f["ranges"], rival, dict(g["ranges"], **{"read.0.2": [4, 4]}))
    rival["actions"]["arm"] = _op()
    assert not check(code, f["ranges"], rival, g["ranges"])


@cargo
def test_timed_interview_rechecks_rust_and_seals_the_selected_grammar(tmp_path):
    base, branch = tmp_path / "source", tmp_path / "joint"
    assert "--expand needs --joint" in _cli(DUAL, base, "--expand", "--run", error=True)
    assert "use --joint" in _cli(DUAL, base, "--timed", "--induce", branch, error=True)
    row = _cli(DUAL, base, "--timed", "--run")
    assert row["context"]["expanded"] and row["state"] == "asking" and len(row["designs"]) == 2
    assert "search settings changed" in _cli(DUAL, base, error=True)
    project = CargoProject(DUAL)
    profile = DUAL / "links.json"
    source = open_session(project, profile, DUAL / "rules.json", base, expanded=True)
    joint = open_joint(source, branch)
    question = joint.advance()
    assert [c["remaining"] for c in question["question"]["choices"]] == [1, 1]
    result = joint.advance(question["key"] + "=0")
    assert result["state"] == "resolved" and open_joint(source, branch).current == result
    folder = branch / result["folder"]
    path = folder / "check/evidence" / result["designs"][0]["certificate"]
    assert cert.check_file(project, profile, folder / "laws.json", path)["phases"]["states"] == 5
    doc = json.loads(path.read_bytes())
    assert doc["format"] == cert.TIMED_FORMAT
    doc["format"] = cert.FORMAT
    path.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="wrong proof format"):
        cert.check_file(project, profile, folder / "laws.json", path)
    with pytest.raises(ValueError, match="changed evidence"):
        open_joint(source, branch)
