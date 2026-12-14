"""Bind replay to a separate rule profile and, optionally, one graph revision."""

from __future__ import annotations

from collections import Counter, defaultdict
from hashlib import sha256
import json
import re

from .temporal import SCHEMAS, replay, schema_for, unsigned
from .temporal_source import causal_sites, inspect_assertions


def _unique(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError(f"duplicate JSON key {key}")
        result[key] = value
    return result


def _fields(row, names):
    if not isinstance(row, dict) or set(row) != set(names.split()):
        raise ValueError(f"expected exactly these fields: {names}")


def _text(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("expected non-empty text")
    return value


def _document(path, contents):
    raw = path.read_bytes()
    doc = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique)
    _fields(doc, "version project " + contents)
    if type(doc["version"]) is not int or doc["version"] != 1:
        raise ValueError("expected temporal format version 1")
    _text(doc["project"])
    return doc, dict(path=path.name, sha256=sha256(raw).hexdigest())


def load_rules(path, *, archive):
    doc, source = _document(path, "checks")
    if not isinstance(doc["checks"], list) or not doc["checks"]:
        raise ValueError("expected a non-empty list of temporal checks")
    checks = {}
    for check in doc["checks"]:
        if not isinstance(check, dict) or _text(check.get("kind")) not in SCHEMAS:
            raise ValueError("unknown temporal monitor")
        fields = "id requirement kind claim"
        if "ordering" in check:
            schema_for(check)
            fields += " ordering"
        if archive:
            fields += " text_sha256"
            if not re.fullmatch("[0-9a-f]{64}", _text(check.get("text_sha256"))):
                raise ValueError("archive checks must pin the requirement text")
        if check["kind"] in ("deadline", "silence"):
            fields += " limit_us"
            if not unsigned(check.get("limit_us")) or check["kind"] == "silence" and not check["limit_us"]:
                raise ValueError("expected an unsigned integer limit_us, positive for a silence timeout")
        if check["kind"] == "silence" and "after_disarm" in check:
            fields += " after_disarm"
            if check["after_disarm"] != "off":
                raise ValueError("after_disarm must be 'off' or omitted")
        _fields(check, fields)
        key = _text(check["id"])
        _text(check["requirement"])
        _text(check["claim"])
        if key in checks:
            raise ValueError(f"duplicate temporal check {key}")
        checks[key] = check
    return dict(project=doc["project"], source=source, checks=checks)


def _read_events(path, rules, verification):
    doc, source = _document(path, "revision streams")
    if (doc["project"] != rules["project"]
            or verification is not None and doc["revision"] != verification.revision):
        raise ValueError("event project or full revision does not match the analysis")
    if not isinstance(doc["streams"], list) or not doc["streams"]:
        raise ValueError("expected a non-empty list of event streams")
    streams, ids = defaultdict(list), set()
    for stream in doc["streams"]:
        if not isinstance(stream, dict) or _text(stream.get("check")) not in rules["checks"]:
            raise ValueError("unknown check in capture")
        is_causal = rules["checks"][stream["check"]].get("ordering") == "causal"
        fields = "id check lost events " + ("ordering" if is_causal else "end_us")
        if verification:
            fields += " run attempt case"
        _fields(stream, fields)
        if is_causal and stream["ordering"] != "causal":
            raise ValueError("expected a causal stream")
        if not is_causal and not unsigned(stream["end_us"]):
            raise ValueError("invalid end_us")
        if not unsigned(stream["lost"]) or not isinstance(stream["events"], list):
            raise ValueError("expected an event list and lost count")
        if verification:
            _text(stream["case"])
            for key in ("run", "attempt"):
                if not unsigned(stream[key]) or stream[key] == 0:
                    raise ValueError(f"invalid {key} in capture")
        ident = _text(stream["id"])
        if ident in ids:
            raise ValueError(f"duplicate stream {ident}")
        ids.add(ident)
        streams[stream["check"]].append(stream)
    return _text(doc["revision"]), streams, source


def _case_index(trace):
    index = defaultdict(list)
    for report in trace["reports"]:
        for case in report["cases"]:
            index[report["id"], report["attempt"], case["case"]].append(
                dict(origin=report["origin"], status=case["status"], source=case["source"],
                     link=case["link"], url=report["url"]))
    return index


def _evaluate(rule, stream, index):
    info = {k: v for k, v in stream.items() if k != "events"}
    if index is not None:
        matches = index[stream["run"], stream["attempt"], stream["case"]]
        info["matches"] = matches
        if len(matches) != 1:
            return dict(info, state="inconclusive", reason="Need exactly one linked case in the selected attempt.")
        case = matches[0]
        if (case["origin"] != "executed" or case["status"] not in ("passed", "failed")
                or case["link"] not in ("definition", "definition+junit")):
            return dict(info, state="inconclusive", reason="The run does not establish a directly executed, linked case.")
    try:
        result = replay(rule, stream)
        return dict(info, event_count=len(stream["events"]),
                    event_counts=dict(Counter(e["event"] for e in stream["events"])), **result)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"stream {stream['id']}: {exc}") from exc


