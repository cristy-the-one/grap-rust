"""Causal replay must be invariant to the recorder's serialization of worker logs."""

from collections import Counter
import json
from pathlib import Path
import random
import subprocess
import sys

import pytest

from grap_mcp.evidence.temporal import replay
from grap_mcp.evidence.happens_before import HappensBefore
from grap_mcp.evidence.instrumentation import generate
from grap_mcp.evidence.replay import load_rules, review_temporal
from grap_mcp.evidence.temporal_review import render_temporal
from tests.test_instrumentation import compile_rust, record


ROOT = Path(__file__).parents[2]
PROFILE = ROOT / "examples/causal-profile.json"
SOURCE = ROOT / "examples/causal_controller.rs"
CLI = ROOT / "scripts/trace_evidence.py"
TEMPLATES = ROOT / "scripts/templates"


def event(worker, seq, name, task="paint", **fields):
    return dict(worker=worker, seq=seq, event=name, task=task, **fields)


def release(worker, seq, token):
    return event(worker, seq, "release", task="sender", token=token)


def acquire(worker, seq, token):
    return event(worker, seq, "acquire", task="receiver", token=token)


def run(kind, events, lost=0):
    return replay(dict(kind=kind, ordering="causal"), dict(ordering="causal", events=events, lost=lost))


def test_sparse_clocks_and_witness_paths_against_explicit_reachability():
    rng = random.Random(3051)
    for _ in range(80):
        counts, expected, nodes = Counter(), {}, {}
        releases, acquires, pending = {}, {}, []
        for i in range(45):
            worker = str(rng.randrange(6))
            counts[worker] += 1
            key = worker, counts[worker]
            nodes[key] = i
            parents = [(worker, counts[worker] - 1)] if counts[worker] > 1 else []
            if pending and rng.random() < 0.4:
                token = pending.pop(rng.randrange(len(pending)))
                acquires[token] = key
                parents.append(releases[token])
            elif rng.random() < 0.7:
                releases[i] = key
                pending.append(i)
            expected[key] = set(parents).union(*(expected[p] for p in parents))
        graph = HappensBefore(nodes, releases, acquires)
        for end, ancestors in expected.items():
            assert {k for k in nodes if graph.before(k, end)} == ancestors
            if not ancestors:
                continue
            start = rng.choice(sorted(ancestors))
            witness = graph.witness("observed", "test", (start, end), [(start, end)])
            steps = witness["events"]
            assert steps[0] == nodes[start] and steps[-1] == nodes[end]
            previous = start
            for edge in witness["edges"]:
                assert steps[edge["from"]] == nodes[previous]
                current = list(nodes)[steps[edge["to"]]]
                if edge["kind"] == "handoff":
                    assert graph.transfers[current] == previous
                else:
                    assert previous[0] == current[0] and previous[1] < current[1]
                previous = current
            assert previous == end


def test_transitive_migration_uses_two_tokens_and_ignores_file_order():
    events = [event("A", 1, "run"), event("A", 2, "yield"), release("A", 3, "request"),
              acquire("B", 1, "request"), release("B", 2, "reply"),
              acquire("C", 1, "reply"), event("C", 2, "run")]
    expected = run("after_yield", events)
    assert expected["state"] == "violated" and expected["workers"] == 3
    proof = expected["witnesses"][0]
    assert proof["events"] == events
    assert [edge["kind"] for edge in proof["edges"]].count("handoff") == 2
    for i in range(20):
        random.Random(i).shuffle(events)
        assert run("after_yield", events) == expected


def test_task_identity_and_recorder_order_are_not_edges():
    events = [event("A", 1, "run"), event("A", 2, "yield"), event("B", 1, "run")]
    result = run("after_yield", events)
    assert result["state"] == "inconclusive"
    assert result["witnesses"][0]["edges"][0]["kind"] == "unlinked"
    assert run("after_yield", events[:2])["state"] == "inconclusive"
    assert run("after_yield", events[:1])["state"] == "not_exercised"
    assert run("after_yield", events[:2] + [event("A", 3, "run")])["state"] == "observed"


