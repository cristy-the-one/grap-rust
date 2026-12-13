"""Distinguish exhausted joint candidates, a grammar gap and conflicting timed tables."""

from itertools import product
import json
import random
import re
import shutil
import subprocess

import pygrap
import pytest

from grap_mcp.evidence import joint_recovery, model_gap, state_inference, table_agreement
from grap_mcp.evidence.cargo_project import CargoProject
from grap_mcp.evidence.interview import open_session
from grap_mcp.evidence.joint import open_joint
from grap_mcp.evidence.joint_review import render_joint
from grap_mcp.evidence.state_certificate import check_file
from grap_mcp.evidence.state_product import MAX_US
from grap_mcp.evidence.verification import step
from .test_cargo_impact import cargo
from .test_interview import _cli
from .test_state_machine import EXAMPLE, timer  # noqa: F401


def _edge(start, event, delay, stop, value=0):
    return {"from": start, "event": event, "after_us": delay, "to": stop, "expect": value}


def _cycles(timer):
    shutil.copyfile(EXAMPLE / "contradiction.json", timer / "rules.json")


def test_preview_finds_disagreement_beyond_both_training_depths(timer, tmp_path):
    _cycles(timer)
    root = tmp_path / "session"
    preview = _cli(timer, root, "--law", "every_two")
    check = preview["agreement"]
    assert check["state"] == "contradiction" and not root.exists()
    witness = check["witness"]
    assert [(s["event"], s["us"]) for s in witness["history"]] == [
        *[("arm", t) for t in range(1, 6)], ("sample", 6)]
    assert witness["claims"] == [dict(law="every_three", state="q2", expect=0),
                                  dict(law="every_two", state="q1", expect=1)]
    assert "--recover needs --joint" in _cli(timer, root, "--recover", "--run", error=True)
    assert "requires --run" in _cli(timer, root, "--recover", "--joint", tmp_path / "b", error=True)


@cargo
def test_conflicting_requirements_are_explained_in_the_sealed_review(timer, tmp_path):
    _cycles(timer)
    root = tmp_path / "session"
    row = _cli(timer, root, "--law", "every_two", "--limit", "3", "--run")
    assert row["state"] == "no_design" and row["cause"] == "contradiction"
    assert row["agreement"]["state"] == "contradiction" and "core" not in row
    page = (root / row["folder"] / "index.html").read_text(encoding="utf-8")
    assert "arm@5" in page and "sample@6" in page and "q2" in page


def test_agreement_handles_zero_time_cycles_overflow_and_the_earliest_visit():
    def table(output, delay):
        return dict(initial="s", transitions=[
            _edge("s", "loop", 0, "s"), _edge("s", "arm", MAX_US, "t"),
            _edge("s", "pulse", delay, "t"), _edge("t", "sample", 1, "u", output)])

    tables = {"a": table(0, MAX_US), "b": table(1, MAX_US)}
    check = table_agreement.check(tables)
    assert check["state"] == "consistent" and check["overflows"] == 1
    assert table_agreement.check(tables, budget=1)["state"] == "incomplete"
    tables["a"] = table(0, MAX_US - 1)
    assert table_agreement.check(tables)["state"] == "consistent"  # different input delays
    tables["b"] = table(1, MAX_US - 1)
    check = table_agreement.check(tables)
    assert check["state"] == "contradiction"
    assert check["witness"]["history"][-1]["us"] == MAX_US
    assert check["witness"]["history"][0]["event"] == "pulse"