def _verdict(streams):
    if not streams:
        return "no_capture"
    states = {s["state"] for s in streams}
    return next(s for s in ("violated", "inconclusive", "not_exercised", "observed") if s in states)


def review_temporal(rules, *, verification=None, events=None, requirement=None, run_id=None,
                    local_revision=None):
    if verification is not None:
        if local_revision is not None:
            raise ValueError("archive replay uses the verified revision")
        if rules["project"] != verification.project:
            raise ValueError("profile and archive projects differ")
        if run_id is not None and not any(r["id"] == run_id for r in verification.runs.values()):
            raise ValueError(f"unknown run {run_id} at {verification.revision}")
    elif (events is None and local_revision is None) or run_id is not None:
        raise ValueError("local replay requires events and does not accept a CI run filter")
    if events:
        revision, captures, source = _read_events(events, rules, verification)
        if local_revision is not None and revision != local_revision:
            raise ValueError("capture revision does not match the Rust source SHA-256")
    else:
        revision = verification.revision if verification is not None else _text(local_revision)
        captures, source = {}, None
    grouped = defaultdict(list)
    for rule in rules["checks"].values():
        if requirement is None or rule["requirement"] == requirement:
            grouped[rule["requirement"]].append(rule)
    if not grouped:
        raise ValueError(f"no temporal check for {requirement}")
    rows, functions = [], {}
    for key, checks in grouped.items():
        row = dict(id=key, title=key, checks=[], assertions=[])
        index = error = digest = None
        if verification is not None:
            req = verification.requirements.get(key)
            if req is None:
                error = "Requirement missing from this revision."
            else:
                row.update(title=req["title"], text=req["text"], source=req["source"])
                digest = sha256(req["text"].encode("utf-8")).hexdigest()
                row["text_sha256"] = digest
                trace = verification.trace(key, run_id=run_id)
                row["implementation_references"] = trace["implementation_references"]
                index = _case_index(trace)
                row["assertions"] = inspect_assertions(trace, verification.artifacts, functions)
                if any(c.get("ordering") == "causal" for c in checks):
                    row["causal_sites"] = list(causal_sites(trace, verification.artifacts, functions))
                row["linked_tests"] = len(trace["definitions"])
                row["origins"] = dict(Counter(case["origin"] for cases in index.values() for case in cases))
        for rule in checks:
            schema = schema_for(rule)
            check = dict(rule, schema={name: {k: t.__name__ for k, t in fields.items()}
                                      for name, fields in schema.items()}, streams=[])
            if error or verification is not None and rule["text_sha256"] != digest:
                check.update(state="inconclusive", reason=error or "Requirement text changed. Review the rule.")
            else:
                check["streams"] = [_evaluate(rule, s, index) for s in captures.get(rule["id"], [])
                                    if run_id is None or s["run"] == run_id]
                check["state"] = _verdict(check["streams"])
            row["checks"].append(check)
        rows.append(row)
    summary = Counter(c["state"] for row in rows for c in row["checks"])
    return dict(project=rules["project"], revision=revision, profile=rules["source"], event_source=source,
                scope="archive" if verification else "local", run_id=run_id, temporal=rows,
                summary=dict(summary), assertion_summary=dict(Counter(
                    a["kind"] for row in rows for a in row["assertions"])))
