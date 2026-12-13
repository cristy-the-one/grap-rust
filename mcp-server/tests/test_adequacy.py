"""Audit specification questions independently of Rust training and the minimizer."""

from copy import deepcopy
from itertools import combinations, combinations_with_replacement, product
import json
import subprocess
from types import SimpleNamespace

import pygrap
import pytest

from grap_mcp.evidence import adequacy, adequacy_search, distinguish, state_inference
from grap_mcp.evidence.cargo_impact import load_links
from grap_mcp.evidence.cargo_laws import compile_laws
from grap_mcp.evidence.cargo_project import CargoProject
from grap_mcp.evidence.challenge import challenge
from grap_mcp.evidence.challenge_review import render_challenge
from grap_mcp.evidence.verification import step
from .test_cargo_impact import cargo
from .test_state_machine import EXAMPLE, _cli, timer  # noqa: F401
from .test_synthesis import _check


MAX = 2**64 - 1


def _law(*events):
    return dict(model=dict(initial="start", transitions=[
        {"from": "start", "to": "end", "event": event, "after_us": 0} for event in events]))


def _plan(rank, family, actions, read):
    return dict(rank=rank, family=family, actions=dict(**actions, read="keep"),
                outputs=dict({event: dict(kind="constant", value=0) for event in actions}, read=read))


def _threshold(cutoff, **extra):
    return dict(kind="threshold", cutoff=cutoff, low=0, high=1, **extra)


def _groups(plans, values):
    return tuple(tuple(p["rank"] for p, v in zip(plans, values) if v == label)
                 for label in dict.fromkeys(values))


def _concrete(plans, events, times):
    states = [state_inference._INITIAL[p["family"]] for p in plans]
    for event, now in zip(events, times):
        values = [state_inference._read(p, s, event, now) for p, s in zip(plans, states)]
        if len(set(values)) > 1:
            return _groups(plans, values)
        states = [state_inference._advance(state_inference._INITIAL[p["family"]], s, p["actions"][event], now)
                  for p, s in zip(plans, states)]


def test_all_symbolic_partitions_agree_with_exhaustive_small_clocks():
    events = ["tick", "reset", "read"]
    law = _law(*events)
    plans = [
        _plan(1, "stateless", dict(tick="keep", reset="keep"), _threshold(3)),
        _plan(2, "bool", dict(tick="toggle", reset="clear"), dict(kind="flag", low=0, high=1)),
        _plan(4, "u64", dict(tick="stamp", reset="clear"), _threshold(2)),
        _plan(5, "Option<u64>", dict(tick="refresh", reset="stamp"), _threshold(3, absent=0)),
        _plan(6, "Option<u64>", dict(tick="stamp", reset="clear"), dict(kind="present", low=0, high=-1)),
        _plan(7, "Option<u64>", dict(tick="stamp", reset="clear"), _threshold(1, absent=0)),
    ]
    # No cutoff exceeds three, so clipping each delay to three preserves every output.
    expected = {_concrete(plans, word, times) for word in product(events, repeat=3)
                for times in combinations_with_replacement(range(10), 3)} - {None}
    result = adequacy_search.search([law], plans, 3)
    assert {tuple(map(tuple, groups)) for groups in result["response_classes"]} == expected
    assert result["separated"] == result["pairs"] == 15
    for p in result["probes"]:
        prefix = p["history"]
        for delay in set([*range(5), MAX - (p["us"] - p["after_us"])]):
            times = [s["us"] for s in prefix] + [p["us"] - p["after_us"] + delay]
            groups = _concrete(plans, [s["event"] for s in prefix] + [p["event"]], times)
            if p["interval_us"][0] <= delay <= p["interval_us"][1]:
                assert groups == _groups(plans, p["predicted"])


def test_absent_clocks_ties_and_both_unsigned_endpoints():
    first = _plan(1, "u64", dict(tick="stamp"), _threshold(MAX))
    other = _plan(8, "stateless", dict(tick="keep"), _threshold(MAX))
    law = _law("tick", "read")
    shallow = adequacy_search.search([law], [first, other], 1)
    assert shallow["state"] == "no_difference" and shallow["unresolved"] == [[1, 8]]
    result = adequacy_search.search([law], [first, other, dict(other, rank=7)], 2)
    assert result["unresolved"] == [[8, 7]]
    q, = result["probes"]
    # Tick at zero is declared but cannot separate these designs. Varying
    # only the final delay misses this distinction at the clock limit.
    assert q["history"] == [dict(event="tick", after_us=1, us=1, expect=0)]
    assert q["us"] == MAX and q["interval_us"] == [MAX - 1, MAX - 1]
    assert q["predicted"] == [0, 1, 1]
    optional = _plan(2, "Option<u64>", dict(tick="stamp"), _threshold(0, absent=0))
    silent = _plan(5, "Option<u64>", dict(tick="refresh"), _threshold(0, absent=0))
    q, = adequacy_search.search([law], [optional, silent], 2)["probes"]
    assert q["us"] == q["after_us"] == 0 and q["predicted"] == [1, 0]
    assert q["interval_us"] == [0, MAX]


