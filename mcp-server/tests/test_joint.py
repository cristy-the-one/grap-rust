"""Independent checks for interviews over both controller structure and integer time."""

from collections import Counter
from itertools import product
import json
import random
import re
import shutil
import subprocess

import pygrap
import pytest

from grap_mcp.evidence import joint_policy as policy, joint_search as search
from grap_mcp.evidence.cargo_project import CargoProject
from grap_mcp.evidence.interview import _cut, open_session
from grap_mcp.evidence.joint import open_joint
from grap_mcp.evidence.joint_review import render_joint
from grap_mcp.evidence.state_certificate import check_file
from grap_mcp.evidence.state_inference import _INITIAL, _advance, _read
from grap_mcp.evidence.state_product import MAX_US, explore
from grap_mcp.evidence.verification import step
from .test_adequacy import _plan, _threshold
from .test_cargo_impact import cargo
from .test_interview import _cli
from .test_state_machine import EXAMPLE, timer  # noqa: F401


def _population():
    # The six structures inferred from the sparse table, before the first answer.
    law, = json.loads((EXAMPLE / "sparse.json").read_bytes())["laws"]
    laws = [dict(model=law, requirement="TIMER")]
    codes, docs = {}, {}
    actions = [("keep", "stamp", "stamp"), ("stamp", "keep", "refresh"),
               ("stamp", "keep", "stamp"), ("stamp", "keep", "stamp"),
               ("stamp", "stamp", "stamp"), ("stamp", "clear", "refresh")]
    for rank, (arm, disarm, pulse) in enumerate(actions, 3):
        optional = rank % 2 == 0
        output = _threshold(100, absent=0) if optional else _threshold(100)
        code = _plan(rank, "Option<u64>" if optional else "u64", dict(arm=arm, disarm=disarm, pulse=pulse), output)
        code["outputs"]["sample"] = code["outputs"].pop("read")
        code["actions"]["sample"] = code["actions"].pop("read")
        del code["rank"]
        codes[rank] = code
        docs[rank] = dict(controller=code, invariants=dict(silence=explore(law, code, 1000)["invariant"]))
    return laws, codes, search.families(docs, {"silence": law})


def test_entire_timer_policy_reaches_the_binary_lower_bound():
    laws, codes, pool = _population()
    first = search.search(laws, codes, pool, [], 4, {})
    assert first["remaining"] == 539 and len(pool) == 6
    q = first["question"]
    assert q["event"] == "sample" and q["us"] == 100
    assert [c["remaining"] for c in q["choices"]] == [270, 269]
    report, nodes = policy.build(first, laws, laws[0], codes, [], 4, 31)
    assert report["state"] == "complete" and report["optimal"]
    assert report["resolved"] == 539 and len(nodes) == 1077
    assert report["worst_case"] == report["lower_bound"] == 10
    assert report["histogram"] == {"9": 485, "10": 54}
    nodes[1]["remaining"] -= 1
    with pytest.raises(ValueError, match="response counts"):
        policy._replay(nodes, codes, pool)
    partial, _ = policy.build(first, laws, laws[0], codes, [], 4, 1, budget=first["cells"])
    assert partial["state"] == "partial" and partial["unresolved"] == 539 and "optimal" not in partial
    for budget in (1, first["cells"], first["cells"] + 1):
        limited, tree = policy.build(first, laws, laws[0], codes, [], 4, 31, budget=budget)
        assert limited["state"] == "limited" and tree is None


def test_a_single_answer_can_discard_a_structure_and_trim_two_intervals():
    laws, codes, pool = _population()
    for value in (0, 1, 1):
        q = search.search(laws, codes, pool, [], 4, {})["question"]
        pool = search.narrow(pool, q, value)
    assert [r["event"] for r in q["history"]] == ["arm", "disarm"]
    assert [(s["rank"], s["ranges"]["sample"]) for s in pool] == [(4, [11, 44]), (6, [11, 44])]
    assert q["worst_case"] == 68 and q["us"] == 45
    assert search.narrow(pool, q, "exclude") == pool and search.narrow(pool, q, -42) == []
    assert search.search(laws, codes, [], [], 4, {})["state"] == "conflict"


def test_sufficient_subset_has_to_reject_other_structures_as_well_as_other_deadlines():
    laws, codes, initial = _population()
    pool, history = initial, []
    answer = None
    for i, value in enumerate([0, 1, 0, 1, 0, 0, 1, 0, 1], 1):
        q = search.search(laws, codes, pool, [], 4, {})["question"]
        history.append(dict(number=i, question=q, decision=answer))
        answer = dict(value=value, law=f"question_{i}")
        pool = search.narrow(pool, q, value)
        laws = policy.extend(laws, laws[0], q, value)
    row = dict(structures=pool, decision=answer)
    assert pool == [search._family(8, {"sample": [37, 37]})]
    assert policy.basis(history, row, codes, initial) == [(i, f"question_{i}") for i in (3, 8, 9)]


