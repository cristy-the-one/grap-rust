"""An engineer's answer changes the next experiment, never the source requirements."""

from itertools import combinations_with_replacement
import json
import shutil
import subprocess
import sys

import pygrap
import pytest

from grap_mcp.evidence import adequacy_search as search, interview_audit
from grap_mcp.evidence.cargo_project import CargoProject
from grap_mcp.evidence.interview import _changes, _cut, _summary, decision_for, open_session
from grap_mcp.evidence.interview_review import render_interview, word
from grap_mcp.evidence.verification import step
from .test_adequacy import _law, _plan, _threshold
from .test_cargo_impact import ROOT, cargo
from .test_state_machine import EXAMPLE, timer  # noqa: F401


def test_adaptive_objective_minimizes_worst_case_then_unresolved_pairs():
    choices = [[[1, 2, 3, 4], [5], [6]], [[1, 2, 3], [4, 5, 6]], [[1, 3, 5], [2, 4], [6]]]
    assert search._next(choices[:2]) == 1
    assert search._next(choices) == 2
    assert search._next([choices[1], choices[1]]) == 0


def test_subtract_timed_prefixes_without_losing_other_clock_assignments():
    zone = tuple(tuple(0 if i <= j else 5 for j in range(4)) for i in range(4))
    cuts = [(0, 1, None), (1, 2, 1), (1, 2, 0), (3, 4, None), (4, 0, None)]
    regions = search._permitted(zone, cuts)
    for times in combinations_with_replacement(range(6), 3):
        delays = [t - prior for t, prior in zip(times, (0, *times))]
        forbidden = any(all(d is None or x == d for d, x in zip(pattern, delays)) for pattern in cuts)
        clocks = [0, *times]
        count = sum(all(a - b <= region[i][j] for i, a in enumerate(clocks) for j, b in enumerate(clocks))
                    for region in regions)
        assert count == int(not forbidden)


def test_exclude_the_first_gap_and_all_suffixes_even_when_other_delays_exist():
    a = _plan(1, "stateless", dict(tick="keep"), _threshold(1))
    b = _plan(2, "stateless", dict(tick="keep"), _threshold(2))
    options = dict(excluded=[])
    trial = search.search([_law("tick", "read")], [a, b], 2, interview=options)
    q, = trial["probes"]
    assert trial["selection"] == "adaptive" and q["after_us"] == 1
    assert _cut(q) == dict(events=["read"], delays=[1])
    options["excluded"].append(_cut(q))
    q, = search.search([_law("tick", "read")], [a, b], 2, interview=options)["probes"]
    assert q["prefix"] == 1
    assert _cut(q)["delays"] == [0, None]
    # Excluding every possible first event removes its extensions too.
    options["excluded"] = [dict(events=[e], delays=[None]) for e in ["read", "tick"]]
    result = search.search([_law("tick", "read")], [a, b], 2, interview=options)
    assert result["state"] == "no_difference" and result["cells"] == 0


def test_answers_are_explicit_and_bound_to_the_current_question():
    row = dict(state="asking", key="abc")
    for value in ("0", "1", "-2147483648", "2147483647", "exclude"):
        answer = decision_for(row, "abc=" + value, "  rationale  ")
        assert str(answer["value"]) == value and answer["why"] == "rationale"
    for value in ("", "None", "-0", "true", "1.5", "00", "2147483648", "-2147483649"):
        with pytest.raises(ValueError, match="32-bit"):
            decision_for(row, "abc=" + value, "")
    with pytest.raises(ValueError, match="stale"):
        decision_for(row, "def=1", "")
    with pytest.raises(ValueError, match="no open"):
        decision_for(dict(state="single"), "abc=1", "")


def test_compatible_omissions_are_separate_from_refutations():
    previous = dict(designs=[dict(rank=i, sha256=v) for i, v in enumerate("abc", 1)],
                    question=dict(choices=[dict(value=0, ranks=[1, 3]), dict(value=1, ranks=[2])]))
    now = [dict(rank=2, sha256="d"), dict(rank=5, sha256="a")]
    delta = _changes(previous, dict(value=0), now)
    assert delta == dict(eliminated=[2], retained=[dict(before=1, after=5)], unconfirmed=[3], new=[2])
    assert _changes(previous, dict(value="exclude"), now)["eliminated"] == []
    with pytest.raises(ValueError, match="rejected"):
        _changes(previous, dict(value=1), now)


def test_removing_one_answer_requires_a_design_that_meets_every_other_answer():
    def observation(delay):
        return dict(model=dict(initial="start", terminal=["done"], transitions=[
            {"from": "start", "to": "done", "event": "read", "after_us": delay, "expect": 0}]))

    laws = dict(early=observation(1), late=observation(4))
    decisions = [dict(law="early"), dict(value="exclude"), dict(law="late")]
    catalog = {str(n): (1, n, _plan(n, "stateless", {}, _threshold(n))) for n in (1, 3, 5)}
    audit = interview_audit.audit(catalog, decisions, laws)
    assert audit["total"] == 3 and audit["compatible"] == ["5"]
    assert audit["necessary"] == [3] and audit["sufficient"]
    early, late = audit["effects"]
    assert early["rejected"] == 1 and not early["unique"]
    witness, = late["unique"]
    assert witness["rank"] == 3 and witness["us"] == 4 and witness["actual"] == 1
    # With one design violating both, neither decision alone is indispensable.
    # Removing both at once would still lose the distinction.
    del catalog["3"]
    audit = interview_audit.audit(catalog, decisions, laws)
    assert audit["necessary"] == [] and not audit["sufficient"]


