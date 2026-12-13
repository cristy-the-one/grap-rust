"""Generated Grap collector for the selected, hash-pinned pytest methods."""

from hashlib import sha256
import json
import os
from pathlib import Path

import pytest

PLAN = {}  # GRAP_METADATA


def _positive(name):
    value = os.getenv(name, "")
    if not value.isascii() or not value.isdecimal() or not 0 < int(value) < 2**63:
        raise pytest.UsageError(f"Expected a positive {name}")
    return int(value)


def pytest_configure(config):
    if os.getenv("GITHUB_SHA") != PLAN["revision"]:
        raise pytest.UsageError("Grap requires the exact source revision")
    if os.getenv("GRAP_SLEEP_LOGS") != "complete-monotonic":
        raise pytest.UsageError("Confirm complete sleep logs and a monotonic timestamp source before capture")
    if not os.getenv("GRAP_TRACE") or hasattr(config, "workerinput") or getattr(config.option, "numprocesses", None):
        raise pytest.UsageError("Use one pytest process and set GRAP_TRACE to a new file")
    run, attempt = _positive("GITHUB_RUN_ID"), _positive("GITHUB_RUN_ATTEMPT")
    if [run, attempt] in PLAN["prior_attempts"]:
        raise pytest.UsageError("Cannot attribute a new capture to an archived attempt")
    config.pluginmanager.register(_Collector(run, attempt, Path(os.environ["GRAP_TRACE"]).resolve()))


def _samples(fixtures):
    tasks = fixtures["non_blocking_sleep_tasks"]
    if not tasks:
        raise ValueError("no tasks")
    pending = {}
    for task in tasks:
        key, delay = task["id"], task["delay_ms"]
        if not isinstance(key, str) or not key.strip() or key in pending:
            raise ValueError("missing or duplicate task id")
        if type(delay) is not int or not 0 <= delay * 1000 < 2**63:
            raise ValueError("invalid requested duration")
        if "sleep_duration_ms" in fixtures and delay != fixtures["sleep_duration_ms"]:
            raise ValueError("sleep duration differs from task configuration")
        pending[key] = (delay * 1000, [])
    # Keep the order supplied by the log. Each task has its own clock origin.
    for entry in fixtures["logs_info_level"]:
        if entry.id in pending:
            pending[entry.id][1].append(entry)
    for task, (duration, entries) in pending.items():
        if [entry.location for entry in entries] != ["begin", "end"]:
            raise ValueError(f"{task} needs exactly one ordered begin/end pair")
        delta = entries[1].timestamp - entries[0].timestamp
        elapsed = (delta.days * 86400 + delta.seconds) * 1_000_000 + delta.microseconds
        if type(elapsed) is not int or not 0 <= elapsed < 2**63:
            raise ValueError(f"{task} invalid or reversed clock")
        yield elapsed, [dict(seq=1, us=0, event="sleep", task=task, duration_us=duration),
                        dict(seq=2, us=elapsed, event="wake", task=task)]


class _Collector:
    def __init__(self, run, attempt, path):
        self.run, self.attempt, self.path = run, attempt, path
        self.streams = []
        self.seen = set()
        self.errors = []

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_makereport(self, item, call):
        report = (yield).get_result()
        case = item.nodeid
        target = PLAN["targets"].get(case.partition("[")[0])
        if not target or report.when != "call" or report.skipped:
            return
        try:
            if case in self.seen:
                raise ValueError("duplicate case")
            self.seen.add(case)
            if sha256(item.path.read_bytes()).hexdigest() != target["sha256"]:
                raise ValueError("test file changed since probe generation")
            for elapsed, events in _samples(item.funcargs):
                for check in target["checks"]:
                    self.streams.append(dict(id=f"sleep-{len(self.streams) + 1}", check=check,
                                             run=self.run, attempt=self.attempt, case=case, lost=0,
                                             end_us=elapsed, events=events))
        except (OSError, KeyError, TypeError, AttributeError, ValueError, OverflowError) as exc:
            self.errors.append(f"{case} {exc}")

    def pytest_sessionfinish(self, session, exitstatus):
        if self.errors or not self.streams:
            pytest.exit("Grap capture refused. " + (self.errors[0] if self.errors else "No matching cases."),
                        returncode=4)
        doc = dict(version=1, project=PLAN["project"], revision=PLAN["revision"], streams=self.streams)
        try:
            with self.path.open("x", encoding="utf-8") as file:
                json.dump(doc, file, separators=(",", ":"))
        except OSError as exc:
            pytest.exit(f"Grap capture failed. {exc}", returncode=4)
