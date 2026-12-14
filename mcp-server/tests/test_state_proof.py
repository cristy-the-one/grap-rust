"""A sampled pass may hide a much longer failure. Only closure earns a proof."""

from copy import deepcopy
from hashlib import sha256
import json
import random
import subprocess
import sys

import pygrap
import pytest

from grap_mcp.evidence import state_inference as inference
from grap_mcp.evidence.cargo_project import CargoProject
from grap_mcp.evidence.challenge import challenge
from grap_mcp.evidence.challenge_review import render_challenge
from grap_mcp.evidence.state_certificate import check_counterexample, check_file, check_invariant, program
from grap_mcp.evidence.state_product import MAX_US, explore
from grap_mcp.evidence.verification import step
from .test_cargo_impact import ROOT, cargo
from .test_state_machine import EXAMPLE, _cli, _compile, _timer, timer  # noqa: F401
from .test_synthesis import _quiet


def _edge(start, event, delay, end, expect=0):
    return {"from": start, "event": event, "after_us": delay, "to": end, "expect": expect}


def _model(*edges):
    return dict(initial="start", terminal=["done"], transitions=list(edges))


def _assert_closed(model, code, limit=4096):
    result = explore(model, code, limit)
    assert result["state"] == "closed"
    counts = check_invariant(model, code, result["invariant"])
    assert counts == {k: result[k] for k in ("states", "checks", "overflow", "cap_us")}
    return result


def test_preview_never_calls_cargo_and_budget_is_strict(timer, tmp_path, monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("unexpected process"))
    args = (CargoProject(timer), timer / "links.json", timer / "rules.json", tmp_path / "out")
    for value in (0, 65537, -2, 1.5, True):
        with pytest.raises(ValueError, match="proof limit"):
            challenge(*args, prove=True, proof_limit=value)
    assert not args[-1].exists()
    preview = challenge(*args, prove=True)
    data, = preview["synthesis"]
    assert preview["state"] == "preview" and data["state"] == "planned"
    assert "proof" not in data["candidates"][0] and "Beyond the training depth" in render_challenge(preview)
    assert not list(args[-1].rglob("certificate.json"))


def test_clear_on_a_plain_clock_means_time_since_startup():
    # The same control state and age can be reached at different wall times.
    # After clearing to zero a subsequent read distinguishes those visits.
    model = _model(_edge("start", "stamp", 1, "start"), _edge("start", "reset", 0, "q"),
                   _edge("q", "read", 0, "done"))
    plan = dict(family="u64", actions=dict(stamp="stamp", reset="clear", read="keep"),
                outputs=dict(stamp=dict(kind="constant", value=0), reset=dict(kind="constant", value=0),
                             read=dict(kind="threshold", cutoff=20, low=0, high=1)))
    result = explore(model, plan, 100)
    assert result["state"] == "counterexample" and result["actual"] == 1
    assert [s["event"] for s in result["steps"]] == ["stamp"] * 20 + ["reset", "read"]
    assert result["steps"][-1]["us"] == 20
    check_counterexample(model, plan, result["steps"], 1)
    with pytest.raises(ValueError, match="mismatch"):
        check_counterexample(model, plan, result["steps"], 0)
    result["steps"][10]["expect"] = -1
    with pytest.raises(ValueError, match="illegal"):
        check_counterexample(model, plan, result["steps"], 1)
    limited = explore(model, plan, 3)
    assert limited["state"] == "incomplete" and "invariant" not in limited


def test_earliest_arrival_wins_and_overflow_never_wraps():
    code = dict(family="stateless", actions=dict(a="keep", b="keep", read="keep"),
                outputs={name: dict(kind="constant", value=0) for name in ("a", "b", "read")})
    model = _model(_edge("start", "a", MAX_US, "q"), _edge("q", "read", 1, "done", 1),
                   _edge("q", "read", 0, "q"))
    result = _assert_closed(model, code)
    assert result["states"] == 2 and result["overflow"] == 1 and result["checks"] == 2
    model["transitions"].append(_edge("start", "b", 1, "q"))
    with pytest.raises(ValueError, match="not closed"):
        check_invariant(model, code, result["invariant"])
    failure = explore(model, code, 2)
    assert [(s["event"], s["us"]) for s in failure["steps"]] == [("b", 1), ("read", 2)]


def test_zero_time_cycles_use_pre_event_state_and_do_not_unroll_forever():
    code = dict(family="bool", actions=dict(flip="toggle"), outputs=dict(flip=dict(kind="flag", low=0, high=1)))
    model = _model(_edge("start", "flip", 0, "odd"), _edge("odd", "flip", 0, "start", 1))
    result = _assert_closed(model, code, 2)
    assert result["states"] == result["checks"] == 2
    assert result["invariant"][1]["memory"] is True
    result["invariant"][1]["memory"] = 1
    with pytest.raises(ValueError, match="Boolean"):
        check_invariant(model, code, result["invariant"])


