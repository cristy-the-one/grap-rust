"""Connect source-only discovery to optional, independently traced observations."""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from pathlib import Path

from grap_mcp.readers.reqif import read_reqif

from .bundle import Artifact
from .definitions import requirements
from .discovery import derive


def standalone(path: Path):
    """Read a local document. Plain text uses one requirement per paragraph."""
    suffix = path.suffix.lower()
    records = {}
    if suffix == ".reqif":
        for item in read_reqif(path):
            if item.kind_hint != "requirement":
                continue
            if item.item_id in records:
                raise ValueError(f"duplicate ReqIF identifier {item.item_id}")
            records[item.item_id] = dict(
                id=item.item_id, title=item.attributes.get("native_id") or item.item_id, text=item.text,
                source=dict(path=path.name, sha256=item.sha256, item=item.item_id))
    else:
        data = path.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        if suffix == ".rst":
            records = requirements([Artifact(path.stem, digest, "requirement_source", path.name,
                                              digest, None, None, data)])
        elif suffix == ".txt":
            body = data.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
            line = 1
            for paragraph in re.split(r"(\n(?:[ \t]*\n)+)", body):
                if paragraph.strip():
                    first = line + paragraph[:len(paragraph) - len(paragraph.lstrip())].count("\n")
                    text = " ".join(paragraph.split())
                    match = re.match(r"\[([\w.-]+)\]\s+(.+)", text)
                    key, text = match.groups() if match else (f"{path.stem}-{first}", text)
                    if key in records:
                        raise ValueError(f"duplicate paragraph identifier {key}")
                    records[key] = dict(id=key, title=key, text=text,
                                        source=dict(path=path.name, sha256=digest, line=first))
                line += paragraph.count("\n")
        else:
            raise ValueError("expected .reqif, .txt, .rst or an evidence ZIP")
    return records


def _tokens(text):
    return {word.removesuffix("s") for word in re.findall("[a-z0-9]+", text.lower())}


def _match_fixture(req, families, boundary):
    """Only one unitless, integral constraint and a single compatible input."""
    if boundary["unit"] or boundary["step"] != "1":
        return None, "A unit or decimal scale needs an explicit conversion."
    fixtures = {p["fixture"] for d in families for p in d.parameters.values()}
    if not fixtures:
        return None, "No linked integer fixture was decoded."
    if len(fixtures) != 1:
        return None, "Multiple fixture names could describe this input."
    fixture = next(iter(fixtures))
    if not _tokens(fixture) or not _tokens(fixture) <= _tokens(req["title"] + " " + req["text"]):
        return None, "The fixture name does not match words in the requirement."
    return fixture, "One decoded fixture name matches the requirement. Confirm the association."


def _observations(trace, fixture, value):
    """Compare configured values, never pytest ids or unrelated JUnit links."""
    rows = []
    for report in trace["reports"]:
        matched = [c for c in report["cases"] if c["input"] and c["input"]["fixture"] == fixture
                   and str(c["input"]["value"]) == value and c["link"] in ("definition", "definition+junit")]
        if not matched:
            continue
        rows.append(dict(run=report["id"], attempt=report["attempt"], origin=report["origin"], url=report["url"],
                         counts=dict(Counter(c["status"] for c in matched)),
                         example=matched[0]["case"], source=matched[0]["source"]))
    return rows


