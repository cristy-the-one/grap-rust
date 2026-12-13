"""Offline reviews for assessment and discovery. No scripts, remote assets or raw logs."""

from __future__ import annotations

from html import escape
from urllib.parse import urlsplit


_STYLE = """
*{box-sizing:border-box}
body{margin:0;background:#f4f6f7;color:#1a2934;font:15px/1.5 system-ui,sans-serif}
main{width:min(1050px,94%);margin:38px auto 70px}
header{background:#112e40;color:#fff;padding:28px 32px;border-radius:12px}
h1{font-size:clamp(25px,4vw,36px);line-height:1.16;margin:9px 0}
header p{color:#cae2ee;margin:8px 0 0}
.kicker{font-size:12px;font-weight:700;letter-spacing:1.7px;text-transform:uppercase;color:#7de3ca}
.stats{display:flex;gap:12px;flex-wrap:wrap;margin:15px 0}
.stats div{background:white;border:1px solid #dfe6ea;flex:1 0 155px;border-radius:10px;padding:13px 18px}
.stats strong{display:block;color:#154759;font-size:26px}
label{cursor:pointer;display:inline-block;margin:8px 0 12px;font-weight:600}
input{accent-color:#156556}
details{border:1px solid #dbe3e7;border-radius:9px;background:white;margin:8px 0}
summary{cursor:pointer;padding:15px 18px;font-size:16px;font-weight:650}
summary:hover{background:#ecf4f7}
details[open] summary{border-bottom:1px solid #dbe3e7}
summary span{float:right;color:#9c4a0b;font-size:14px}
.done summary span,.ok b{color:#116855}
#open:checked~.done,#open:checked~details .ok{display:none}
section{padding:10px 20px;overflow-wrap:anywhere}
article{border-left:3px solid #ca7735;margin:12px 0 18px;padding:1px 14px}
article.ok{border-color:#369486}
article b{display:block;color:#994314;text-transform:uppercase;font-size:11px;letter-spacing:1px}
article p{margin:4px 0}
p.sub,small{color:#49616d}
a{color:#115a82;text-decoration:underline;text-underline-offset:2px}
code,.mono{font:13px/1.6 ui-monospace,Consolas,monospace;overflow-wrap:anywhere}
footer{padding-top:14px;font-size:13px;color:#49616d}
@media(max-width:600px){header{padding:20px}.stats div{flex-basis:125px}summary span{float:none;display:block}section{padding:8px 12px}}
@media print{body{background:white}header,header p,.kicker{color:#112e40}main{width:100%;margin:0}article{break-inside:avoid}}
"""


def _link(url, text, line=None):
    label = escape(text)
    if not url or not url.startswith("https://github.com/") or urlsplit(url).netloc != "github.com":
        return label
    suffix = f"#L{line}" if line else ""
    return f'<a href="{escape(url)}{suffix}" rel="noreferrer">{label}</a>'


def _check(check):
    state = check["state"]
    kind = "ok" if state == "sample_passed" else "gap"
    yield f'<article class="{kind}"><b>{escape(state.replace("_", " "))}</b>'
    yield f'<p>{escape(check["claim"])}</p>'
    if action := check.get("proposal") or check.get("review"):
        yield f'<p class="sub">{escape(action)}</p>'
    if "values" in check:
        yield f'<p class="mono">{escape(check["fixture"])} = {escape(str(check["values"]))}</p>'
    if missing := check.get("missing_from_definition"):
        yield f'<p>Missing from the fixture &nbsp; {escape(str(missing))}</p>'
    if "family" in check:
        source = check.get("source", {})
        anchors = " · ".join(_link(source.get("url"), f"L{n}", n) for n in check["assertions"])
        yield f'<p class="mono">{escape(check["family"])} &nbsp; {anchors}</p>'
    for report in check.get("observations", []):
        run = _link(report["url"], f'Run {report["id"]} / {report["attempt"]}')
        counts = ", ".join(f"{n} {s}" for s, n in sorted(report["counts"].items()))
        yield f'<p class="sub">{run} · {escape(report["origin"])} · {escape(counts)}</p>'
        if report["origin"] == "executed" and report["missing_values"]:
            yield f'<p>Without a pass &nbsp; {escape(str(report["missing_values"]))}</p>'
        unexpected = [case for case in report["cases"]
                      if case["status"] != "passed" or case["link"] == "link_mismatch"]
        for case in unexpected[:6]:
            name = escape(case["case"].split("::")[-1])
            yield f'<p class="mono">{name} · {escape(case["status"])} · {escape(case["link"])}</p>'
        if len(unexpected) > 6:
            yield f'<small>{len(unexpected)-6} more results in the JSON trace</small>'
    yield "</article>"