@pytest.mark.parametrize("family", ["stateless", "bool", "u64", "Option<u64>"])
def test_saturation_matches_concrete_execution_and_rejects_wrong_last_output(family):
    rng = random.Random(487)
    choices = inference._FAMILIES[family]
    events = [f"e{i}" for i in range(len(choices))]
    for _ in range(25):
        actions = dict(zip(events, rng.sample(choices, len(choices))))
        outputs = {}
        for event in events:
            if family == "bool":
                out = dict(kind="flag", low=-1, high=4)
            elif family == "Option<u64>" and rng.randrange(3) == 0:
                out = dict(kind="present", low=3, high=2)
            else:
                out = dict(kind="threshold", cutoff=rng.randint(1, 21), low=0, high=-6)
                if family == "Option<u64>":
                    out["absent"] = 7
            outputs[event] = out
        code = dict(family=family, actions=actions, outputs=outputs)
        initial = stored = inference._INITIAL[family]
        model = _model()
        now, state = 0, "start"
        for i in range(40):
            event, delay = rng.choice(events), rng.randint(0, 12)
            now += delay
            actual = inference._read(code, stored, event, now)
            stored = inference._advance(initial, stored, actions[event], now)
            target = "done" if i == 39 else f"s{i}"
            model["transitions"].append(_edge(state, event, delay, target, actual))
            state = target
        result = _assert_closed(model, code)
        model["transitions"][-1]["expect"] += 1
        with pytest.raises(ValueError, match="wrong transition"):
            check_invariant(model, code, result["invariant"])
        rejected = explore(model, code, 40)
        assert len(rejected["steps"]) == 40 and rejected["actual"] == actual


def test_same_two_regions_cover_both_off_state_hypotheses(timer):
    law, _ = _compile(timer, _quiet())
    for plan in inference.infer([law], 2)["candidates"]:
        result = _assert_closed(law["model"], program(plan), 2)
        assert result["checks"] == 14 and result["states"] == 2
        for change in ("drop", "duplicate", "time", "parent", "age"):
            rows = deepcopy(result["invariant"])
            if change == "drop":
                rows.pop()
            elif change == "duplicate":
                rows.append(rows[-1])
            elif change == "time":
                rows[1]["us"] += 1
            elif change == "parent":
                rows[1]["via"][0] = 1
            else:
                rows[1]["memory"] = 1
            with pytest.raises(ValueError):
                check_invariant(law["model"], program(plan), rows)


def test_cyclic_models_agree_with_exhaustive_concrete_clock_exploration():
    # Large ticks allow brute-force enumeration right up to the real u64 horizon.
    # Keep every distinct absolute time and register, even if an earlier state looks identical.
    rng = random.Random(23575)
    tick = MAX_US // 10
    for family, options in inference._FAMILIES.items():
        for _ in range(100):
            actions = {e: rng.choice(options) for e in "abc"}
            outputs = {}
            for e in actions:
                if family == "bool":
                    out = dict(kind="flag", low=0, high=1)
                else:
                    out = dict(kind="threshold", low=0, high=1, cutoff=rng.randint(1, 10) * tick + rng.randrange(3))
                    if family == "Option<u64>":
                        out["absent"] = rng.randrange(2)
                outputs[e] = out
            code = dict(family=family, actions=actions, outputs=outputs)
            targets = ["start", "other", "done"]
            model = _model(*[_edge(q, e, rng.choice([0, 1, 2, 7, 10]) * tick, rng.choice(targets))
                             for q in targets[:2] for e in actions])
            initial = inference._INITIAL[family]
            pending = [("start", initial, 0)]
            seen, labels = set(pending), {}
            valid = True
            while pending:
                q, stored, t = pending.pop()
                for i, row in enumerate(model["transitions"]):
                    now, e = t + row["after_us"], row["event"]
                    if row["from"] != q or now > MAX_US:
                        continue
                    actual = inference._read(code, stored, e, now)
                    row["expect"] = labels.setdefault(i, actual)
                    valid &= row["expect"] == actual
                    dest = (row["to"], inference._advance(initial, stored, actions[e], now), now)
                    if dest not in seen and row["to"] != "done":
                        seen.add(dest)
                        pending.append(dest)
            result = explore(model, code, 4096)
            assert result["state"] == ("closed" if valid else "counterexample")
            if valid:
                check_invariant(model, code, result["invariant"])
            else:
                check_counterexample(model, code, result["steps"], result["actual"])


def _checker(timer, certificate):
    return subprocess.run([sys.executable, ROOT / "scripts/check_certificate.py", timer, "--json",
                           "--profile", timer / "links.json", "--laws", timer / "rules.json",
                           "--certificate", certificate], capture_output=True)


