"""Run a generated collector in a synthetic CI job and verify the resulting graph join."""

from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from grap_mcp.evidence.instrumentation import generate
from tests.test_evidence import api, archive, artifact


TEMPLATES = Path(__file__).parents[2] / "scripts" / "templates"
TEST = '''
from datetime import datetime, timedelta
from types import SimpleNamespace
import pytest
import os


def add_test_properties(**kwargs):
    return lambda fn: fn


class Logs(list):
    def get_logs(self, field, value):
        return [entry for entry in self if getattr(entry, field) == value]


class TestDelay:
    @pytest.fixture
    def non_blocking_sleep_tasks(self):
        return [{"id": t, "delay_ms": 10} for t in ("a", "b")]

    @pytest.fixture
    def logs_info_level(self):
        start = datetime(2026, 1, 1)
        def entry(task, location, us):
            return SimpleNamespace(id=task, location=location, timestamp=start + timedelta(microseconds=us))
        mode = os.getenv("SYNTHETIC")
        events = Logs([entry("a", "begin", 0), entry("b", "begin", 1),
                       entry("b", "end", 10001), entry("a", "end", 9999 if mode == "early" else 10000)])
        if mode == "missing":
            events.pop()
        if mode == "reversed":
            events.reverse()
        return events

    @add_test_properties(partially_verifies=["T1"])
    def test_sleep(self, non_blocking_sleep_tasks, logs_info_level):
        for task in non_blocking_sleep_tasks:
            a, b = logs_info_level.get_logs(field="id", value=task["id"])
            elapsed_ms = (b.timestamp - a.timestamp).total_seconds() * 1000
            expected_ms = task["delay_ms"]
            assert elapsed_ms >= expected_ms
'''


def job(run, status):
    log = f"python -m pytest\ntest_delay.py::TestDelay::test_sleep {status}"
    return [api(run), artifact("job.log", "ci_job_log", log, run)]


def prepare(tmp_path, text="Respect the delay.", source=TEST):
    profile = tmp_path / "profile.json"
    rules = [dict(id="delay", requirement="T1", kind="sleep", claim="Respect delay.",
                  text_sha256=sha256(b"Respect the delay.").hexdigest())]
    profile.write_text(json.dumps(dict(version=1, project="demo", checks=rules)))
    files = [artifact("req.rst", "requirement_source", f".. comp_req:: Delay\n   :id: T1\n\n   {text}"),
             artifact("test_delay.py", "test_definition", source),
             artifact("s.rs", "implementation_source", "// req-Id: T1\nfn delay() {}"),
             *job(77, "PASSED")]
    data = archive(tmp_path / "old.zip", files)
    plan, output = generate(data, profile, TEMPLATES, run_id=77)
    assert (plan, output) == generate(data, profile, TEMPLATES, run_id=77, shards=4)
    for name, content in output.items():
        (tmp_path / name).write_bytes(content)
    return plan, files, profile


def collect(tmp_path, mode, source=TEST, **settings):
    env = dict(os.environ, GITHUB_SHA="aabb", GITHUB_RUN_ID="88", GITHUB_RUN_ATTEMPT="1",
               GRAP_TRACE=str(tmp_path / "capture.json"), GRAP_SLEEP_LOGS="complete-monotonic",
               SYNTHETIC=mode, PYTEST_DISABLE_PLUGIN_AUTOLOAD="1")
    env.update(settings)
    (tmp_path / "test_delay.py").write_bytes((source + ("\n# edit" if mode == "changed" else "")).encode())
    return subprocess.run([sys.executable, "-m", "pytest", "-p", "grap_probe", "test_delay.py", "-q"],
                          cwd=tmp_path, env=env, capture_output=True, text=True)


@pytest.mark.parametrize("mode,status,expected", [("normal", "PASSED", "observed"), ("early", "FAILED", "violated")])
def test_collector_through_graph_and_replay(tmp_path, mode, status, expected):
    plan, files, profile = prepare(tmp_path)
    check, = plan["checks"]
    assert check["sites"][0]["counts"] == {"passed": 1}
    assert check["anchors"][0]["function"] == "delay"
    result = collect(tmp_path, mode)
    assert result.returncode == int(mode == "early"), result.stdout + result.stderr
    trace = tmp_path / "capture.json"
    data = json.loads(trace.read_bytes())
    a, b = data["streams"]
    assert a["case"] == "test_delay.py::TestDelay::test_sleep" and a["run"] == 88
    assert a["end_us"] == (9999 if mode == "early" else 10000)
    assert b["end_us"] == 10000 and b["events"][0]["duration_us"] == 10000
    old, _ = generate(tmp_path / "old.zip", profile, TEMPLATES, events=trace)
    assert old["checks"][0]["state"] == "inconclusive"
    new = archive(tmp_path / "new.zip", files + job(88, status))
    follow, output = generate(new, profile, TEMPLATES, events=trace, run_id=88)
    assert follow["checks"][0]["state"] == expected and not output
    assert collect(tmp_path, mode).returncode == 4  # Existing trace is never overwritten.


@pytest.mark.parametrize("mode,settings", [
    ("normal", {"GITHUB_SHA": "bbcc"}), ("normal", {"GITHUB_RUN_ID": "77"}),
    ("normal", {"GRAP_SLEEP_LOGS": ""}), ("missing", {}), ("reversed", {}), ("changed", {}),
])
def test_collector_rejects_bad_attribution_and_partial_logs(tmp_path, mode, settings):
    prepare(tmp_path)
    result = collect(tmp_path, mode, **settings)
    assert result.returncode == 4, result.stdout + result.stderr
    assert not (tmp_path / "capture.json").exists()


