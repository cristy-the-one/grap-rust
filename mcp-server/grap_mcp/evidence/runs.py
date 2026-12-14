"""GitHub Actions evidence. A run can publish a result it never executed."""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime
from pathlib import PurePosixPath

from .bundle import Artifact


@dataclass
class Observation:
    family: str
    case: str
    status: str
    source: dict
    requirements: tuple[str, ...] = ()
    reason: str | None = None
    return_code: int | None = None


@dataclass
class Report:
    run: dict
    cases: list[Observation]


def _junit_cases(root, xml):
    for index, case in enumerate(root.iter("testcase"), 1):
        file = case.get("file")
        if not file:
            continue
        cls = case.get("classname", "").split(".")[-1]
        name = f"{file}::{cls}::{case.attrib['name']}"
        keys = tuple(dict.fromkeys(key.strip() for p in case.findall("./properties/property")
                                   if p.get("name") == "PartiallyVerifies"
                                   for key in p.attrib["value"].split(",") if key.strip()))
        status, reason = "passed", None
        for tag, outcome in (("error", "error"), ("failure", "failed"), ("skipped", "skipped")):
            if (item := case.find(tag)) is not None:
                status, reason = outcome, item.get("message")
                if tag == "skipped" and item.get("type") == "pytest.xfail":
                    status = "xfailed"
                break
        codes = [p.get("value", "") for p in case.findall("./properties/property")
                 if p.get("name") == "return_code"]
        actual = int(codes[0]) if len(codes) == 1 and re.fullmatch(r"-?\d{1,10}", codes[0]) else None
        yield Observation(name.partition("[")[0], name, status,
                          xml.cite(testcase=index), keys, reason, actual)


def _junit(xml, logs, meta, run):
    root = ET.fromstring(xml.data)
    suite = root if root.tag == "testsuite" else root.find("./testsuite")
    if suite is None:
        raise ValueError(f"missing JUnit testsuite in {xml.path}")
    timestamp = suite.get("timestamp")
    older = False
    if timestamp:
        when = datetime.fromisoformat(timestamp)
        older = when.tzinfo is not None and when < datetime.fromisoformat(meta["run_started_at"])
    folder = PurePosixPath(xml.path).parent
    target = None
    # Bazel package paths can contain several directories. Only match the
    # actual target reported for this XML, including the package prefix.
    summary = re.compile(r"(?P<target>//[\w./-]+:[\w.-]+)\s+(?P<cached>\(cached\)\s+)?(?:PASSED|FAILED)\b")
    evidence, states = [], set()
    for log in logs:
        lines = log.text().splitlines()
        for i, line in enumerate(lines):
            if not (match := summary.search(line)):
                continue
            package, name = match["target"][2:].split(":")
            if not str(folder).endswith("/" + package + "/" + name):
                continue
            target = match["target"]
            evidence.append(log.cite(line=i+1))
            if match["cached"]:
                states.add("cached")
            for j in range(i+1, min(i+12, len(lines))):
                if summary.search(lines[j]):
                    break
                if count := re.search(r"\bExecuted ([01]) out of 1 tests?\b", lines[j]):
                    states.add("executed" if count[1] == "1" else "cached")
                    evidence.append(log.cite(line=j+1))
                    break
    if len(states) > 1 or ("executed" in states and older):
        origin = "conflicting"
    elif states:
        origin = states.pop()
    else:
        origin = "predates_run" if older else "unknown"
    info = dict(run, format="junit", origin=origin, timestamp=timestamp,
                target=target, artifact=xml.cite(), evidence=evidence)
    return Report(info, list(_junit_cases(root, xml)))


_ANSI = re.compile(r"\x1b\[[\d;]*m")
_RESULT = re.compile(
    r"^(?:\S+Z\s+)?(?P<case>\S+\.py::\w+::\w+(?:\[.*?\])?)\s+"
    r"(?P<status>PASSED|FAILED|SKIPPED|XFAIL(?:ED)?|XPASS(?:ED)?|ERROR)\b"
)


def _console(log, run):
    cases, command = [], None
    for i, raw in enumerate(log.text().splitlines(), 1):
        line = _ANSI.sub("", raw)
        if re.match(r"^(?:\S+Z\s+)?python(?:3)? -m pytest(?:\s|$)", line):
            command = log.cite(line=i)
        elif command and (m := _RESULT.match(line)):
            name = m["case"]
            status = {"XFAIL": "xfailed", "XPASS": "xpassed"}.get(m["status"], m["status"].lower())
            cases.append(Observation(name.partition("[")[0], name, status, log.cite(line=i)))
    if cases:
        return Report(dict(run, format="pytest", origin="executed", evidence=[command]), cases)
    return None


def reports(files: list[Artifact]) -> list[Report]:
    """Group by run and attempt, validating the independent run metadata."""
    result = []
    remaining = {a.path for a in files if a.kind in {"junit_xml", "ci_job_log"}}
    for api in files:
        if api.kind != "ci_api_metadata" or not api.path.endswith("/api/run.json"):
            continue
        meta = json.loads(api.data)
        prefix = f"_ci/actions-run-{meta['id']}/attempt-{meta['run_attempt']}/"
        if (api.path != prefix + "api/run.json" or meta["head_sha"] != api.revision
                or api.run_id != meta["id"]):
            raise ValueError(f"run metadata mismatch for {api.path}")
        run = dict(id=meta["id"], attempt=meta["run_attempt"], event=meta["event"],
                   started=meta["run_started_at"], url=meta.get("html_url"), metadata=api.cite())
        members = [a for a in files if a.path.startswith(prefix) and a.path in remaining]
        for member in members:
            if member.run_id != meta["id"]:
                raise ValueError(f"run ID mismatch for {member.path}")
            remaining.remove(member.path)
        logs = [a for a in members if a.kind == "ci_job_log"]
        for member in members:
            if member.kind == "junit_xml":
                result.append(_junit(member, logs, meta, run))
        for log in logs:
            if report := _console(log, run):
                result.append(report)
    if remaining:
        raise ValueError(f"missing run metadata for {min(remaining)}")
    return sorted(result, key=lambda report: (report.run["id"], report.run["attempt"]))