@pytest.mark.parametrize("events,pattern", [
    ([release("a", 1, "x"), release("b", 1, "x")], "duplicate release"),
    ([acquire("a", 1, "x"), acquire("b", 1, "x")], "duplicate acquire"),
    ([acquire("a", 1, "x"), release("a", 2, "x")], "cycle"),
    ([acquire("a", 1, "x"), release("a", 2, "y"), acquire("b", 1, "y"), release("b", 2, "x")], "cycle"),
    ([event("a", 1, "run"), event("a", 1, "yield")], "duplicate"),
    ([event("a", True, "run")], "sequence"),
    ([event("a", 2, "run")], "gap"),
    ([event(" ", 1, "run")], "worker"),
    ([release("a", 1, "")], "token"),
    ([event("a", 1, "run", us=3)], "unexpected"),
])
def test_malformed_graph_rejected(events, pattern):
    with pytest.raises(ValueError, match=pattern):
        run("after_yield", events)


def test_lost_and_unmatched_streams_cannot_establish_a_verdict():
    events = [event("a", 1, "run"), event("a", 2, "yield"), event("a", 3, "run")]
    assert run("after_yield", events, lost=1)["state"] == "inconclusive"
    assert run("after_yield", events[1:], lost=1)["state"] == "inconclusive"
    for extra in (release("a", 4, "x"), acquire("b", 1, "x")):
        result = run("after_yield", events + [extra])
        assert result["state"] == "inconclusive" and "Unpaired" in result["reason"]


def test_engine_needs_independent_prior_worker_registration_and_binding():
    bind = event("a", 1, "bind", owner="display")
    register = event("b", 1, "register", task="init", owner="io")
    dispatch = event("b", 3, "run")
    sequence = [bind, release("a", 2, "x"), register, acquire("b", 2, "x"), dispatch]
    result = run("ownership", sequence)
    assert result["state"] == "violated"
    assert register in result["witnesses"][0]["events"]
    register["owner"] = "display"
    assert run("ownership", sequence)["state"] == "observed"
    assert run("ownership", [bind, register, event("b", 2, "run")])["state"] == "inconclusive"
    assert run("ownership", [bind, event("a", 2, "run")])["state"] == "inconclusive"
    with pytest.raises(ValueError, match="duplicate binding"):
        run("ownership", sequence + [dict(bind, seq=3)])


def test_progress_requires_a_different_task_on_the_same_worker_before_wake():
    sleep = event("a", 1, "sleep")
    other = event("a", 2, "run", task="poll")
    path = [sleep, other, release("a", 3, "x"), acquire("b", 1, "x"), event("b", 2, "wake")]
    assert run("progress", path)["state"] == "observed"
    assert run("progress", [sleep, dict(other, task="paint"), *path[2:]])["state"] == "inconclusive"
    assert run("progress", [sleep, dict(other, worker="c", seq=1), release("a", 2, "x"),
                            *path[3:]])["state"] == "inconclusive"
    unordered = [sleep, release("a", 2, "x"), dict(other, seq=3), *path[3:]]
    assert run("progress", unordered)["witnesses"][0]["edges"][-1]["kind"] == "unlinked"


def test_fifo_requires_order_on_both_sides_and_preserves_repeated_values():
    puts = [event("p", i, "put", item=v) for i, v in enumerate("AAB", 1)]
    takes = [event("c", i, "take", item=v) for i, v in enumerate("AAB", 1)]
    assert run("fifo", puts + takes)["state"] == "inconclusive"
    ordered = puts + [release("p", 4, "ready"), acquire("c", 1, "ready")]
    assert run("fifo", ordered + [dict(e, seq=e["seq"] + 1) for e in takes])["state"] == "observed"
    # Two distinct producer and consumer chains prove a position mismatch
    # even when the log has no cross-worker handoffs.
    takes[1]["item"] = "B"
    assert run("fifo", puts + takes)["state"] == "violated"
    assert run("fifo", [*puts[:2], dict(puts[2], worker="other", seq=1), *takes])["state"] == "inconclusive"
    assert run("fifo", [takes[0], release("c", 2, "early"), acquire("p", 1, "early"),
                        dict(puts[0], seq=2)])["state"] == "violated"


