"""Finite-window properties, hostile inputs and revision-safe graph joins."""

from hashlib import sha256
from itertools import permutations
import json
from pathlib import Path
import subprocess
import sys

import pygrap
import pytest

from grap_mcp.evidence.replay import load_rules, review_temporal
from grap_mcp.evidence.temporal import replay
from grap_mcp.evidence.verification import Verification
from tests.test_evidence import REQ, TEST, XML, api, archive, artifact, corpus


ROOT = Path(__file__).parents[2]
CLI = ROOT / "scripts" / "trace_evidence.py"


def events(*entries):
    return [dict(seq=i, us=us, event=name, **fields)
            for i, (us, name, fields) in enumerate(entries, 1)]


def run(kind, *entries, end=None, lost=0, **params):
    return replay(dict(kind=kind, **params), dict(events=events(*entries), lost=lost,
                  end_us=end if end is not None else entries[-1][0] if entries else 0))


@pytest.mark.parametrize("delay,expected", [(49, "observed"), (50, "observed"), (51, "violated")])
def test_deadline_correlates_interleaved_requests_and_uses_inclusive_limit(delay, expected):
    result = run("deadline", (2, "request", {"id": "A"}), (3, "request", {"id": "B"}),
                 (3, "response", {"id": "B"}), (delay + 2, "response", {"id": "A"}), limit_us=50)
    assert result["state"] == expected
    assert result["worst_margin_us"] == 50 - delay
    assert [e["seq"] for e in result["witnesses"][0]["events"]] == [1, 4]


@pytest.mark.parametrize("end,expected", [(59, "inconclusive"), (60, "violated"), (61, "violated")])
def test_missing_reply_needs_observation_through_the_deadline(end, expected):
    assert run("deadline", (10, "request", {"id": "x"}), end=end, limit_us=50)["state"] == expected


def test_pending_work_does_not_hide_a_concrete_miss():
    result = run("deadline", (1, "request", {"id": "a"}), (10, "request", {"id": "b"}),
                 end=10, limit_us=8)
    assert result["state"] == "violated"
    assert result["counts"] == {"violated": 1, "inconclusive": 1}
    assert result["witnesses"][0]["due_us"] == 9


def test_heartbeat_timeout_restarts_on_refresh_and_rearming():
    result = run("silence", (0, "arm", {}), (250, "heartbeat", {}),
                 (549, "warning", dict(active=False)), (550, "warning", dict(active=True)),
                 (551, "disarm", {}), (900, "warning", dict(active=True)),
                 (950, "arm", {}), (1000, "warning", dict(active=False)), limit_us=300)
    assert result["state"] == "observed" and result["counts"] == {"observed": 3}
    assert [w["elapsed_us"] for w in result["witnesses"]] == [299, 300]


@pytest.mark.parametrize("at,active", [(299, True), (300, False), (301, False)])
def test_heartbeat_counterexamples(at, active):
    result = run("silence", (0, "arm", {}), (at, "warning", dict(active=active)), limit_us=300)
    assert result["state"] == "violated"
    assert result["witnesses"][0]["expected"] is not active


def test_silence_needs_observation_on_both_sides():
    trace = (0, "arm", {}), (299, "warning", dict(active=False))
    assert run("silence", *trace, end=500, limit_us=300)["state"] == "not_exercised"
    with pytest.raises(ValueError):
        run("silence", *trace, (300, "arm", {}), limit_us=300)


def test_checked_in_heartbeat_example():
    rules = load_rules(ROOT / "examples/heartbeat-rules.json", archive=False)
    report = review_temporal(rules, events=ROOT / "examples/heartbeat-events.json")
    streams = report["temporal"][0]["checks"][0]["streams"]
    assert [s["state"] for s in streams] == ["observed", "violated", "violated"]
    assert streams[1]["witnesses"][0]["events"][0]["seq"] == 4
    assert streams[2]["witnesses"][0]["elapsed_us"] == 300000
    assert report["summary"] == {"violated": 1}


@pytest.mark.parametrize("duration,elapsed,state", [
    (100, 99, "violated"), (100, 100, "observed"), (100, 125, "observed"), (0, 0, "observed")])