def test_product_agrees_with_enumerating_small_deterministic_machines():
    rng = random.Random(217)
    symbols = [("a", 0), ("a", 1), ("b", 2)]
    for _ in range(80):
        machines = [{(q, e, d): (rng.randrange(2), rng.randrange(2))
                     for q in range(2) for e, d in symbols if rng.random() < 0.7} for _ in range(2)]
        models = {n: dict(initial=0, transitions=[_edge(q, e, d, t, v) for (q, e, d), (t, v) in m.items()])
                  for n, m in enumerate(machines)}
        # A shortest witness visits each of the four state pairs at most once.
        conflict = False
        for history in product(symbols, repeat=4):
            q = r = 0
            for event, delay in history:
                if (q, event, delay) not in machines[0] or (r, event, delay) not in machines[1]:
                    break
                q, x = machines[0][q, event, delay]
                r, y = machines[1][r, event, delay]
                if x != y:
                    conflict = True
                    break
        assert (table_agreement.check(models)["state"] == "contradiction") == conflict


def test_grammar_gap_reduction_proves_each_history_needed_and_honors_the_budget():
    cases = [dict(steps=[dict(event="sample", us=t, expect=v)]) for t, v in [(1, 0), (2, 7), (3, 1), (4, 1)]]
    tables = dict(sample=dict(cases=cases))
    core = model_gap.reduce_cases(tables)
    assert core["irreducible"] and len(core["histories"]) == 3
    assert not model_gap.reduce_cases(tables, budget=1)["irreducible"]
    histories = core["histories"]
    assert state_inference.infer([dict(cases=histories)], 1)["state"] == "no_fit"
    for i in range(len(histories)):
        assert state_inference.infer([dict(cases=histories[:i] + histories[i + 1:])], 1)["fits"] > 0
    with pytest.raises(ValueError, match="do not reproduce"):
        model_gap.reduce_cases(dict(a=dict(cases=cases[:2])))
    consistent = dict(state="consistent")
    assert table_agreement.explain_failure(consistent, dict(state="refuted"))[0] == "no_design"