def test_declared_paths_across_all_laws_prohibit_a_question():
    a = _plan(1, "stateless", {}, _threshold(1))
    b = _plan(2, "stateless", {}, _threshold(2))
    law = _law("read")
    other = deepcopy(law)
    other["model"]["transitions"][0]["after_us"] = 1
    with pytest.raises(ValueError, match="declared path"):
        adequacy_search.search([law, other], [a, b], 2)
    result = adequacy_search.search([law], [a, b], 2, budget=2)
    assert result["state"] == "incomplete" and not result["probes"] and "separated" not in result
    assert adequacy_search.search([law], [a], 1)["state"] == "insufficient"


def test_minimum_cover_beats_greedy_and_respects_ties():
    # Four binary partitions of five designs. Largest-first takes all four.
    assert adequacy_search._minimum([15, 126, 492, 730], 1023) == (0, 2, 3)
    assert adequacy_search._minimum([3, 5, 6], 7) == (0, 1)
    assert adequacy_search._minimum([], 0) == ()


def test_joint_files_contain_only_observed_vectors_and_respect_case_limit(tmp_path):
    probes = [dict(responses=[dict(rank=i, actual=v) for i, v in enumerate(values, 1)])
              for values in [[1, 0, 0], [1, 1, 1]]]
    suite = SimpleNamespace(laws={"full": dict(cases=[{}] * 511)})
    answers = adequacy._answers(suite, None, None, probes, [], tmp_path)
    assert answers == [dict(values=[1, 1], ranks=[1]), dict(values=[0, 1], ranks=[2, 3])]
    assert not list(tmp_path.iterdir())


def test_changed_observation_test_withholds_original_matching(tmp_path):
    trial = dict(source="probe.rs", source_sha256="wrong", state="confirmed")
    (tmp_path / "probe.rs").write_text("different")
    distinguish.observe_original(SimpleNamespace(evidence=tmp_path), None, tmp_path, trial)
    assert trial["state"] == "confirmed" and trial["original"]["state"] == "incomplete"
    assert "changed" in trial["original"]["reason"] and "matches" not in trial["original"]


def test_preview_never_certifies_or_executes(timer, tmp_path, monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("unexpected process"))
    args = (CargoProject(timer), timer / "links.json", timer / "rules.json", tmp_path / "out")
    for value in (False, 0, 6, 2.5):
        with pytest.raises(ValueError, match="adequacy depth"):
            challenge(*args, adequacy=True, adequacy_depth=value)
    assert not args[-1].exists()
    preview = challenge(*args, adequacy=True, adequacy_depth=5, synthesis_limit=3)
    data, = preview["synthesis"]
    assert data["limit"] == 3 and data["proof_limit"] == 4096
    assert data["adequacy"] == dict(state="planned", depth=5)
    assert "With execution enabled" in render_challenge(preview)


def _assert_minimum(trial):
    pairs = set(combinations(trial["ranks"], 2))
    targets = pairs - set(map(tuple, trial["unresolved"]))
    splits = []
    for partition in trial["response_classes"]:
        assert sorted(sum(partition, [])) == trial["ranks"]
        splits.append(pairs - {pair for group in partition for pair in combinations(group, 2)})
    chosen = []
    for probe in trial["probes"]:
        rows = set(map(tuple, probe["separates"]))
        assert rows == splits[probe["partition"] - 1]
        chosen.append(rows)
    assert set.union(*chosen) == targets == set.union(*splits)
    assert all(set().union(*subset) != targets for subset in combinations(splits, len(chosen) - 1))


