"""Rule induction must survive loops, clock limits and concrete counterexamples."""

from itertools import product
import json
import re
import subprocess

import pygrap
import pytest

from grap_mcp.evidence import induction, induction_probes, induction_search as search
from grap_mcp.evidence.cargo_project import CargoProject, digest
from grap_mcp.evidence.induction_review import render_induction
from grap_mcp.evidence.interview import open_session
from grap_mcp.evidence.state_certificate import check_file
from grap_mcp.evidence.state_inference import _INITIAL, _advance, _read
from grap_mcp.evidence.state_product import MAX_US, explore
from grap_mcp.evidence.verification import step
from .test_adequacy import _plan, _threshold
from .test_cargo_impact import cargo
from .test_interview import _cli
from .test_state_machine import EXAMPLE, timer  # noqa: F401


def _edge(start, event, delay, dest, value=0):
    return {"from": start, "event": event, "after_us": delay, "to": dest, "expect": value}


def _model(*edges):
    return dict(initial="off", terminal=["done"], transitions=list(edges))


def _prove(model, plan):
    result = explore(model, plan, 1024)
    assert result["state"] == "closed"
    return dict(plan, regions=result["invariant"])


def test_wrong_intervals_match_concrete_replay_at_both_ends_of_the_clock():
    plans = [
        _plan(1, "stateless", dict(tick="keep"), _threshold(3)),
        _plan(2, "bool", dict(tick="toggle"), dict(kind="flag", low=1, high=0)),
        _plan(3, "u64", dict(tick="clear"), _threshold(MAX_US)),
        _plan(4, "Option<u64>", dict(tick="refresh"), _threshold(3, absent=-1)),
        _plan(5, "Option<u64>", dict(tick="stamp"), dict(kind="present", low=-1, high=0)),
    ]
    for plan, now, value in product(plans, (1, 4, MAX_US - 3, MAX_US), (-1, 0, 1)):
        initial = _INITIAL[plan["family"]]
        for prior in (initial, _advance(initial, initial, plan["actions"]["tick"], now)):
            for lead in ([], [("tick", 1, 0)], [("tick", 1, 1)]):
                end, bad = search._bad_range(plan, prior, now, lead, "read", value)
                assert end == MAX_US - now - len(lead)
                for delay in {0, 1, 2, 3, 4, end - 1, end}:
                    if 0 <= delay <= end:
                        when = now + len(lead)
                        stored = _advance(initial, prior, plan["actions"]["tick"], when) if lead else prior
                        wrong = bool(lead and lead[0][2]) or _read(plan, stored, "read", when + delay) != value
                        assert wrong == (bad is not None and bad[0] <= delay <= bad[1])


def test_saturation_and_entry_guards_cover_prefixes_beyond_any_training_case():
    model = _model(_edge("off", "wait", 1, "off"))
    plan = _prove(model, _plan(1, "stateless", dict(wait="keep"), _threshold(100)))
    assert len(plan["regions"]) == 101
    answer = _edge("off", "read", 0, "done")
    result = search.induce(model, [plan], [(1, [answer])], [])
    # Even read at zero delay can warn after enough trips around the loop.
    assert result["claims"][1]["intervals"] == []
    rule, = result["rules"]
    assert rule["scope"] == dict(kind="entry", state="off", entry=None)
    assert (rule["lo"], rule["hi"]) == (0, 99)
    long = search._witness(plan, model, 100, None, [], "read", 0, 0)
    assert len(long["history"]) == 100 and long["actual"] == 1
    assert induction_probes._known([("off", search._table(model))], long["history"])


def test_merged_destination_does_not_hide_entry_by_a_different_event():
    arm = _edge("off", "arm", 1, "on")
    reset = _edge("on", "reset", 2, "off")
    stay = _edge("on", "stay", 2, "off")
    model = _model(arm, reset, stay)
    plan = _prove(model, _plan(1, "bool", dict(arm="set", reset="clear", stay="keep"),
                               dict(kind="flag", low=0, high=1)))
    result = search.induce(model, [plan], [(2, [arm, reset, _edge("off", "read", 4, "done")])], [])
    rule, = result["rules"]
    assert rule["scope"] == dict(kind="entry", state="off", entry=("on", "reset", 2))
    assert rule["hi"] == MAX_US - 3
    assert [r["event"] for r in result["claims"][1]["witness"]["history"]] == ["arm", "stay"]