@cargo
def test_recover_and_resume_with_prior_laws_and_new_controller_identities(timer, tmp_path, monkeypatch):
    base, branch = tmp_path / "base", tmp_path / "joint"
    profile, rules = timer / "links.json", timer / "rules.json"
    data = json.loads((EXAMPLE / "sparse.json").read_bytes())
    data["laws"][0]["transitions"][3]["after_us"] = 97
    rules.write_text(json.dumps(data))
    original = CargoProject(timer)
    session = open_session(original, profile, rules, base, limit=2, depth=2)
    source = session.advance()
    joint = open_joint(session, branch)
    first = joint.advance()
    with pytest.raises(ValueError, match="eliminated"):
        joint.recover()
    rejected = joint.advance(first["key"] + "=-7", "Trial <idle>")
    assert rejected["state"] == "conflict" and rejected["remaining"] == 0
    with monkeypatch.context() as m:
        def failed(*args, **kwargs):
            raise ValueError("incomplete verification")

        m.setattr(joint_recovery, "challenge", failed)
        with pytest.raises(ValueError, match="incomplete verification"):
            joint.recover()
    assert joint.current == rejected and not (branch / "round-003").exists()
    assert [r["number"] for r in joint.active] == [1, 2]

    args = ("--limit", "2", "--depth", "2", "--joint", branch)
    row = _cli(timer, base, *args, "--run", "--recover")
    assert row["decision"] is None and row["previous"] == rejected["seal"]
    assert row["recovery"]["state"] == "recovered" and row["recovery"]["rejected"] == 5
    assert row["recovery"]["agreement"]["state"] == "consistent"
    assert row["remaining"] == 6 and [s["rank"] for s in row["structures"]] == [3, 4]
    assert row["question"]["predicted"] == [-7, -7, 0, 0]
    assert row["answer_slots"] == 30
    here = branch / row["folder"]
    assert (here / "laws.json").read_bytes() == (branch / rejected["folder"] / "laws.json").read_bytes()
    search, = json.loads((here / "check/search/challenge.json").read_bytes())["synthesis"]
    assert "adequacy" not in search  # only the joint selector may pose the next question
    graph = pygrap.IndexedKnowledgeGraph(str(here / "check/evidence/graph"))
    paths = graph.trace_paths(row["controller_node"], [step("next_question", "RequirementQuestion"),
        step("answered_by", "RequirementDecision"), step("triggered", "ControllerSearch"),
        step("recovered", "CertifiedController")])["paths"]
    assert len(paths) == 2

    with monkeypatch.context() as m:
        m.setattr(subprocess, "run", lambda *a, **k: pytest.fail("unexpected process on resume"))
        joint = open_joint(session, branch)
        assert joint.current == row
    with pytest.raises(ValueError, match="stale"):
        joint.advance(first["key"] + "=1")
    for value in [-7, 0, 0]:
        row = joint.advance(row["key"] + f"={value}")
    assert row["state"] == "resolved" and row["basis"]["answers"] == [3, 5]
    assert row["structures"] == [dict(rank=3, ranges={"sample": [100, 100]}, remaining=1)]
    compact = branch / row["folder"] / "check/basis"
    laws = json.loads((compact / "laws.json").read_bytes())["laws"]
    assert [law["id"] for law in laws] == ["silence", "question_1", "question_3", "question_5"]
    check_file(original, profile, compact / "laws.json", compact / "evidence/design-1/certificate.json")
    assert open_joint(session, branch).current == row and session.current == source
    for i, record in enumerate(joint.rounds):
        here = branch / record["folder"]
        page = (here / "index.html").read_text(encoding="utf-8")
        assert page == render_joint(joint.rounds[:i], record)
        for link in re.findall(r'href="([^"]+)"', page):
            assert (here / link.split("#")[0]).is_file()
    assert "Trial &lt;idle&gt;" in page and "through the last recovery" in page
    assert CargoProject(timer).revision == original.revision

    # A different answer on a timed sample exceeds the grammar after an exclusion.
    alternative = tmp_path / "other"
    shutil.copytree(branch / "round-001", alternative / "round-001")
    other = open_joint(session, alternative)
    question = other.advance(first["key"] + "=exclude")["question"]
    assert question["history"] and question["event"] == "sample"
    summary = _cli(timer, base, "--limit", "2", "--depth", "2", "--joint", alternative, "--recover",
                   "--run", "--answer", other.current["key"] + "=-7")
    assert summary["state"] == "model_gap" and not summary["designs"]
    assert summary["recovery"]["core"]["irreducible"]
    assert summary["excluded"] == [first["question"]["exclude"]]
    assert open_joint(session, alternative).current == summary
    expanded = _cli(timer, base, "--limit", "2", "--depth", "2", "--joint", alternative, "--expand", "--run")
    assert expanded["state"] == "asking" and expanded["recovery"]["expanded"]
    assert expanded["decision"] is None and expanded["previous"] == summary["seal"]
    assert expanded["excluded"] == summary["excluded"]
    assert expanded["recovery"]["answer"] == summary["recovery"]["answer"]
    assert {p["family"] for p in expanded["designs"]} == {"timed"}
    assert (alternative / summary["folder"] / "seal.txt").read_text() == summary["seal"]
    assert ((alternative / summary["folder"] / "laws.json").read_bytes()
            == (alternative / expanded["folder"] / "laws.json").read_bytes())
    with monkeypatch.context() as m:
        m.setattr(subprocess, "run", lambda *a, **k: pytest.fail("unexpected process on resume"))
        continued = open_joint(session, alternative)
        assert continued.current == expanded and continued.active == [expanded]
        with pytest.raises(ValueError, match="model gap"):
            continued.expand()
    value = expanded["question"]["choices"][0]["value"]
    following = continued.advance(f'{expanded["key"]}={value}')
    assert following["remaining"] < expanded["remaining"] and following["decision"]["value"] == value
    assert open_joint(session, alternative).current == following
    proof = branch / "round-003/check/search/challenge.json"
    proof.write_bytes(proof.read_bytes() + b" ")
    with pytest.raises(ValueError, match="changed evidence"):
        open_joint(session, branch)