def test_capacity_or_missing_evidence_cannot_be_reported_as_resolution():
    data = dict(state="verified", function="f", candidates=[dict(state="verified", rank=1, family="bool",
                source_sha256="hash", proof=dict(state="proved", certificate="c"), patch="p")])
    report = dict(synthesis=[data], state="passed", laws={})
    assert _summary(report, None, None)["state"] == "single"
    data["candidates"].append(dict(state="incomplete"))
    assert _summary(report, None, None)["state"] == "incomplete"
    data["adequacy"] = dict(state="confirmed", questions=[dict(includes_suite=False)])
    assert _summary(report, None, None)["state"] == "capacity"
    data.update(candidates=[], state="no_fit", adequacy={})
    assert _summary(report, None, None)["state"] == "no_design"


def _cli(timer, folder, *args, error=False):
    run = subprocess.run([sys.executable, ROOT / "scripts/interview.py", timer, "--profile", timer / "links.json",
                          "--laws", timer / "rules.json", "--session", folder, "--json", *args],
                         capture_output=True)
    if error:
        assert run.returncode == 2, run.stdout
        return run.stderr.decode()
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


def test_preview_never_executes_or_creates_a_round(timer, tmp_path):
    folder = tmp_path / "session"
    assert _cli(timer, folder)["state"] == "preview"
    assert "requires --run" in _cli(timer, folder, "--answer", "abc=0", error=True)
    assert "select a library" in _cli(timer, folder, "--law", "missing", error=True)
    assert "limits" in _cli(timer, folder, "--depth", "6", error=True)
    assert not folder.exists()


def test_changed_inputs_while_paused_abort_before_publishing(timer, tmp_path, monkeypatch):
    session = open_session(CargoProject(timer), timer / "links.json", timer / "rules.json", tmp_path / "session")
    (timer / "rules.json").write_bytes((timer / "rules.json").read_bytes() + b"\n")
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("unexpected process"))
    with pytest.raises(ValueError, match="inputs changed"):
        session.advance()
    assert not session.root.exists()


@cargo
def test_the_engineers_answer_changes_the_next_question_and_preserves_history(timer, tmp_path):
    rules = timer / "rules.json"
    rules.write_bytes((EXAMPLE / "sparse.json").read_bytes())
    original = CargoProject(timer)
    args = (original, timer / "links.json", rules)
    root = tmp_path / "quiet"
    first = _cli(timer, root, "--run")
    assert _cli(timer, root) == first
    assert first["state"] == "asking" and first["original"] == "passed"
    assert word(first["question"]) == "sample@100" and first["question"]["worst_case"] == 3
    assert len(first["designs"]) == 6 and first["question"]["partitions"] == 7
    key = first["key"]
    loud = tmp_path / "warning"
    shutil.copytree(root, loud)
    second = _cli(timer, root, "--run", "--answer", key + "=0", "--why", "<quiet> & safe")
    assert second["original"] == "counterexample" and second["failures"] == ["question_1"]
    assert word(second["question"]) == "pulse@1 -> sample@101"
    assert second["changes"]["eliminated"] == [3, 5, 7]
    assert len(second["changes"]["retained"]) == len(second["changes"]["new"]) == 3
    assert second["audit"]["total"] == 9 and second["audit"]["necessary"] == [1]
    assert second["previous"] == first["seal"]
    folder = root / second["folder"]
    model = json.loads((folder / "laws.json").read_bytes())["laws"]
    assert model[:-1] == json.loads(rules.read_bytes())["laws"]
    assert model[-1]["transitions"][0]["expect"] == 0
    page = (folder / "index.html").read_text(encoding="utf-8")
    assert page == render_interview([first], second)
    assert "&lt;quiet&gt; &amp; safe" in page and "<quiet>" not in page
    assert "next_question" not in page and "../round-001/index.html" in page
    graph = pygrap.IndexedKnowledgeGraph(str(folder / "check/evidence/graph"))
    decision = second["decisions"][0]["node"]
    paths = graph.trace_paths(decision, [step("next_question", "RequirementQuestion")])["paths"]
    assert paths[0][-1]["to"] == second["question"]["node"]
    assert graph.trace_paths(decision, [step("specified_by", "VerificationLaw")])["paths"]
    assert _cli(timer, root) == second
    assert "stale" in _cli(timer, root, "--run", "--answer", key + "=1", error=True)
    assert "settings changed" in _cli(timer, root, "--limit", "3", error=True)
    assert not (root / "round-003").exists()
    alternate = _cli(timer, loud, "--run", "--answer", key + "=1")
    assert word(alternate["question"]) == "sample@0"
    assert alternate["changes"]["eliminated"] == [4, 6, 8]
    assert alternate["original"] == "passed"
    assert rules.read_bytes() == (EXAMPLE / "sparse.json").read_bytes()
    assert CargoProject(timer).revision == original.revision
    # Mutations in earlier evidence must block even a correctly keyed answer.
    log = next((root / "round-001/check/evidence").rglob("report.json"))
    log.write_bytes(log.read_bytes() + b" ")
    with pytest.raises(ValueError, match="changed evidence"):
        open_session(*args, root)
    assert not (root / "round-003").exists()