def test_sleep_uses_request_specific_lower_bound(duration, elapsed, state):
    result = run("sleep", (5, "sleep", dict(task="T", duration_us=duration)),
                 (5 + elapsed, "wake", dict(task="T")))
    assert result["state"] == state
    assert result["worst_margin_us"] == elapsed - duration


def test_sleep_without_wake_has_no_invented_upper_bound():
    assert run("sleep", (0, "sleep", dict(task="x", duration_us=1)), end=5000)["state"] == "inconclusive"


@pytest.mark.parametrize("task,worker,expected", [
    ("b", "1", "observed"), ("a", "1", "inconclusive"), ("b", "2", "inconclusive")])
def test_progress_is_a_different_task_on_the_same_worker_inside_the_window(task, worker, expected):
    result = run("progress", (0, "run", dict(task="b", worker="1")),
                 (2, "sleep", dict(task="a", worker="1")), (3, "run", dict(task=task, worker=worker)),
                 (4, "wake", dict(task="a")), (5, "run", dict(task="b", worker="1")))
    assert result["state"] == expected


def test_fifo_rejects_all_permutations_except_original_even_with_duplicates():
    sent = tuple("ABAC")
    for received in set(permutations(sent)):
        result = run("fifo", *((0, "put", dict(item=x)) for x in sent),
                     *((0, "take", dict(item=x)) for x in received))
        assert result["state"] == ("observed" if received == sent else "violated")
        if sent != received:
            first = next(i for i, (a, b) in enumerate(zip(sent, received)) if a != b)
            assert [e["seq"] for e in result["witnesses"][0]["events"]] == [first + 1, first + 5]


def test_empty_tail_and_trivial_fifo_are_distinct():
    assert run("fifo")["state"] == "not_exercised"
    put, take = (0, "put", dict(item="A")), (2, "take", dict(item="A"))
    assert run("fifo", take)["state"] == "violated"
    assert run("fifo", put, take)["state"] == "not_exercised"
    assert run("fifo", put, (1, "put", dict(item="B")), take)["state"] == "inconclusive"


def test_binding_survives_yield_and_expires_at_finish():
    first = (0, "bind", dict(task="a", owner="1")), (1, "run", dict(task="a", owner="1"))
    changed = (3, "run", dict(task="a", owner="2"))
    assert run("ownership", *first)["state"] == "observed"
    assert run("after_yield", *first)["state"] == "not_exercised"
    pending = (*first, (2, "yield", dict(task="a")))
    assert run("after_yield", *pending)["state"] == "inconclusive"
    moved = run("after_yield", *pending, changed)
    assert moved["state"] == "violated"
    assert [e["seq"] for e in moved["witnesses"][0]["events"]] == [1, 3, 4]
    assert run("after_yield", *pending, (3, *first[1][1:]))["state"] == "observed"
    assert run("ownership", *first, (2, "finish", dict(task="a")),
               (3, "bind", dict(task="a", owner="2")), changed)["state"] == "observed"


def test_pool_requires_exhaustion_and_reuse():
    start = (0, "open", dict(capacity=1)), (1, "acquire", dict(task="a", ok=True))
    refused = (2, "acquire", dict(task="b", ok=False))
    freed = (3, "release", dict(task="a"))
    assert run("pool", *start)["state"] == "not_exercised"
    assert run("pool", *start, refused)["state"] == "inconclusive"
    assert run("pool", *start, (2, "acquire", dict(task="b", ok=True)))["state"] == "violated"
    for success in [True, False]:
        result = run("pool", *start, refused, freed, (4, "acquire", dict(task="b", ok=success)))
        assert result["state"] == ("observed" if success else "violated")
        if not success:
            assert result["witnesses"][0]["occupied"] == 0


def test_overflow_requires_both_reachable_branches():
    spill = (1, "spawn", dict(local_full=True, global_full=False, result="global"))
    full = (2, "spawn", dict(local_full=True, global_full=True, result="fatal"))
    assert run("overflow", spill)["state"] == "not_exercised"
    assert run("overflow", spill, full)["state"] == "observed"
    assert run("overflow", spill, (2, "spawn", dict(full[2], result="local")))["state"] == "violated"