def test_earliest_cutoff_respects_every_law_and_ignores_absent_timestamps():
    arm = _edge("off", "arm", 3, "on")
    low = _model(arm, _edge("on", "read", 10, "done"), _edge("off", "read", MAX_US, "done"))
    high = _model(arm, _edge("on", "read", 100, "done", 1))
    extra = _model(arm, _edge("on", "read", 98, "done"))
    plan = _plan(1, "Option<u64>", dict(arm="stamp"), _threshold(100, absent=0))
    models = dict(low=low, high=high)
    for expected in (11, 99):
        regions = {k: _prove(model, plan)["regions"] for k, model in models.items()}
        assert search.earliest_cutoffs(plan, models, regions) == {"read": expected}
        for model in models.values():
            _prove(model, dict(plan, outputs=dict(plan["outputs"], read=_threshold(expected, absent=0))))
        models["extra"] = extra


def test_exclusions_cover_whole_suffix_and_no_successor_is_invented():
    known = _edge("off", "tick", 0, "done")
    model = _model(known)
    plan = _prove(model, _plan(1, "stateless", dict(tick="keep"), dict(kind="constant", value=0)))
    answer = [_edge("off", "tick", 1, "new"), _edge("new", "read", 2, "done")]
    examples = [(1, answer), (2, [known]), (3, [known, *answer])]
    r = search.induce(model, [plan], examples, [dict(events=["tick"], delays=[3])])
    rule, = r["rules"]
    assert rule["lead"] == (("tick", 1, 0),) and rule["rounds"] == [1]
    assert [s["round"] for s in r["skipped"]] == [2, 3]
    for cut in (dict(events=["tick"], delays=[1]), dict(events=["tick", "read"], delays=[1, None])):
        r = search.induce(model, [plan], examples, [cut])
        assert not r["rules"] and all(c["state"] == "excluded" for c in r["claims"])
    with pytest.raises(ValueError, match="contradicts"):
        search.seeds(model, [(1, [dict(known, expect=1)])])


def test_a_mismatch_before_the_final_event_stops_the_counterexample():
    plan = _plan(1, "stateless", dict(tick="keep"), _threshold(3))
    model = _model(_edge("off", "tick", 1, "off"))
    p = _prove(model, plan)
    claim = search._check(model, [p], dict(kind="any"), [("tick", 1, 1)], "read", 0, [])
    assert not claim["intervals"]
    w = claim["witness"]
    assert w["history"] == [] and w["event"] == "tick" and w["actual"] == 0


def test_an_unstable_probe_or_wrong_design_cannot_confirm_a_rule():
    for response in (dict(rank=2), dict(rank=2, actual=1), dict(rank=3, actual=0)):
        with pytest.raises(ValueError, match="probe 1 twice"):
            induction_probes._require(dict(number=1, responses=[response]), 2, 0)


def test_boundary_probe_cannot_cross_an_excluded_delay_for_the_same_history():
    probe = dict(history=[{"event": "arm", "after_us": 1}], event="read", after_us=11, interval_us=[11, 99])
    cut = dict(events=["arm", "read"], delays=[1, 50])
    assert induction_probes._last_delay(probe, [cut]) == 49
    assert induction_probes._last_delay(probe, [dict(cut, delays=[2, 50])]) == 99
    assert induction_probes._last_delay(probe, [dict(cut, delays=[1, 10])]) == 99
    with pytest.raises(ValueError, match="exclusion"):
        induction_probes._last_delay(probe, [dict(cut, delays=[1, None])])


def test_induction_requires_answers_and_cannot_create_a_round(timer, tmp_path):
    root, out = tmp_path / "session", tmp_path / "analysis"
    assert "needs --induce" in _cli(timer, root, "--round", "1", error=True)
    assert "existing interview round" in _cli(timer, root, "--induce", out, "--run", error=True)
    assert not root.exists() and not out.exists()


def test_generated_rust_cannot_enter_the_next_project_snapshot(timer):
    p = CargoProject(timer)
    p.check_evidence_dir(timer / "target" / "results")
    for area in ("src", "examples", "tests", "benches"):
        with pytest.raises(ValueError, match="outside Cargo source"):
            p.check_evidence_dir(timer / area / "results")
    root = timer / "tests" / "session"
    assert "outside Cargo source" in _cli(timer, root, "--run", error=True)
    assert not root.exists()


