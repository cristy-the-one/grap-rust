"""State hypotheses must survive changes of both clock and history before receiving credit."""

from copy import deepcopy
from hashlib import sha256
import json
import subprocess

import pygrap
import pytest

from grap_mcp.evidence import generalize as gen
from grap_mcp.evidence.cargo_impact import load_links
from grap_mcp.evidence.cargo_laws import compile_laws
from grap_mcp.evidence.cargo_project import CargoProject
from grap_mcp.evidence.challenge import challenge
from grap_mcp.evidence.challenge_review import render_challenge
from grap_mcp.evidence.diagnosis import _Suite
from grap_mcp.evidence.distinguish import _covered, _observation
from grap_mcp.evidence.verification import step
from .test_cargo_impact import cargo
from .test_state_machine import EXAMPLE, METHOD, _cli, _compile, _rules, _timer, timer  # noqa: F401


def _seed(timer):
    law, _ = _compile(timer, _timer())
    events = ["arm", "pulse", "disarm", "arm", "sample"]
    steps = next(c["steps"] for c in law["cases"] if [s["event"] for s in c["steps"]] == events)
    seed = dict(number=1, prefix=3, state="off", event="sample", after_us=97, us=101,
                responses=[dict(rank=1, actual=1), dict(rank=2, actual=0)])
    return law, dict(probes=[seed], questions=[dict(probe=1)]), steps


def _rule(data, expect=0, scope="state"):
    one, = [r for r in data["rules"] if r["expect"] == expect and r["scope"] == scope]
    return one


def test_preview_is_explicit_and_never_runs_cargo(timer, tmp_path, monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("unexpected process"))
    args = (CargoProject(timer), timer / "links.json", timer / "rules.json", tmp_path / "out")
    for limit in [True, -1, 0, 513, 3.5]:
        with pytest.raises(ValueError, match="generalization limit"):
            challenge(*args, generalize=True, generalize_limit=limit)
    assert not args[-1].exists()
    report = challenge(*args, generalize=True, generalize_limit=21)
    comparison = report["laws"]["silence"]["diagnosis"]["comparison"]
    assert report["state"] == "preview" and comparison["generalize_limit"] == 21
    assert "21 additional" in render_challenge(report) and "generalization" not in comparison


def test_unique_visits_include_startup_and_keep_histories_at_the_same_clock(timer):
    law, comparison, steps = _seed(timer)
    data = gen.plan(law, comparison, steps, 128, {})
    assert len(data["rules"]) == 4 and len(data["probes"]) == 104
    assert _rule(data)["delays_us"] == [0, 96, 97, 98, 99, 100, 101, 102]
    assert _rule(data, scope="same_delay")["total"] == 13
    probes = data["probes"]
    assert len({(gen._word(p["history"]), p["after_us"]) for p in probes}) == 104
    assert sum(p["history"] == [] for p in probes) == 8
    assert sum(p["us"] == 103 and p["after_us"] == 97 for p in probes) == 2
    assert all(len(p["history"]) < law["model"]["depth"] for p in probes)
    law["cases"].reverse()
    law["model"]["transitions"].reverse()
    assert data == gen.plan(law, comparison, steps, 128, {})


def test_questions_share_grid_and_budget_is_fair_across_events(timer):
    law, comparison, steps = _seed(timer)
    seed = comparison["probes"][0]
    comparison["probes"].extend([dict(seed, number=2, after_us=98, us=102),
                                 dict(seed, number=3, event="pulse", after_us=1, us=5)])
    comparison["questions"].extend([dict(probe=2), dict(probe=3)])
    data = gen.plan(law, comparison, steps, 2, {})
    assert len(data["probes"]) == 2 and {p["event"] for p in data["probes"]} == {"sample", "pulse"}
    broad, = [r for r in data["rules"] if r["event"] == "sample" and r["scope"] == "state" and r["expect"] == 0]
    assert broad["questions"] == [1, 2]
    assert len(data["rules"]) == 10