def test_causal_rule_cannot_silently_downgrade_to_timestamp_order(tmp_path):
    rules = load_rules(PROFILE, archive=False)
    doc = dict(version=1, project=rules["project"], revision="lab",
               streams=[dict(id="s", check="resume", lost=0, events=[], end_us=42)])
    path = tmp_path / "trace.json"
    path.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="ordering"):
        review_temporal(rules, events=path)
    profile = json.loads(PROFILE.read_bytes())
    profile["checks"][0].update(kind="deadline", limit_us=1)
    path.write_text(json.dumps(profile))
    with pytest.raises(ValueError, match="timed"):
        load_rules(path, archive=False)
    with pytest.raises(ValueError, match="matching"):
        replay(dict(kind="fifo"), dict(ordering="causal", events=[], lost=0))


def test_untrusted_event_labels_are_text_in_the_report(tmp_path):
    task = '<script>alert("x")</script>'
    events = [event("<W>", 1, "run", task), event("<W>", 2, "yield", task), event("B", 1, "run", task)]
    doc = dict(version=1, project="Display pipeline", revision="demo",
               streams=[dict(id="s", check="resume", ordering="causal", lost=0, events=events)])
    path = tmp_path / "events.json"
    path.write_text(json.dumps(doc))
    data = review_temporal(load_rules(PROFILE, archive=False), events=path)
    html = "".join(render_temporal(data))
    assert "No recorded path" in html and "&lt;W&gt;" in html
    assert "<script>" not in html and "&lt;script&gt;" in html


def test_mixed_recording_preserves_timed_single_thread_guard(tmp_path):
    profile = json.loads(PROFILE.read_bytes())
    profile["checks"].append(dict(id="delay", requirement="T", kind="deadline", limit_us=10, claim="Reply"))
    rules = tmp_path / "mixed.json"
    rules.write_text(json.dumps(profile))
    src = tmp_path / "mixed.rs"
    text = SOURCE.read_text("utf-8").replace("let mut io = Worker", 'response("cmd"); let mut io = Worker')
    src.write_text(text.replace("fn main() {", '''
// req-Id: T
fn request(id: &str) { let _ = id; }
// req-Id: T
fn response(id: &str) { let _ = id; }
fn main() {
    request("cmd");
'''), encoding="utf-8")
    _, files = generate(src, rules, TEMPLATES)
    path = tmp_path / "events.json"
    record(compile_rust(tmp_path, files["instrumented.rs"]), path)
    data = review_temporal(load_rules(rules, archive=False), events=path)
    assert data["summary"] == {"observed": 4, "inconclusive": 1}
    timed = data["temporal"][-1]["checks"][0]["streams"][0]
    assert timed["lost"] == 1 and "end_us" in timed


def test_real_threads_generate_replayable_proofs_and_gate_statuses(tmp_path):
    plan, files = generate(SOURCE, PROFILE, TEMPLATES)
    assert plan["summary"] == {"instrument": 4}
    executable = compile_rust(tmp_path, files["instrumented.rs"])
    for i, (args, code, expected) in enumerate([
        ([], 0, {"observed": 4}),
        (["--migrate"], 1, {"observed": 2, "violated": 2}),
        (["--migrate", "--unlinked"], 2, {"inconclusive": 4}),
        (["--reverse"], 1, {"observed": 3, "violated": 1}),
    ]):
        path = tmp_path / f"{i}.json"
        record(executable, path, *args)
        cmd = [sys.executable, "-I", "-S", CLI, path, "--temporal", "--profile", PROFILE, "--fail-on-violation"]
        proc = subprocess.run([*cmd, "--json"], capture_output=True)
        assert proc.returncode == code, proc.stderr
        data = json.loads(proc.stdout)
        assert data["summary"] == expected
        if i == 1:
            report = tmp_path / "report.html"
            assert subprocess.run([*cmd, "--html", report]).returncode == 1
            html = report.read_text("utf-8")
            assert "Handoff" in html and "output-ready" in html and "batch-ready" in html
            follow, outputs = generate(SOURCE, PROFILE, TEMPLATES, events=path)
            assert not outputs and follow["summary"] == {"investigate": 2, "observed": 2}
        if i == 2:
            follow, outputs = generate(SOURCE, PROFILE, TEMPLATES, events=path)
            assert not outputs and follow["summary"] == {"link": 4}
            for check in follow["checks"]:
                a, b = check["missing_link"]["endpoints"]
                assert a["worker"] != b["worker"]