def test_stale_rule_and_incompatible_fixture_are_not_instrumented(tmp_path):
    stale, _, _ = prepare(tmp_path, text="Changed.")
    assert stale["summary"] == {"blocked": 1} and not stale["outputs"]
    unmatched, _, _ = prepare(tmp_path, source=TEST.replace("logs_info_level", "other"))
    assert unmatched["summary"] == {"review": 1} and not unmatched["outputs"]


WORKERS = '''
import os
from types import SimpleNamespace
import pytest

def add_test_properties(**kwargs):
    return lambda fn: fn

class Logs(list):
    def get_logs(self, field, value=None, pattern=None):
        if pattern:
            return Logs(e for e in self if e.id.startswith(pattern[:-1]))
        return Logs(e for e in self if getattr(e, field, None) == value or value is None)

class TestWorkers:
    @pytest.fixture
    def non_blocking_sleep_tasks(self):
        return [{"id": "non_blocking_sleep_1"}]

    @pytest.fixture
    def non_sleep_tasks(self):
        return ["non_sleep_1"]

    @pytest.fixture
    def test_config(self):
        return {}

    @pytest.fixture
    def logs_info_level(self):
        mode = os.getenv("SYNTHETIC")
        worker = None if mode == "invalid" else 7
        yield Logs([
            SimpleNamespace(id="non_blocking_sleep_1", location="begin", thread_id=worker),
            SimpleNamespace(id="non_sleep_1", thread_id=worker),
            SimpleNamespace(id="non_blocking_sleep_1", location="end", thread_id=worker),
            SimpleNamespace(id="send_task", data=0, thread_id=7),
            SimpleNamespace(id="send_task", data=1, thread_id=7),
            SimpleNamespace(id="receive_task", data=int(mode == "fault"), thread_id=8),
            SimpleNamespace(id="receive_task", data=1, thread_id=8),
        ])

    @add_test_properties(partially_verifies=["T1"])
    def test_coworker(self, non_blocking_sleep_tasks, non_sleep_tasks, logs_info_level):
        assert len(logs_info_level.get_logs(field="id", pattern="non_blocking_sleep*")) == 2
        assert len(logs_info_level.get_logs(field="id", pattern="non_sleep*")) == 1

    @add_test_properties(partially_verifies=["T1"])
    def test_delivery(self, test_config, logs_info_level):
        sent = logs_info_level.get_logs("id", value="send_task").get_logs("data")
        received = logs_info_level.get_logs("id", value="receive_task").get_logs("data")
        for a, b in zip(sent, received):
            assert a.data == b.data
'''


@pytest.mark.parametrize("mode,channel", [("fault", "violated"), ("normal", "inconclusive"),
                                           ("invalid", None), ("unconfirmed", None)])
def test_worker_collectors_and_case_attribution(tmp_path, mode, channel):
    rules = [dict(id=kind, kind=kind, requirement="T1", ordering="causal", claim="check",
                  text_sha256=sha256(b"Tasks.").hexdigest()) for kind in ("progress", "fifo", "ownership")]
    profile = tmp_path / "workers.json"
    profile.write_text(json.dumps(dict(version=1, project="demo", checks=rules)))
    files = [artifact("req.rst", "requirement_source", ".. comp_req:: Activity\n   :id: T1\n\n   Tasks."),
             artifact("test_delay.py", "test_definition", WORKERS)]
    data = archive(tmp_path / "source.zip", files)
    plan, output = generate(data, profile, TEMPLATES)
    assert plan["summary"] == {"instrument": 2, "review": 1}
    (tmp_path / "grap_probe.py").write_bytes(output["grap_probe.py"])
    result = collect(tmp_path, mode, source=WORKERS, GRAP_SLEEP_LOGS="",
                     GRAP_WORKER_LOGS="complete-ordered" if mode != "unconfirmed" else "")
    trace = tmp_path / "capture.json"
    if not channel:
        assert result.returncode == 4 and not trace.exists()
        return
    assert result.returncode == int(mode == "fault"), result.stdout + result.stderr
    streams = json.loads(trace.read_bytes())["streams"]
    assert len(streams) == 2
    fifo = next(s for s in streams if s["check"] == "fifo")
    assert [(e["worker"], e["seq"]) for e in fifo["events"]] == [("7", 1), ("7", 2), ("8", 1), ("8", 2)]
    status = "FAILED" if mode == "fault" else "PASSED"
    log = ("python -m pytest\ntest_delay.py::TestWorkers::test_coworker PASSED\n"
           f"test_delay.py::TestWorkers::test_delivery {status}")
    new = archive(tmp_path / "new.zip", files + [api(88), artifact("job.log", "ci_job_log", log, 88)])
    follow, _ = generate(new, profile, TEMPLATES, events=trace, run_id=88)
    assert [c["state"] for c in follow["checks"]] == ["observed", channel, "no_capture"]
    fifo["attempt"] = 2
    trace.write_text(json.dumps(dict(version=1, project="demo", revision="aabb", streams=[fifo])))
    wrong, _ = generate(new, profile, TEMPLATES, events=trace, run_id=88)
    assert wrong["checks"][1]["state"] == "inconclusive"
    assert "linked case" in wrong["checks"][1]["finding"]
