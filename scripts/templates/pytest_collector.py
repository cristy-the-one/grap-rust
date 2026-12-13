"""Generated Grap collector for the selected, hash-pinned pytest methods."""

from collections import Counter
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
    kinds = {kind for target in PLAN["targets"].values() for kind in target["checks"].values()}
    if "sleep" in kinds and os.getenv("GRAP_SLEEP_LOGS") != "complete-monotonic":
        raise pytest.UsageError("Confirm complete sleep logs and a monotonic timestamp source before capture")
    if kinds - {"sleep"} and os.getenv("GRAP_WORKER_LOGS") != "complete-ordered":
        raise pytest.UsageError("Confirm complete logs with stable thread IDs and per-worker order")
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


def _progress(fixtures):
    sleeping = [task["id"] for task in fixtures["non_blocking_sleep_tasks"]]
    regular = list(fixtures["non_sleep_tasks"])
    ids = sleeping + regular
    if (not sleeping or not regular or any(type(t) is not str or not t.strip() for t in ids)
            or len(set(ids)) != len(ids)):
        raise ValueError("need distinct sleeping and regular task IDs")
    pending = {(task, action) for task in sleeping for action in ("begin", "end")}
    pending.update((task, "run") for task in regular)
    roles = {"begin": "sleep", "end": "wake", "run": "run"}
    for entry in fixtures["logs_info_level"]:
        task = entry.id
        if task in sleeping:
            action = entry.location
        elif task in regular:
            action = "run"
        else:
            continue
        if (task, action) not in pending:
            raise ValueError("duplicate or unknown task marker")
        pending.remove((task, action))
        yield entry.thread_id, dict(task=task, event=roles[action])
    if pending:
        raise ValueError("incomplete worker activity log")


def _fifo(fixtures):
    roles = {"send_task": "put", "receive_task": "take"}
    for entry in fixtures["logs_info_level"]:
        if entry.id not in roles:
            continue
        value = getattr(entry, "data", None)
        if getattr(entry, "error", None):
            if value is not None:
                raise ValueError("ambiguous channel result")
            continue
        if type(value) is not int:
            raise ValueError("expected an integer channel payload")
        yield entry.thread_id, dict(task=entry.id, event=roles[entry.id], item=str(value))


def _streams(kind, fixtures):
    if kind == "sleep":
        for elapsed, events in _samples(fixtures):
            yield dict(end_us=elapsed, events=events)
        return
    # Project actual entries onto each worker. Pairing equal values or
    # comparing global timestamps would invent synchronization edges.
    sequences, events = Counter(), []
    project = {"fifo": _fifo, "progress": _progress}[kind]
    worker_type = None
    for worker, event in project(fixtures):
        worker_type = worker_type or type(worker)
        if worker_type not in (str, int) or type(worker) is not worker_type or not str(worker).strip():
            raise ValueError("inconsistent or missing worker identity")
        sequences[worker] += 1
        events.append(dict(event, worker=str(worker), seq=sequences[worker]))
    if not events:
        raise ValueError("no worker events")
    yield dict(ordering="causal", events=events)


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
            for check, kind in target["checks"].items():
                for stream in _streams(kind, item.funcargs):
                    self.streams.append(dict(stream, id=f"{kind}-{len(self.streams) + 1}", check=check,
                                             run=self.run, attempt=self.attempt, case=case, lost=0))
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
