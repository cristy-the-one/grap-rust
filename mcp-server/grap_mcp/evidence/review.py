"""Offline HTML review of a gap assessment. No scripts, remote assets or raw logs."""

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