def render_review(data):
    rows = data["obligations"]
    summary = data["summary"]
    passed = summary.get("sample_passed", 0)
    total = sum(summary.values())
    scope = f'run {data["run_id"]}' if data["run_id"] is not None else "all runs"
    title = escape(data["project"]) + " / Verification gaps"
    yield f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>{title}</title><style>{_STYLE}</style></head><body><main>
<header><div class="kicker">grap &nbsp; / &nbsp; Evidence review</div>
<h1>{title}</h1><p class="mono">{escape(data["revision"])} &nbsp; · &nbsp; {scope}</p>
<p>The plan defines the checks. Passing samples support only the named checks.
Open items include proposed tests and manual reviews.</p></header>
<div class="stats"><div><strong>{data["open_requirements"]} / {len(rows)}</strong>Open requirements</div>
<div><strong>{passed} / {total}</strong>Checks with passes</div>
<div><strong>{summary.get("proposed", 0)}</strong>Proposed tests</div>
<div><strong>{summary.get("review", 0)}</strong>Manual reviews</div></div>"""
    checked = "checked" if data["open_requirements"] else ""
    yield f'<input id="open" type="checkbox" {checked}> <label for="open">Show only open items</label>'
    priority = {"mixed_results", "failed_check", "link_mismatch", "inconclusive", "missing_case"}
    for row in sorted(rows, key=lambda row: not any(c["state"] in priority for c in row["checks"])):
        checks = row["checks"]
        pending = sum(c["state"] != "sample_passed" for c in checks)
        source = row["source"]
        kind = "done" if row["state"] == "samples_passed" else "open"
        label = f"{pending} open / {len(checks)}" if checks else row["state"].replace("_", " ")
        name = escape(row.get("title", row["id"]))
        expanded = "open" if len(rows) == 1 or any(c["state"] in priority for c in checks) else ""
        yield f'<details class="{kind}" {expanded}><summary><span>{label}</span>{name}</summary><section>'
        link = _link(source["url"], row["id"], source["line"]) if source else escape(row["id"])
        yield f'<div class="mono">{link}</div>'
        for check in sorted(checks, key=lambda c: c["state"] == "sample_passed"):
            yield from _check(check)
        yield "</section></details>"
    yield """<footer>Source links open GitHub. All counts come from the selected local archive.