def test_truncated_or_uncertain_observations_cannot_support_a_hypothesis(timer):
    law, comparison, steps = _seed(timer)
    data = gen.plan(law, comparison, steps, 2, {})
    probes = data["probes"]
    for i, p in enumerate(probes, 1):
        p.update(number=i, responses=[dict(rank=1, actual=1), dict(rank=2, actual=0)])
    # The second run of the seed was inconsistent for rank 1.
    probes[0]["responses"][0]["actual"] = 0
    # Startup was covered without an oracle, so its repeated answers still count.
    startup = (("sample", 97),)
    gen._check_repeats(probes, comparison, steps, {startup: set()})
    assert "actual" not in probes[0]["responses"][0]
    assert [r["actual"] for r in probes[1]["responses"]] == [1, 0]
    r = _rule(data)
    gen._evaluate(r, probes, [1, 2], comparison, steps)
    first, second = r["evaluations"]
    assert first["state"] == "refuted" and first["witness"] == 2
    assert second["matched"] == 2 and second["unknown"] == 102 and second["state"] == "inconclusive"
    assert r["verdict"] == "inconclusive" and "common_witness" not in r
    gen._check_repeats(probes, comparison, steps, {startup: {0}})
    assert "actual" not in probes[1]["responses"][0] and probes[1]["responses"][1]["actual"] == 0


def test_refutations_need_not_be_at_the_same_time(timer):
    law, comparison, steps = _seed(timer)
    data = gen.plan(law, comparison, steps, 2, {})
    for i, p in enumerate(data["probes"], 1):
        p.update(number=i, responses=[dict(rank=1, actual=2-i), dict(rank=2, actual=i-1)])
    rule = _rule(data)
    gen._evaluate(rule, data["probes"], [1, 2], comparison, steps)
    assert rule["verdict"] == "none_fit" and "common_witness" not in rule
    assert [r["witness"] for r in rule["evaluations"]] == [1, 2]


def test_cross_law_conflict_is_found_even_outside_execution_budget(timer, tmp_path):
    law, comparison, steps = _seed(timer)
    other = dict(law, cases=[dict(steps=[dict(event="sample", us=102, expect=1)])])
    known = _covered([law, other], law["function"])
    data = comparison["generalization"] = gen.plan(law, comparison, steps, 1, known)
    data["probes"][0].update(number=1, responses=comparison["probes"][0]["responses"])
    data["runs"] = [dict(rank=1), dict(rank=2)]
    suite = _Suite(tmp_path, 1, "lock", [], {law["test"]: dict(law, definition=law["model"])}, b"")
    gen.assess(suite, CargoProject(timer), law, comparison, steps, known, tmp_path)
    rule = _rule(data)
    assert data["state"] == "incomplete" and rule["verdict"] == "conflict" and rule["conflicts"] == [102]
    assert "law" not in rule and not rule["evaluations"]
    assert "law" in _rule(data, scope="same_delay")


def test_declared_transitions_are_preserved_and_clock_cannot_wrap(timer):
    law, comparison, steps = _seed(timer)
    model = deepcopy(law["model"])
    model["terminal"].append("observed_0")
    declared = {"from": "off", "to": "observed_0", "event": "sample", "after_us": 100, "expect": 0}
    model["transitions"].append(declared)
    rule = _rule(gen.plan(law, comparison, steps, 1, {}))
    expanded = gen._extend(model, rule)
    assert expanded["transitions"].count(declared) == 1
    assert expanded["terminal"][-1] == "observed_1" and model["terminal"] == ["done", "observed_0"]
    with pytest.raises(ValueError, match="conflicts"):
        gen._extend(model, dict(rule, expect=1))
    top = 2**64 - 1
    delays = gen._delays(model, "sample", {top, 0})
    assert min(delays) == 0 and max(delays) == top
    only, = gen._inputs("off", "sample", [[dict(us=top)]], delays)
    assert only["us"] == top and only["after_us"] == 0


def _evidence(folder, trial, diag):
    assert sha256((folder / trial["source"]).read_bytes()).hexdigest() == trial["source_sha256"]
    for run in trial["runs"]:
        path = folder / run["report"]
        assert sha256(path.read_bytes()).hexdigest() == run["sha256"]
        result = json.loads(path.read_bytes())
        assert result["inputs"]["src/lib.rs"] == diag["candidates"][run["rank"] - 1]["source_sha256"]
        for probe in trial["probes"]:
            pair = result["original"][probe["test"]]
            response = probe["responses"][run["rank"] - 1]
            assert len(response["logs"]) == len(pair["trials"]) == 2
            for log, entry in zip(response["logs"], pair["trials"]):
                assert folder / log == path.parent / entry["log"]
                raw = (folder / log).read_bytes()
                assert sha256(raw).hexdigest() == entry["sha256"]
                assert _observation(raw, probe) == response["actual"]