def _enrich(candidate, req, verification, trace, multiple):
    boundary = candidate["boundary"]
    if trace is None:
        fixture, reason = None, "Source only. No test definitions supplied."
    elif multiple:
        fixture, reason = None, "Multiple numeric rules require an explicit input mapping."
    else:
        families = [verification.test_families[d["family"]] for d in trace["definitions"]]
        fixture, reason = _match_fixture(req, families, boundary)
    boundary.update(fixture=fixture, rationale=reason)
    for probe in boundary["probes"]:
        probe["state"] = "unmapped"
    if fixture:
        for probe in boundary["probes"]:
            value = probe["value"]
            sites = [dict(family=d.family, source=d.source, fixture_line=p["line"], parameter=p["parameter"])
                     for d in families for p in d.parameters.values()
                     if p["fixture"] == fixture and str(p["value"]) == value]
            obs = _observations(trace, fixture, value)
            state = "not_observed" if sites else "missing_from_fixture"
            if obs:
                state = "report_only"
                if any(r["origin"] == "executed" and set(r["counts"]) & {"passed", "failed", "xpassed"}
                       for r in obs):
                    state = "observed"
            probe.update(state=state, definitions=sites, observations=obs)
    unit = " " + boundary["unit"] if boundary["unit"] else ""
    values = ", ".join(p["value"] for p in boundary["probes"])
    if boundary["kind"] == "power_or_lower_bound":
        purpose = "Isolate the minimum with a smaller power of two and the power constraint with a larger non-power."
    elif boundary["kind"] == "range":
        purpose = "Compare both endpoints with their nearest neighbours. Confirm that the range includes its endpoints."
    elif boundary["expression"].lower().startswith(("within ", "no later than ")):
        purpose = "Timestamp the trigger and response. Check the deadline and confirm the clock resolution."
    else:
        purpose = "Compare the response at equality with the responses on either side."
    candidate["proposal"] = f"Try {values}{unit}. {purpose}"
    missing = [p["value"] for p in boundary["probes"] if p.get("state") == "missing_from_fixture"]
    if missing:
        candidate["proposal"] += f" Consider adding {', '.join(missing)} to the tests for {fixture}."
    candidate["state"] = "suggested_input" if missing else "boundary"


def discover(records, *, project, revision, verification=None, requirement=None, run_id=None):
    if not records:
        raise ValueError("no requirements found for discovery")
    if requirement is not None and requirement not in records:
        raise ValueError(f"unknown requirement {requirement}")
    if run_id is not None and (verification is None or not any(
            r["id"] == run_id for r in verification.runs.values())):
        raise ValueError(f"unknown run {run_id} at {revision}")
    if verification is not None and (verification.project != project or verification.revision != revision):
        raise ValueError("discovery and evidence must use the same project and revision")
    rows = []
    for key in ([requirement] if requirement is not None else records):
        req = records[key]
        checks = derive(req["text"])
        count = sum(c["kind"] == "boundary" for c in checks)
        trace = None
        if verification is not None:
            if req != verification.requirements.get(key):
                raise ValueError(f"requirement mismatch for {key}")
            if count:
                trace = verification.trace(key, run_id=run_id)
        for check in checks:
            if check["kind"] == "boundary":
                _enrich(check, req, verification, trace, count > 1)
            else:
                check["state"] = "review" if "review" in check else "candidate"
        rows.append(dict(id=key, title=req["title"], source=req["source"], text=req["text"],
                         text_sha256=hashlib.sha256(req["text"].encode("utf-8")).hexdigest(),
                         checks=checks))
    summary = Counter(c["state"] for row in rows for c in row["checks"])
    probes = [p for row in rows for c in row["checks"] for p in c.get("boundary", {}).get("probes", [])]
    return dict(project=project, revision=revision, run_id=run_id, discovery=rows,
                evidence_scope="archive" if verification else "document", summary=dict(summary),
                probe_summary=dict(Counter(p["state"] for p in probes)))


def _draft_check(candidate):
    check = {k: candidate[k] for k in ("id", "claim", "proposal", "review") if k in candidate}
    guard = candidate.get("guard")
    if candidate["kind"] == "clause" and guard and "scenarios" in guard and "proposal" in check:
        check["proposal"] += " Vary " + ", ".join(guard["terms"]) + " in that order."
        for scenario in guard["scenarios"]:
            vector = ", ".join(str(value) for value in scenario["values"])
            action = "Check" if scenario["triggers"] else "Control"
            check["proposal"] += f" {action} ({vector})."
    return check


def draft_plan(data):
    """Only proposal/review records cross into assessment. No automatic passes."""
    return dict(version=1, project=data["project"], files={}, requirements={
        row["id"]: dict(text_sha256=row["text_sha256"], checks=[_draft_check(c) for c in row["checks"]])
        for row in data["discovery"]
    })