def _small():
    return [dict(model=dict(initial="off", terminal=["done"], transitions=[
        {"from": "off", "event": "arm", "to": "on"},
        {"from": "on", "event": "reset", "to": "off"},
        {"from": "on", "event": "read", "to": "done"}]))]


def _brute(programs, cuts):
    """No clock test exceeds 3. Delay 4 also represents all larger delays here."""
    best = len(programs)
    for length in (1, 2, 3):
        for prefix in product(("arm", "reset", "read"), repeat=length - 1):
            events = (*prefix, "read")
            for delays in product(range(5), repeat=length):
                if any(list(events[:len(c["events"])]) == c["events"] and all(
                        d is None or d == t for d, t in zip(c["delays"], delays)) for c in cuts):
                    continue
                now = 0
                states = [_INITIAL[p["family"]] for p in programs]
                for i, (e, d) in enumerate(zip(events, delays)):
                    now += d
                    groups = Counter(_read(p, s, e, now) for p, s in zip(programs, states))
                    if len(groups) > 1:
                        if i + 1 == length:
                            best = min(best, max(groups.values()))
                        break
                    states = [_advance(_INITIAL[p["family"]], s, p["actions"][e], now)
                              for p, s in zip(programs, states)]
    return best


def test_symbolic_optimization_matches_exhaustive_search_with_multiple_clocks_and_exclusions():
    rng = random.Random(37)
    for _ in range(12):
        codes = {
            1: _plan(1, "stateless", dict(arm="keep", reset="keep"), _threshold(3)),
            2: _plan(2, "Option<u64>", dict(arm="stamp", reset="clear"), _threshold(3, absent=-1)),
            3: _plan(3, "u64", dict(arm="stamp", reset="stamp"), _threshold(3)),
            4: _plan(4, "bool", dict(arm="set", reset="toggle"), dict(kind="flag", low=-1, high=0)),
        }
        codes[3]["outputs"]["read"]["high"] = rng.choice([1, 2, -1])
        pool = [search._family(i, {"read": [rng.randint(1, 3), 3]} if i < 4 else {}) for i in codes]
        cuts = [dict(events=["read"], delays=[None]), dict(events=["reset", "read"], delays=[0, None]),
                dict(events=["arm", "read"], delays=[0, rng.randint(1, 3)])]
        result = search.search(_small(), codes, pool, cuts, 3, {})
        concrete = [p for _, _, p in policy.programs(codes, pool)]
        q = result["question"]
        assert q["worst_case"] == _brute(concrete, cuts)
        counts = Counter(policy._observe(p, q) for p in concrete)
        assert counts == {c["value"]: c["remaining"] for c in q["choices"]}
        assert _cut(q) not in cuts


def test_ternary_split_preserves_an_independent_threshold_and_counts_each_combination():
    codes, pool = {}, []
    for rank, limit in ((1, 3), (2, 2)):
        code = _plan(rank, "stateless", dict(arm="keep", reset="keep"), _threshold(limit))
        code["outputs"]["read"]["high"] = rank
        code["outputs"]["reset"] = _threshold(4)
        codes[rank] = code
        pool.append(search._family(rank, {"read": [1, limit], "reset": [1, 4]}))
    laws = _small()
    result = search.search(laws, codes, pool, [], 2, {})
    q = result["question"]
    assert (q["event"], q["us"], result["remaining"]) == ("read", 2, 20)
    assert [(c["value"], c["remaining"]) for c in q["choices"]] == [(0, 4), (1, 8), (2, 8)]
    for option in q["choices"]:
        family, = option["structures"]
        assert family["ranges"]["reset"] == [1, 4]
    target = dict(laws[0], requirement="TWO")
    report, _ = policy.build(result, laws, target, codes, [], 2, 8)
    assert report["state"] == "complete" and report["resolved"] == 20
    assert report["worst_case"] == 4 and report["lower_bound"] == 3 and not report["optimal"]


def test_extreme_cutoffs_are_symbolic_and_a_search_limit_withholds_the_question():
    codes = {1: _plan(1, "stateless", {"arm": "keep", "reset": "keep"}, _threshold(MAX_US))}
    pool = [search._family(1, {"read": [1, MAX_US]})]
    result = search.search(_small(), codes, pool, [], 2, {})
    q = result["question"]
    assert q["worst_case"] == 2**63 and q["us"] == 2**63 - 1
    summary, tree = policy.build(result, _small(), {}, codes, [], 2, 31)
    assert summary["state"] == "limited" and tree is None
    limited = search.search(_small(), codes, pool, [], 2, {}, budget=2)
    assert limited["state"] == "incomplete" and "question" not in limited
    cuts = [dict(events=[e], delays=[None]) for e in ("arm", "reset", "read")]
    assert search.search(_small(), codes, pool, cuts, 2, {})["state"] == "unresolved"