@pytest.mark.parametrize("kind,entries", [
    ("pool", [(1, "open", dict(capacity=True))]),
    ("pool", [(1, "open", dict(capacity=0))]),
    ("pool", [(1, "acquire", dict(task="x", ok=True))]),
    ("pool", [(1, "open", dict(capacity=2)), (2, "release", dict(task="a"))]),
    ("pool", [(1, "open", dict(capacity=2)), (2, "acquire", dict(task="a", ok=1))]),
    ("ownership", [(1, "run", dict(task="x", owner="1"))]),
    ("after_yield", [(0, "bind", dict(task="x", owner="1")), (1, "yield", dict(task="x"))]),
    ("sleep", [(0, "wake", dict(task="x"))]),
    ("sleep", [(0, "sleep", dict(task="x", duration_us=-1))]),
    ("deadline", [(0, "request", dict(id="x")), (0, "request", dict(id="x"))]),
    ("fifo", [(2, "put", dict(item="a")), (1, "take", dict(item="a"))]),
    ("fifo", [(0, "put", dict(item="a", extra=True))]),
    ("fifo", [(0.5, "put", dict(item="a"))]),
])
def test_malformed_streams_are_never_sorted_or_repaired(kind, entries):
    with pytest.raises(ValueError):
        run(kind, *entries, end=5, limit_us=10)


def test_lost_events_block_even_an_apparent_violation():
    stream = dict(end_us=20, lost=1, events=[dict(seq=2, us=1, event="take", item="x")])
    assert replay(dict(kind="fifo"), stream)["state"] == "inconclusive"
    with pytest.raises(ValueError, match="sequence"):
        replay(dict(kind="fifo"), dict(stream, lost=0))