@cargo
def test_sparse_timer_rediscovers_missing_boundary_and_replays_joint_answers(timer, tmp_path):
    rules = timer / "rules.json"
    rules.write_bytes((EXAMPLE / "sparse.json").read_bytes())
    original = CargoProject(timer)
    out = tmp_path / "out"
    result = _cli(timer, out, "--adequacy")
    assert result["state"] == "passed" and "regression" not in result
    assert CargoProject(timer).revision == original.revision
    data, = result["synthesis"]
    trial = data["adequacy"]
    assert trial["state"] == "confirmed" and data["limit"] == 8
    assert trial["ranks"] == [3, 4, 5, 6, 7, 8] and trial["depth"] == 4
    assert len(trial["probes"]) == len(trial["questions"]) == 4
    assert trial["pairs"] == trial["separated"] == 15
    _assert_minimum(trial)
    first = trial["probes"][0]
    assert first["history"] == [dict(event="arm", us=1, after_us=1, expect=0)]
    assert first["interval_us"] == [99, 99] and first["us"] == 100
    assert first["gap"] == dict(kind="timing", step=2, event="sample", after_us=99, declared_us=[10, 100, 101])
    assert first["predicted"] == [1, 0, 0, 0, 0, 0]
    assert trial["original"]["matches"] == [5] and trial["original"]["values"] == [0, 1, 1, 1]
    evidence = out / "evidence"
    graph = pygrap.IndexedKnowledgeGraph(str(evidence / "graph"))
    links, _ = load_links(original, timer / "links.json")
    paths = graph.trace_paths(result["laws"]["silence"]["node"], [step("outside_model", "RequirementQuestion")])
    assert {p[-1]["to"] for p in paths["paths"]} == {q["node"] for q in trial["probes"]}
    _check(evidence, trial, "source")
    for run in [*trial["runs"], trial["original"]]:
        report = json.loads(_check(evidence, run, "report"))
        assert report["inputs"]["tests/grap_questions.rs"] == trial["source_sha256"]
        assert report["inputs"]["src/lib.rs"] == run.get("source_sha256", data["original_sha256"])
    for q, probe in zip(trial["questions"], trial["probes"]):
        paths = graph.trace_paths(probe["node"], [step("observed_on", "StateCandidate"),
                                                  step("certified_by", "VerificationCertificate")])
        assert len(paths["paths"]) == 6
        assert graph.trace_paths(probe["node"], [step("observed_original", "OriginalImplementation")])["paths"]
        assert [r["actual"] for r in probe["responses"]] == probe["predicted"]
        for row in [*probe["responses"], trial["original"]["responses"][probe["number"] - 1]]:
            assert len(set(row["logs"])) == 2
            for log in row["logs"]:
                line = f'__grap_observation {probe["number"]} {probe["event"]} {probe["us"]} {row["actual"]}'
                assert line.encode() in (evidence / log).read_bytes()
        for item in q["alternatives"]:
            sample = json.loads(_check(evidence, item, "law"))
            assert len(sample["laws"]) == 2 and q["cases"] == 82
    assert len(trial["answers"]) == 6
    for answer in trial["answers"]:
        _check(evidence, answer, "law")
        laws, _, _ = compile_laws(original, links, evidence / answer["law"])
        assert sum(len(l["cases"]) for l in laws.values()) == answer["cases"] == 85
        assert [l["cases"][0]["steps"][-1]["expect"] for l in list(laws.values())[1:]] == answer["values"]
    html = (out / "review.html").read_text(encoding="utf-8")
    assert html == render_challenge(result)
    assert "4 open questions" in html and "exactly 99 µs" in html and "15 of 15 pairs" in html
    assert "0 = quiet" in html and "1 = warning" in html
    # Evidence is tied to the saved patch, even after the initial proof check.
    laws, _, _ = compile_laws(original, links, rules, expand_replays=True)
    suite = SimpleNamespace(evidence=evidence, laws=laws)
    plan = data["candidates"][2]
    adequacy._recheck(suite, original, result, data, plan)
    (evidence / plan["patch"]).write_bytes(b"changed")
    failed = dict(depth=4)
    adequacy.assess(suite, original, result, dict(data, adequacy=failed), None, [plan], tmp_path / "refuse")
    assert failed["state"] == "incomplete" and "artifact changed" in failed["reason"]
    assert "questions" not in failed and not (tmp_path / "refuse").exists()


@cargo
def test_unconfirmed_design_observations_do_not_publish_questions(timer, tmp_path, monkeypatch):
    def missing(suite, project, law, path, steps, plans, folder, trial, build):
        for probe in trial["probes"]:
            probe["responses"] = [dict(rank=p["rank"]) for p in plans]

    monkeypatch.setattr(adequacy, "observe_candidates", missing)
    result = challenge(CargoProject(timer), timer / "links.json", timer / "rules.json",
                       tmp_path / "failed", adequacy=True, synthesis_limit=2, run=True)
    data, = result["synthesis"]
    trial = data["adequacy"]
    assert result["exit_code"] == 1 and data["verified"] == 2
    assert trial["state"] == "incomplete" and "questions" not in trial and "answers" not in trial
    assert "No questions confirmed" in render_challenge(result)