def test_identical_structures_are_counted_once_and_fixed_outputs_can_still_disagree():
    a = _plan(1, "stateless", {"arm": "keep", "reset": "keep"}, dict(kind="constant", value=0))
    del a["rank"]
    doc = dict(controller=a, invariants={})
    b = dict(a, outputs=dict(a["outputs"], read=dict(kind="constant", value=-3)))
    docs = {1: doc, 2: doc, 3: dict(doc, controller=b)}
    pool = search.families(docs, {})
    assert [p["rank"] for p in pool] == [1, 3]
    q = search.search(_small(), {1: a, 3: b}, pool, [], 1, {})["question"]
    assert [c["value"] for c in q["choices"]] == [-3, 0]
    assert q["worst_case"] == 1


@cargo
def test_joint_interview_replays_and_proves_a_minimum_answer_set(timer, tmp_path, monkeypatch):
    base, branch = tmp_path / "source", tmp_path / "joint"
    profile, rules = timer / "links.json", timer / "rules.json"
    data = json.loads((EXAMPLE / "sparse.json").read_bytes())
    data["laws"][0]["transitions"][3]["after_us"] = 97
    rules.write_text(json.dumps(data))
    original = CargoProject(timer)
    args = ("--limit", "2", "--depth", "2")
    first = _cli(timer, base, *args, "--run")
    opts = (*args, "--joint", branch)
    assert "cannot be combined" in _cli(timer, base, *opts, "--deadlines", branch, error=True)
    assert "needs --deadlines" in _cli(timer, base, *opts, "--design", "1", error=True)
    assert "separate directory" in _cli(timer, base, *args, "--joint", base, error=True)
    preview = _cli(timer, base, *opts)
    assert preview["remaining"] == 5 and not branch.exists()
    assert preview["policy"]["worst_case"] == 3 and preview["policy"]["optimal"]
    row = _cli(timer, base, *opts, "--run")
    assert row["question"] == preview["question"]
    assert row["question"]["predicted"] == [1, 1, 0, 0]
    assert [r["actual"] for r in row["experiment"]["probes"][0]["responses"]] == [1, 1, 0, 0]
    conflict = tmp_path / "other"
    shutil.copytree(branch, conflict)
    other = _cli(timer, base, *args, "--joint", conflict, "--run", "--answer", row["key"] + "=-3")
    assert other["state"] == "conflict" and not other["designs"] and not other["structures"]
    session = open_session(original, profile, rules, base, limit=2, depth=2)
    with monkeypatch.context() as m:
        m.setattr(subprocess, "run", lambda *a, **k: pytest.fail("unexpected process"))
        trial = open_joint(session, branch)
        assert trial.current == row
    with pytest.raises(ValueError, match="stale"):
        trial.advance("old=1")
    for value in (0, 0, 1):
        row = trial.advance(row["key"] + f"={value}", "<trial> & evidence")
    assert row["state"] == "resolved" and row["remaining"] == 1
    assert row["structures"] == [dict(rank=2, ranges={"sample": [99, 99]}, remaining=1)]
    # At arm@1, the 100 us startup timer can mimic the 99 us arm timer.
    # Only the first answer rules out that remaining alternative.
    assert row["basis"]["answers"] == [1, 2, 3]
    assert _cli(timer, base, *opts) == row and _cli(timer, base, *args) == first
    folder = branch / row["folder"]
    proof = folder / "check/evidence/design-1/certificate.json"
    compact = folder / "check/basis"
    assert len(check_file(original, profile, folder / "laws.json", proof)) == 4
    compact_proof = compact / "evidence/design-1/certificate.json"
    assert len(check_file(original, profile, compact / "laws.json", compact_proof)) == 4
    assert row["designs"][0]["source_sha256"] == row["basis"]["design"]["source_sha256"]
    graph = pygrap.IndexedKnowledgeGraph(str(folder / "check/evidence/graph"))
    assert graph.trace_paths(row["controller_node"], [step("includes", "CertifiedController")])["paths"]
    for i, record in enumerate(trial.rounds):
        here = branch / record["folder"]
        page = (here / "index.html").read_text(encoding="utf-8")
        assert page == render_joint(trial.rounds[:i], record)
        for link in re.findall(r'href="([^"]+)"', page):
            assert (here / link).is_file()
    assert "&lt;trial&gt; &amp; evidence" in page and "<trial>" not in page
    assert CargoProject(timer).revision == original.revision
    saved = branch / "round-001/check/policy.json"
    saved.write_bytes(saved.read_bytes() + b" ")
    with pytest.raises(ValueError, match="changed evidence"):
        open_joint(session, branch)