@cargo
def test_induce_from_a_sealed_round_recheck_proofs_and_measure_the_alternatives(timer, tmp_path, monkeypatch):
    root, out = tmp_path / "decisions", tmp_path / "measured"
    rules, profile = timer / "rules.json", timer / "links.json"
    rules.write_bytes((EXAMPLE / "sparse.json").read_bytes())
    original = CargoProject(timer)
    first = _cli(timer, root, "--run")
    second = _cli(timer, root, "--run", "--answer", first["key"] + "=0")
    assert "numeric answer" in _cli(timer, root, "--induce", out, "--round", "1", error=True)
    assert "outside the interview" in _cli(timer, root, "--induce", root / "new", error=True)
    assert "outside Cargo source" in _cli(timer, root, "--induce", timer / "src/review", error=True)
    session = open_session(original, profile, rules, root)
    with monkeypatch.context() as m:
        m.setattr(subprocess, "run", lambda *a, **k: pytest.fail("unexpected process"))
        preview = induction.induce(session, tmp_path / "preview")
    assert preview["state"] == "modeled" and preview["rules"][0]["state"] == "modeled"
    assert all("responses" not in p and "question" not in p for p in preview["probes"])
    assert "examples" not in preview["rules"][0]

    result = _cli(timer, root, "--induce", out, "--round", "2", "--run")
    assert result == json.loads((out / "induction.json").read_bytes())
    assert result["state"] == "measured" and result["seal"] == second["seal"]
    assert len(result["designs"]) == 2 * len(second["designs"])
    for plan in result["designs"]:
        cert = out / "evidence" / plan["certificate"]
        assert digest(cert.read_bytes()) == plan["proof_sha256"]
        assert len(check_file(original, profile, out / "laws.json", cert)) == 2
        expected = 11 if "variant_of" in plan else 100
        assert plan["outputs"]["sample"]["cutoff"] == expected
    rule, = result["rules"]
    assert rule["scope"] == dict(kind="entry", state="off", entry=None)
    assert rule["state"] == "review" and rule["original_disagrees"]
    assert rule["cases"] == 86 and len(rule["probes"]) == 4
    assert {c["probe"] for c in result["comparisons"]} == {7}
    assert {c["last_probe"] for c in result["comparisons"]} == {8}
    assert all(c["interval_us"] == [11, 99] for c in result["comparisons"])
    probe = result["probes"][6]
    assert probe["after_us"] == 11 and probe["us"] == 12
    assert [a["value"] for a in probe["question"]["alternatives"]] == [0, 1]
    last = result["probes"][7]
    assert last["after_us"] == 99 and last["us"] == 100
    assert [a["value"] for a in last["question"]["alternatives"]] == [0, 1]
    assert all(len(r["logs"]) == 2 for p in result["probes"] for r in p["responses"])
    graph = pygrap.IndexedKnowledgeGraph(str(out / "evidence/graph"))
    for path in ([step("derived_from", "ResponseHypothesis"), step("based_on", "RequirementDecision")],
                 [step("challenged_by", "RequirementProbe"), step("observed_on", "VerificationCertificate")]):
        assert graph.trace_paths(rule["node"], path)["paths"]
    page = (out / "index.html").read_text(encoding="utf-8")
    assert page == render_induction(result)
    for href in re.findall(r'href="([^"]+)"', page):
        assert (f'id="{href[1:]}"' in page if href.startswith("#") else (out / href).is_file())
    assert _cli(timer, root) == second and not (root / "round-003").exists()
    assert CargoProject(timer).revision == original.revision
    assert rules.read_bytes() == (EXAMPLE / "sparse.json").read_bytes()
    with pytest.raises(ValueError, match="new output"):
        induction.induce(session, out)
    # A changed certificate must still be detected after opening the transcript.
    doc = next((root / second["folder"] / "check/evidence").rglob("certificate.json"))
    doc.write_bytes(doc.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="changed"):
        induction.induce(session, tmp_path / "tampered")
    assert not (tmp_path / "tampered").exists()