def write(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def profile(path, *, pinned=True):
    rule = dict(id="limit", requirement="R1", kind="deadline", limit_us=10, claim="Respond within 10 us.")
    if pinned:
        rule["text_sha256"] = sha256(b"The buffer has a configurable size.").hexdigest()
    return write(path, dict(version=1, project="demo", checks=[rule]))


def documents(tmp_path, *, local=False, run_id=77, attempt=1, name="t.py::TestPower::test_size[1]"):
    path = profile(tmp_path / "profile.json", pinned=not local)
    stream = dict(id="<script>", check="limit", lost=0, end_us=11,
                  events=events((0, "request", dict(id="a")), (11, "response", dict(id="a"))))
    if not local:
        stream.update(run=run_id, attempt=attempt, case=name)
    data = dict(version=1, project="demo", revision="aabb", streams=[stream])
    return path, write(tmp_path / "events.json", data)


def graph(tmp_path, files=None, shards=1):
    g = (pygrap.IndexedKnowledgeGraph(str(tmp_path)) if shards == 1
         else pygrap.ShardedGraph(str(tmp_path), shards))
    return Verification(g, files or corpus())


def test_archive_replay_keeps_direct_pass_and_violation_separate(tmp_path):
    path, trace = documents(tmp_path)
    rules = load_rules(path, archive=True)
    a = review_temporal(rules, verification=graph(tmp_path / "a"), events=trace, run_id=77)
    b = review_temporal(rules, verification=graph(tmp_path / "b", shards=4), events=trace, run_id=77)
    assert a == b and a["summary"] == {"violated": 1}
    stream = a["temporal"][0]["checks"][0]["streams"][0]
    assert stream["matches"][0]["status"] == "passed"
    assert stream["witnesses"][0]["elapsed_us"] == 11
    assert a["event_source"]["sha256"] == sha256(trace.read_bytes()).hexdigest()


@pytest.mark.parametrize("params", [dict(run_id=78), dict(attempt=2), dict(name="t.py::TestPower::test_size[999]"),
                                    dict(name="t.py::TestPower::test_size[2-1-2]")])
def test_wrong_attempt_cached_xfail_or_unknown_case_cannot_support_replay(tmp_path, params):
    path, trace = documents(tmp_path, **params)
    result = review_temporal(load_rules(path, archive=True), verification=graph(tmp_path), events=trace)
    assert result["summary"] == {"inconclusive": 1}


def test_mismatched_and_duplicate_case_links_are_not_joined(tmp_path):
    path, trace = documents(tmp_path)
    rules = load_rules(path, archive=True)
    conflict = corpus()[:3] + [api(77), artifact("artifact/tests/cit/test.xml", "junit_xml",
                                              XML.replace('value="R1"', 'value="R2"'), 77),
                              artifact("log", "ci_job_log", "//tests:cit PASSED\nExecuted 1 out of 1 test", 77)]
    extra = artifact("log", "ci_job_log", "python -m pytest\nt.py::TestPower::test_size[1] PASSED", 77)
    for i, files in enumerate((conflict, corpus() + [extra])):
        data = review_temporal(rules, verification=graph(tmp_path / str(i), files), events=trace)
        assert data["summary"] == {"inconclusive": 1}


def test_stale_requirement_and_wrong_revision(tmp_path):
    path, trace = documents(tmp_path)
    rules = load_rules(path, archive=True)
    files = corpus()
    files[0] = artifact("r.rst", "requirement_source", REQ.replace("configurable", "fixed"))
    v = graph(tmp_path, files)
    assert review_temporal(rules, verification=v, events=trace)["summary"] == {"inconclusive": 1}
    write(trace, dict(json.loads(trace.read_text()), revision="aa"))
    with pytest.raises(ValueError, match="revision"):
        review_temporal(rules, verification=v, events=trace)


def test_source_inspection_distinguishes_prefix_and_length(tmp_path):
    path, _ = documents(tmp_path)
    test = TEST + """
class TestOrder:
    @add_test_properties(partially_verifies=["R1"])
    def test_prefix(self):
        for a,b in zip(sent,received):
            assert a.data == b.data
    @add_test_properties(partially_verifies=["R1"])
    def test_full(self):
        assert len(sent) == n
        assert len(received) == n
        for a,b in zip(sent,received):
            assert a.data == b.data
    @add_test_properties(partially_verifies=["R1"])
    def test_strict(self):
        for a,b in zip(sent,received,strict=True):
            assert a == b
    @add_test_properties(partially_verifies=["R1"])
    def test_delay(self):
        for e in timings:
            elapsed = (end.timestamp - start.timestamp).total_seconds() * 1000
            assert expected_ms <= elapsed
"""
    files = corpus()
    files[2] = artifact("t.py", "test_definition", test)
    report = review_temporal(load_rules(path, archive=True), verification=graph(tmp_path, files))
    assert report["assertion_summary"] == {"paired_order": 2, "prefix_only": 1, "elapsed_lower_bound": 1}
    assert report["summary"] == {"no_capture": 1}


@pytest.mark.parametrize("patch", [dict(limit_us=-1), dict(kind="typo"), dict(extra="x"), dict(limit_us=1.5)])
def test_bad_profiles(tmp_path, patch):
    path = profile(tmp_path / "profile.json", pinned=False)
    data = json.loads(path.read_text())
    data["checks"][0].update(patch)
    with pytest.raises(ValueError):
        load_rules(write(path, data), archive=False)


def test_cli_standalone_without_native_dependencies_and_html(tmp_path):
    path, trace = documents(tmp_path, local=True)
    page = tmp_path / "report.html"
    cmd = [sys.executable, "-I", "-S", str(CLI), str(trace), "--temporal", "--profile", str(path)]
    result = subprocess.run(cmd + ["--json", "--fail-on-violation"], capture_output=True)
    assert result.returncode == 1 and json.loads(result.stdout)["summary"] == {"violated": 1}
    subprocess.run(cmd + ["--html", str(page)], check=True)
    html = page.read_text("utf-8")
    assert "&lt;script&gt;" in html and "<script>" not in html and "11 µs" in html
    for extra in (["--run", "77"], ["--html", str(page)], ["--matrix"], ["--contradictions"], ["--gaps"]):
        assert subprocess.run(cmd + extra, capture_output=True).returncode == 2


def test_cli_archive_fail_closed_on_missing_capture(tmp_path):
    path, trace = documents(tmp_path)
    bundle = archive(tmp_path / "e.zip", corpus())
    cmd = [sys.executable, str(CLI), str(bundle), "--temporal", "--profile", str(path), "--json", "--fail-on-violation"]
    result = subprocess.run(cmd, capture_output=True)
    assert result.returncode == 2 and json.loads(result.stdout)["summary"] == {"no_capture": 1}
    assert subprocess.run(cmd + ["--events", str(trace)], capture_output=True).returncode == 1
    data = json.loads(trace.read_text())
    data["streams"][0]["events"][1]["us"] = 10
    write(trace, data)
    assert subprocess.run(cmd + ["--events", str(trace)], capture_output=True).returncode == 0
