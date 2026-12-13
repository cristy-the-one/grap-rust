"""Deadline interviews partition integer clock ages and preserve the source round."""

from collections import Counter
import json
from itertools import product
import re
import shutil
import subprocess

import pygrap
import pytest

from grap_mcp.evidence import deadline_search as search
from grap_mcp.evidence.cargo_project import CargoProject
from grap_mcp.evidence.deadline_review import render_deadlines
from grap_mcp.evidence.deadlines import open_deadlines
from grap_mcp.evidence.induction_models import with_cutoffs
from grap_mcp.evidence.interview import _cut, open_session
from grap_mcp.evidence.state_certificate import check_file, check_invariant
from grap_mcp.evidence.state_product import MAX_US, explore
from grap_mcp.evidence.verification import step
from .test_adequacy import _plan, _threshold
from .test_cargo_impact import cargo
from .test_interview import _cli
from .test_state_machine import EXAMPLE, timer  # noqa: F401


def _sparse():
    return {"silence": json.loads((EXAMPLE / "sparse.json").read_bytes())["laws"][0]}


def _timer_plan():
    p = _plan(1, "Option<u64>", dict(arm="stamp", pulse="refresh", disarm="clear"), _threshold(100, absent=0))
    p["outputs"]["sample"] = p["outputs"].pop("read")
    p["actions"]["sample"] = p["actions"].pop("read")
    return p


def _pick(plan, bounds, *, depth=4, cuts=(), **opts):
    return search.search(_sparse(), plan, bounds, cuts, depth, {"0": "quiet", "1": "warning"}, **opts)


def test_all_ninety_deadlines_are_found_in_at_most_seven_answers():
    model = _sparse()["silence"]
    plan = _timer_plan()
    invariant = explore(model, plan, 100)["invariant"]
    bounds = search.ranges(dict(controller=plan, invariants=dict(silence=invariant)), _sparse())
    assert bounds == {"sample": [11, 100]}
    first = _pick(plan, bounds)
    q = first["question"]
    assert q["age_us"] == q["after_us"] == 55 and q["us"] == 56
    assert q["history"] == [dict(event="arm", us=1, after_us=1, expect=0)]
    assert q["choices"] == [dict(value=0, label="quiet", range_us=[56, 100], remaining=45),
                            dict(value=1, label="warning", range_us=[11, 55], remaining=45)]
    assert first["minimum_questions"] == 7
    lengths = Counter()
    for cutoff in range(11, 101):
        code = with_cutoffs(plan, {"sample": cutoff})
        check_invariant(model, code, explore(model, code, 100)["invariant"])
        r, asked = first, set()
        while r["state"] == "asking":
            q = r["question"]
            assert q["age_us"] not in asked
            asked.add(q["age_us"])
            response = int(q["age_us"] >= cutoff)
            narrowed = search.narrow(r["ranges"], q, response)
            assert search.size(narrowed) <= q["worst_case"] == (r["remaining"] + 1) // 2
            r = _pick(plan, narrowed)
        assert r["state"] == "resolved" and r["remaining"] == 1
        assert r["ranges"] == {"sample": [cutoff, cutoff]}
        lengths[len(asked)] += 1
    assert lengths == {6: 38, 7: 52}


def test_nearest_split_matches_exhaustive_search_under_exclusions_and_clock_limits():
    for width in range(2, 9):
        for blocked in product((False, True), repeat=width - 1):
            forbidden = {i + 1 for i, flag in enumerate(blocked) if flag}
            for first, last in product(range(1, width + 1), range(width)):
                allowed = set(range(first, last + 1)) - forbidden
                best = min(allowed, key=lambda a: (max(a, width - a), a), default=None)
                available = list(search._intervals(first, last, forbidden))
                assert search._pivot(1, width, available) == best
                info = search._coverage({"read": [1, width]}, {"read": available})
                assert info["response_classes"] == len(allowed) + 1
                if width > len(allowed) + 1:
                    gap = min(set(range(1, width)) - allowed)
                    assert info["indistinguishable"] == {"read": [gap, gap + 1]}