@cargo
def test_cli_generalizes_a_replay_then_control_passes_the_expanded_model(timer, tmp_path):
    project = CargoProject(timer)
    links, _ = load_links(project, timer / "links.json")
    original = (timer / "rules.json").read_bytes()
    replay = [dict(event=e, after_us=t) for e, t in [
        ("arm", 1), ("pulse", 1), ("disarm", 2), ("arm", 1), ("sample", 99)]]
    rule = dict(_timer(), replay=replay)
    rule["observations"]["0"] = "<quiet>"
    rules = _rules(tmp_path, rule)
    out = tmp_path / "found"
    report = _cli(timer, out, "--generalize", "--diagnosis-limit", "2", "--probe-limit", "1", rules=rules, code=1)
    assert report["state"] == "counterexample" and CargoProject(timer).revision == project.revision
    assert (timer / "rules.json").read_bytes() == original
    law = report["laws"]["silence"]
    diag = law["diagnosis"]
    assert len(law["cases"]) == 1 and diag["verified"] == 2 and diag["cases"] == 81
    comparison = diag["comparison"]
    trial = comparison["generalization"]
    assert trial["state"] == "complete" and len(trial["probes"]) == 104 and trial["inconclusive"] == 0
    evidence = out / "evidence"
    _evidence(evidence, trial, diag)
    fixed = _rule(trial, scope="same_delay")
    assert fixed["verdict"] == "supported" and fixed["cases"] == 94
    assert [r["matched"] for r in fixed["evaluations"]] == [6, 13]
    broad = _rule(trial)
    assert broad["verdict"] == "none_fit" and broad["cases"] == 185
    assert [r["mismatched"] for r in broad["evaluations"]] == [74, 63]
    witness = trial["probes"][broad["common_witness"] - 1]
    assert [s["us"] for s in witness["history"]] == [1, 2, 4]
    assert witness["us"] == 102 and [r["actual"] for r in witness["responses"]] == [1, 1]
    graph = pygrap.IndexedKnowledgeGraph(str(evidence / "graph"))
    question, = comparison["questions"]
    paths = graph.trace_paths(question["node"], [step("generalizes", "CandidateRule"),
                                                 step("assesses", "ResetCandidate")])["paths"]
    assert len(paths) == 8
    assert {p[-1]["to"] for p in paths if p[0]["to"] == broad["node"]} == {p["node"] for p in diag["candidates"]}
    paths = graph.trace_paths(broad["node"], [step("refuted_by", "ProbeObservation"),
                                              step("observed_on", "ResetCandidate")])["paths"]
    shared = [p for p in paths if p[0]["properties"]["shared"]]
    assert {p[-1]["properties"]["rank"] for p in shared} == {1, 2}
    for path in shared:
        props = path[-1]["properties"]
        assert props["actual"] == 1 and (evidence / props["log"]).exists() and (evidence / props["repeat"]).exists()
    for item in trial["rules"]:
        path = evidence / item["law"]
        assert sha256(path.read_bytes()).hexdigest() == item["sha256"]
        laws, _, _ = compile_laws(project, links, path)
        assert len(laws["silence"]["cases"]) == item["cases"]
        assert "replay" not in laws["silence"]["model"]
    page = (out / "review.html").read_text(encoding="utf-8")
    assert page == render_challenge(report) and "&lt;quiet&gt;" in page and "<quiet>" not in page
    assert "sample@102" in page and "Compare histories by delay" in page
    expanded = evidence / broad["law"]
    (timer / "src/lib.rs").write_bytes((EXAMPLE / "alternatives/quiet.rs").read_bytes())
    positive = _cli(timer, tmp_path / "positive", "--mutate", METHOD, rules=expanded)
    assert positive["state"] == "passed" and len(positive["laws"]["silence"]["cases"]) == 185
    assert len(positive["measurements"]) == 6 and all(m["state"] == "first" for m in positive["measurements"])