Use the JSON output for the full list of observations and source hashes.</footer></main></body></html>"""


_DISCOVERY_STYLE = """
table{width:100%;border-collapse:collapse;font-size:14px;margin:12px 0}
th,td{text-align:left;padding:7px 10px;border-bottom:1px solid #e3eaec}
th{color:#365462;background:#f2f6f7;font-size:13px}
tr.new{background:#fff0d9;color:#7e3806;font-weight:650}
td:first-child{font-variant-numeric:tabular-nums;font-weight:650}
summary{overflow-wrap:anywhere}
article.clause{border-color:#9cbdc8}
article.clause b{color:#365462}
#numeric:checked~details.plain,#numeric:checked~details .clause{display:none}
@media(max-width:600px){td,th{padding:5px 3px}table{font-size:12px}article{padding:1px 8px}}
"""


def _show_boundary(rule):
    unit = " " + rule["unit"] if rule["unit"] else ""
    fixture = escape(rule["fixture"] or "Input")
    yield f'<p class="sub">{escape(rule["rationale"])} Suggested step {escape(rule["step"] + unit)}.</p>'
    yield f'<table><thead><tr><th>{fixture}</th><th>Why this value?</th><th>Matches rule?</th><th>Evidence</th>'
    yield '<th>Source and results</th></tr></thead><tbody>'
    for probe in rule["probes"]:
        state = probe["state"]
        style = ' class="new"' if state == "missing_from_fixture" else ""
        truth = "Yes" if probe["matches"] else "No"
        yield f'<tr{style}><td>{escape(probe["value"] + unit)}</td><td>{escape(probe["reason"])}</td><td>{truth}</td>'
        yield f'<td>{escape(state.replace("_", " "))}</td><td>'
        links = [_link(site["source"].get("url"), f'Fixture L{site["fixture_line"]}', site["fixture_line"])
                 for site in probe.get("definitions", [])]
        for obs in probe.get("observations", []):
            counts = ", ".join(f"{n} {s}" for s, n in sorted(obs["counts"].items()))
            links.append(_link(obs["url"], f'{obs["run"]}/{obs["attempt"]} · {obs["origin"]} · {counts}'))
        yield "<br>".join(links) or "—"
        yield "</td></tr>"
    yield "</tbody></table>"


def _show_guard(guard):
    yield f'<p class="sub">Guard &nbsp; {escape(guard["keyword"])} {escape(guard["text"])}</p>'
    if "scenarios" in guard:
        yield "<table><thead><tr>"
        for term in guard["terms"]:
            yield f"<th>{escape(term)}</th>"
        yield "<th>Check response?</th></tr></thead><tbody>"
        for case in guard["scenarios"]:
            cells = "".join(f"<td>{value}</td>" for value in case["values"])
            action = "Yes" if case["triggers"] else "Control only"
            yield f"<tr>{cells}<td>{action}</td></tr>"
        yield "</tbody></table>"


def render_discovery(data):
    rows = data["discovery"]
    title = escape(data["project"]) + " / Candidate checks"
    probes = data["probe_summary"]
    scope = "source only" if data["evidence_scope"] == "document" else "all runs"
    if data["run_id"] is not None:
        scope = f'run {data["run_id"]}'
    yield f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>{title}</title><style>{_STYLE}{_DISCOVERY_STYLE}</style></head><body><main>
<header><div class="kicker">grap &nbsp; / &nbsp; Requirement discovery</div>
<h1>{title}</h1><p class="mono">{escape(data["revision"])} &nbsp; · &nbsp; {scope}</p>
<p>These suggestions need engineering review. A match means the number satisfies the quoted
condition, which can itself require rejection. An observed input alone proves no coverage.</p></header>
<div class="stats"><div><strong>{len(rows)}</strong>Requirements</div>
<div><strong>{sum(data["summary"].values())}</strong>Candidate checks</div>
<div><strong>{sum(probes.values())}</strong>Boundary probes</div>"""
    if data["evidence_scope"] == "archive":
        yield f'<div><strong>{probes.get("observed", 0)}</strong>Inputs observed</div>'
        yield f'<div><strong>{probes.get("missing_from_fixture", 0)}</strong>Missing from fixtures</div>'
    yield "</div>"
    if probes:
        yield '<input id="numeric" type="checkbox"> <label for="numeric">Show only numeric rules</label>'

    def priority(row):
        if any(c["state"] == "suggested_input" for c in row["checks"]):
            return 0
        return 1 if any("boundary" in c for c in row["checks"]) else 2

    for row in sorted(rows, key=priority):
        source = row["source"]
        numeric = priority(row) < 2
        kind = "numeric" if numeric else "plain"
        expanded = "open" if len(rows) == 1 or numeric or len(rows) <= 5 else ""
        missing = sum(p["state"] == "missing_from_fixture" for c in row["checks"]
                      for p in c.get("boundary", {}).get("probes", []))
        label = f"{missing} missing" if missing else f'{len(row["checks"])} to review'
        yield f'<details class="{kind}" {expanded}><summary><span>{label}</span>{escape(row["title"])}</summary><section>'
        link = _link(source.get("url"), row["id"], source.get("line"))
        line = f' · L{source["line"]}' if "line" in source else ""
        yield f'<div class="mono">{link} · {escape(source["path"])}{line}</div>'
        for c in sorted(row["checks"], key=lambda c: c["kind"]):
            name = c["boundary"]["expression"] if "boundary" in c else c["state"]
            yield f'<article class="{c["kind"]}"><b>{escape(name)}</b><p>{escape(c["claim"])}</p>'
            if c["span"]["quote"] and c["span"]["quote"] != c["claim"]:
                yield f'<small>Source &nbsp; {escape(c["span"]["quote"])}</small>'
            yield f'<p class="sub">{escape(c.get("proposal") or c["review"])}</p>'
            if "boundary" in c:
                yield from _show_boundary(c["boundary"])
            elif c.get("guard"):
                yield from _show_guard(c["guard"])
            yield "</article>"
        yield "</section></details>"
    yield """<footer>Missing means absent from decoded, linked fixtures in this revision.
Unmapped inputs require manual association. The JSON report includes source hashes and offsets.
</footer></main></body></html>"""