def test_exclusion_removes_only_the_timed_prefix_and_never_narrows_the_box():
    plan, box = _timer_plan(), {"sample": [11, 100]}
    q = _pick(plan, box)["question"]
    assert search.narrow(box, q, "exclude") == box
    assert search.narrow(box, q, -7) is None
    cuts = [_cut(q)]
    result = _pick(plan, box, cuts=cuts)
    assert result["response_classes"] == 90 and not result["indistinguishable"]
    alternative = result["question"]
    assert alternative["age_us"] == 55 and len(alternative["history"]) == 2
    result = _pick(plan, box, cuts=cuts, depth=2)
    assert result["response_classes"] == 89 and result["indistinguishable"] == {"sample": [55, 56]}
    fallback = result["question"]
    assert fallback["age_us"] == 54 and fallback["worst_case"] == 46
    assert _pick(plan, {"sample": [55, 56]}, cuts=cuts, depth=2)["state"] == "unresolved"
    assert _pick(plan, box, cuts=[dict(events=["arm"], delays=[None])])["state"] == "unresolved"
    assert _pick(plan, box, cuts=[dict(events=["arm", "sample"], delays=[1, None])],
                 depth=2)["state"] == "unresolved"
    assert _pick(plan, box, depth=1)["state"] == "unresolved"
    partial = _pick(plan, box, budget=8)
    assert partial["state"] == "incomplete" and "question" not in partial


def _edge(start, event, delay, end, value=0):
    return {"from": start, "event": event, "after_us": delay, "to": end, "expect": value}


def _models(*edges):
    return {"table": dict(initial="start", terminal=["done"], transitions=list(edges))}


def test_absolute_time_and_stored_time_are_distinct_from_the_last_delay():
    laws = _models(_edge("start", "tick", 23, "ready"), _edge("ready", "read", 1, "done"))
    plan = _plan(1, "stateless", dict(tick="keep"), _threshold(100))
    q = search.search(laws, plan, {"read": [25, 100]}, [], 2, {})["question"]
    assert (q["us"], q["age_us"], q["after_us"]) == (62, 62, 39)
    plan = _plan(1, "u64", dict(tick="stamp"), _threshold(100))
    q = search.search(laws, plan, {"read": [25, 100]}, [], 2, {})["question"]
    assert (q["us"], q["age_us"], q["after_us"]) == (85, 62, 62)
    plan = _plan(1, "Option<u64>", dict(tick="refresh"), _threshold(100, absent=0))
    assert search.search(laws, plan, {"read": [25, 100]}, [], 2, {})["state"] == "unresolved"


def test_full_u64_domain_and_last_representable_timestamp():
    laws = _models(_edge("start", "read", 0, "done"), _edge("start", "read", MAX_US, "done", 1))
    plan = _plan(1, "stateless", {}, _threshold(MAX_US))
    result = search.search(laws, plan, {"read": [1, MAX_US]}, [], 1, {})
    assert result["remaining"] == MAX_US and result["minimum_questions"] == 64
    q = result["question"]
    assert q["age_us"] == 2**63 - 1 and q["worst_case"] == 2**63
    laws = _models(_edge("start", "arm", MAX_US - 1, "ready"), _edge("ready", "read", 0, "done"))
    plan = _plan(1, "u64", dict(arm="stamp"), _threshold(100))
    q = search.search(laws, plan, {"read": [1, 100]}, [], 2, {})["question"]
    assert q["us"] == MAX_US and q["age_us"] == 1 and q["worst_case"] == 99


def test_multiple_thresholds_minimize_the_worst_remaining_product():
    plan = _plan(1, "stateless", dict(other="keep"), _threshold(11))
    plan["outputs"]["other"] = dict(kind="threshold", cutoff=4, low=8, high=-6)
    laws = _models(_edge("start", "read", 0, "done"), _edge("start", "other", 0, "done", 8))
    bounds = {"read": [1, 11], "other": [1, 4]}
    result = search.search(laws, plan, bounds, [], 1, {})
    assert result["remaining"] == 44 and result["minimum_questions"] == 6
    q = result["question"]
    assert q["event"] == "other" and q["age_us"] == 2 and q["worst_case"] == 22
    assert search.narrow(bounds, q, -6) == {"read": [1, 11], "other": [1, 2]}
    assert search.narrow(bounds, q, 8) == {"read": [1, 11], "other": [3, 4]}


def test_invalid_cli_combinations_leave_the_filesystem_untouched(timer, tmp_path):
    base, branch = tmp_path / "source", tmp_path / "trial"
    assert "needs --deadlines" in _cli(timer, base, "--design", "1", error=True)
    assert "existing interview round" in _cli(timer, base, "--deadlines", branch, "--run", error=True)
    assert "either --induce" in _cli(timer, base, "--deadlines", branch, "--induce", branch, error=True)
    assert not base.exists() and not branch.exists()