@cargo
def test_refinement_replays_long_counterexamples_and_only_exports_a_checked_patch(timer, tmp_path):
    (timer / "rules.json").write_bytes((EXAMPLE / "sparse.json").read_bytes())
    original = CargoProject(timer)
    out = tmp_path / "proof"
    report = _cli(timer, out, "--prove", "--synthesis-limit", "3")
    assert report["state"] == "passed" and CargoProject(timer).revision == original.revision
    data, = report["synthesis"]
    assert data["fits"] == 40 and data["verified"] == 1 and data["histories"] == 81
    first, second, winner = data["candidates"]
    evidence = out / "evidence"
    graph = pygrap.IndexedKnowledgeGraph(str(evidence / "graph"))
    for plan, length, fits in [(first, 62, 24), (second, 92, 12)]:
        assert plan["state"] == "refuted" and "patch" not in plan
        assert plan["remaining_fits"] == fits and all(t["state"] == "passed" for t in plan["tests"])
        proof = plan["proof"]
        assert proof["state"] == "counterexample" and "certificate" not in proof
        ex = proof["counterexample"]
        assert len(ex["steps"]) == length and ex["depth"] == 7
        assert ex["steps"][-1]["expect"] == 0 and ex["actual"] == 1 and ex["steps"][-1]["us"] == 101
        assert len(ex["logs"]) == 2
        for log in ex["logs"]:
            assert f"step {length} sample returned 1, expected 0".encode() in (evidence / log).read_bytes()
        assert sha256((evidence / ex["source"]).read_bytes()).hexdigest() == ex["source_sha256"]
        assert ex["test"] in winner["refinements"]
    assert len(winner["tests"]) == 3 and winner["proof"]["state"] == "proved"
    paths = graph.trace_paths(winner["node"], [step("refined_from", "Counterexample")])["paths"]
    assert {p[-1]["to"] for p in paths} == {p["proof"]["counterexample"]["node"] for p in (first, second)}
    path, = graph.trace_paths(winner["node"], [step("certified_by", "VerificationCertificate"),
                                                step("covers", "VerificationLaw")])["paths"]
    assert path[-1]["to"] == report["laws"]["silence"]["node"]
    cert = evidence / winner["proof"]["certificate"]
    assert digest_file(cert) == winner["proof"]["sha256"]
    assert list(out.rglob("verified.patch")) == [evidence / winner["patch"]]
    result = _checker(timer, cert)
    assert result.returncode == 0 and json.loads(result.stdout)["silence"]["checks"] == 11
    page = (out / "review.html").read_text(encoding="utf-8")
    assert page == render_challenge(report) and "92 events" in page and "Checkable certificate" in page

    # A self-consistent file hash alone must never validate a substituted implementation.
    doc = json.loads(cert.read_bytes())
    source = evidence / winner["source"]
    source.write_bytes(source.read_bytes() + b"// changed\n")
    doc["source_sha256"] = digest_file(source)
    cert.write_text(json.dumps(doc))
    bad = _checker(timer, cert)
    assert bad.returncode == 1 and b"source mismatch" in bad.stderr


def digest_file(path):
    return sha256(path.read_bytes()).hexdigest()


@cargo
def test_bounds_withhold_patches_without_overriding_the_original_verdict(timer, tmp_path):
    result = _cli(timer, tmp_path / "out", "--prove", "--synthesis-limit", "1", "--proof-limit", "1", code=1)
    plan, = result["synthesis"][0]["candidates"]
    assert plan["state"] == plan["proof"]["state"] == "incomplete"
    assert "budget" in plan["reason"] and "patch" not in plan
    assert result["state"] == "counterexample" and not list(tmp_path.rglob("certificate.json"))


@cargo
def test_replay_expansion_and_every_applicable_law_are_bound_to_the_certificate(timer, tmp_path):
    rule = _quiet()
    rule["replay"] = [dict(event=e, after_us=t) for e, t in [
        ("arm", 1), ("pulse", 1), ("disarm", 2), ("arm", 1), ("sample", 99)]]
    second = dict(_timer(), id="also_armed")
    rules = timer / "rules.json"
    rules.write_text(json.dumps(dict(version=1, project="timer", laws=[rule, second])))
    out = tmp_path / "mixed"
    report = _cli(timer, out, "--prove", "--synthesis-limit", "1", code=1)
    plan, = report["synthesis"][0]["candidates"]
    cert = out / "evidence" / plan["proof"]["certificate"]
    doc = json.loads(cert.read_bytes())

    def check():
        return check_file(CargoProject(timer), timer / "links.json", rules, cert)

    assert len(report["laws"]["silence"]["cases"]) == 1
    assert {k: r["checks"] for k, r in check().items()} == {"silence": 14, "also_armed": 6}
    for key in ["revision", "rules_sha256", "profile_sha256", "patch_sha256"]:
        cert.write_text(json.dumps(dict(doc, **{key: "0" * 64})))
        with pytest.raises(ValueError):
            check()
    cert.write_text(json.dumps(dict(doc, invariants={"silence": doc["invariants"]["silence"]})))
    with pytest.raises(ValueError):
        check()
    bad = deepcopy(doc)
    bad["controller"]["actions"]["pulse"] = "unknown"
    cert.write_text(json.dumps(bad))
    with pytest.raises(ValueError, match="invalid update"):
        check()
    cert.write_text(json.dumps(doc))
    (out / "evidence" / plan["patch"]).write_bytes(b"edited")
    with pytest.raises(ValueError, match="patch mismatch"):
        check()