@cargo
def test_deadline_interview_proves_compact_and_full_suites_and_preserves_the_original(timer, tmp_path, monkeypatch):
    base, branch = tmp_path / "source", tmp_path / "trial"
    rules, profile = timer / "rules.json", timer / "links.json"
    rules.write_bytes((EXAMPLE / "sparse.json").read_bytes())
    original = CargoProject(timer)
    args = ("--limit", "4", "--depth", "2")
    first = _cli(timer, base, *args, "--run")
    assert len(first["designs"]) > 1
    assert "choose a certified" in _cli(timer, base, *args, "--deadlines", branch, error=True)
    assert "separate directory" in _cli(timer, base, *args, "--deadlines", base / "out", error=True)
    opts = (*args, "--design", "4", "--deadlines")
    preview = _cli(timer, base, *opts, branch)
    assert preview["remaining"] == 90 and preview["preview"] and not branch.exists()
    assert preview["worst_case_questions"] == 7 and preview["response_classes"] == 90
    row = _cli(timer, base, *opts, branch, "--run")
    assert row["question"] == preview["question"] and row["state"] == "asking"
    assert [r["actual"] for r in row["experiment"]["probes"][0]["responses"]] == [0, 1]
    excluded, conflict = tmp_path / "excluded", tmp_path / "conflict"
    for other in (excluded, conflict):
        shutil.copytree(branch, other)
    alternate = _cli(timer, base, *opts, excluded, "--run", "--answer", row["key"] + "=exclude")
    assert alternate["remaining"] == 90 and alternate["question"]["age_us"] == 54
    assert alternate["response_classes"] == 89 and "worst_case_questions" not in alternate
    assert "stale" in _cli(timer, base, *opts, excluded, "--run", "--answer", row["key"] + "=1", error=True)
    rejected = _cli(timer, base, *opts, conflict, "--run", "--answer", row["key"] + "=-7")
    assert rejected["state"] == "conflict" and not rejected["designs"] and "question" not in rejected
    assert rejected["decision"]["value"] == -7 and rejected["remaining"] == 0
    assert _cli(timer, base, *opts, conflict) == rejected

    session = open_session(original, profile, rules, base, limit=4, depth=2)
    with monkeypatch.context() as m:
        m.setattr(subprocess, "run", lambda *a, **k: pytest.fail("unexpected process"))
        trial = open_deadlines(session, branch, rank=4)
        assert trial.current == row
    with pytest.raises(ValueError, match="settings changed"):
        open_deadlines(session, branch, rank=3)
    while row["state"] == "asking":
        q = row["question"]
        value = int(q["age_us"] >= 37)
        row = trial.advance(f'{row["key"]}={value}', "<trial> & evidence")
        assert row["number"] <= 8
    assert row["state"] == "resolved" and row["ranges"] == {"sample": [37, 37]}
    assert row["boundaries"]["answers"] == [4, 7] and row["laws"] == 8
    assert _cli(timer, base, *opts, branch) == row
    assert _cli(timer, base, *args) == first
    folder = branch / row["folder"]
    evidence = folder / "check/evidence"
    compact = folder / "check/boundaries"
    assert len(check_file(original, profile, folder / "laws.json", evidence / "design-1/certificate.json")) == 8
    boundary_proof = compact / "evidence/design-1/certificate.json"
    assert len(check_file(original, profile, compact / "laws.json", boundary_proof)) == 3
    assert (compact / "evidence/design-1/implementation.rs").read_bytes() == (
        evidence / "design-1/implementation.rs").read_bytes()
    graph = pygrap.IndexedKnowledgeGraph(str(evidence / "graph"))
    path = [step("next_question", "RequirementQuestion"), step("answered_by", "RequirementDecision")]
    assert graph.trace_paths(row["controller_node"], path)["paths"]
    for i, record in enumerate(trial.rounds):
        here = branch / record["folder"]
        page = (here / "index.html").read_text(encoding="utf-8")
        assert page == render_deadlines(trial.rounds[:i], record)
        for link in re.findall(r'href="([^"]+)"', page):
            assert (here / link).is_file()
    assert "&lt;trial&gt; &amp; evidence" in page and "<trial>" not in page
    assert CargoProject(timer).revision == original.revision
    assert rules.read_bytes() == (EXAMPLE / "sparse.json").read_bytes()
    changed = compact / "laws.json"
    changed.write_bytes(changed.read_bytes() + b" ")
    with pytest.raises(ValueError, match="changed evidence"):
        open_deadlines(session, branch, rank=4)
