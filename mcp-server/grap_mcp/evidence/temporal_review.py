"""Offline presentation of finite trace verdicts and separate test-source evidence."""

from __future__ import annotations

from html import escape

from .review import _STYLE, _link

_LABELS = {"observed": "Observed", "violated": "Violation", "inconclusive": "Inconclusive",
           "not_exercised": "Not exercised", "no_capture": "No capture",
           "elapsed_lower_bound": "Minimum duration", "paired_order": "Ordered pairs",
           "prefix_only": "Review sequence length"}
_CSS = """
summary{overflow-wrap:anywhere}
article.violated{border-color:#b12f37;background:#fff3f1;padding-block:10px}
article.violated b,.violated summary span{color:#a1272e}
article.observed{border-color:#21836d}
article.observed b,.observed summary span{color:#146952}
article.source{border-color:#7b96a1}
article.source b{color:#3f5d69}
article.source.prefix_only{border-color:#b86114;background:#fff4e0;padding-block:10px}
article.source.prefix_only b{color:#9e4b10}
.event{display:grid;grid-template-columns:52px 114px 1fr;gap:8px;
border-top:1px solid #dfe6ea;padding:6px 0}
.event strong{color:#155066}
.sample{margin:8px 0;padding:6px 12px;border-radius:6px;background:#f3f6f7}
.sample.violated{background:#ffe5e1}
.sample.observed{background:#ebf6f1}
.event time{font-variant-numeric:tabular-nums}
#focus:checked~details.observed{display:none}
@media(max-width:600px){.event{grid-template-columns:32px 80px 1fr;font-size:12px}}
"""


def _counts(counts):
    return ", ".join(f"{n} {state.replace('_', ' ')}" for state, n in sorted(counts.items()))


def _fields(event):
    return ", ".join(f"{k}={v}" for k, v in event.items() if k not in ("seq", "us", "event"))


def display_temporal(data):
    print("Temporal checks  " + _counts(data["summary"]))
    if data["assertion_summary"]:
        print("Source patterns  " + _counts(data["assertion_summary"]))
    for row in data["temporal"]:
        title = "" if row["title"] == row["id"] else "  " + row["title"]
        print(f"\n{row['id']}{title}")
        for finding in row["assertions"]:
            source = finding["source"]
            print(f"  {finding['kind']}  {source['path']}:{source['line']}  {_counts(finding['counts'])}")
            print(f"    {finding['message']}")
        for check in row["checks"]:
            print(f"  {check['state']:15} {check['id']}  {check['claim']}")
            if check.get("reason"):
                print("    " + check["reason"])
            for stream in check["streams"]:
                print(f"    {stream['id']}  {stream['state']}  {stream.get('reason', '')}")
                for case in stream.get("matches", []):
                    print(f"      {stream['case']}  {case['status']}  {case['origin']}  {case['link']}")
                for w in stream.get("witnesses", []):
                    print(f"      {w['message']}")
                    for event in w["events"]:
                        print(f"        #{event['seq']}  {event['us']} us  {event['event']}  {_fields(event)}")


def _stream(stream):
    yield f'<p class="mono">{escape(stream["id"])} · {_LABELS[stream["state"]]} · through {stream["end_us"]} µs</p>'
    if "case" in stream:
        yield f'<small>{stream["run"]}/{stream["attempt"]} · {escape(stream["case"])}</small>'
        for case in stream["matches"]:
            label = f'Test {case["status"]} · {case["origin"]} · {case["link"]}'
            yield f'<p>{_link(case["url"], label)}</p>'
    if "reason" in stream:
        yield f'<p>{escape(stream["reason"])}</p>'
    for w in stream.get("witnesses", []):
        yield f'<div class="sample {w["state"]}"><p><strong>{_LABELS[w["state"]]}</strong> · {escape(w["message"])}</p>'
        for event in w["events"]:
            yield f"""<div class="event mono"><span>#{event["seq"]}</span><time>{event["us"]:,} µs</time>
<span><strong>{escape(event["event"])}</strong> &nbsp;{escape(_fields(event))}</span></div>"""
        yield "</div>"


def _finding(finding):
    src = finding["source"]
    filename = src["path"].split("/")[-1]
    anchor = _link(src.get("url"), f'{filename} · L{src["line"]}', src["line"])
    counts = _counts(finding["counts"]) or "No linked executed case"
    yield f"""<article class="source {finding["kind"]}"><b>{_LABELS[finding["kind"]]}</b>
<p>{anchor} &nbsp; · &nbsp; {escape(counts)}</p>
<p class="mono">{escape(finding["expression"])}</p><p>{escape(finding["message"])}</p>"""
    if finding["kind"] == "prefix_only":
        yield "<p>Example &nbsp; A, B sent and only A received. The one paired comparison succeeds.</p>"
    yield "</article>"


def _priority(row):
    if any(c["state"] == "violated" for c in row["checks"]):
        return 0
    if any(a["kind"] == "prefix_only" for a in row["assertions"]):
        return 1
    if row["assertions"]:
        return 2
    return 3


def render_temporal(data):
    rows, counts = data["temporal"], data["summary"]
    title = escape(data["project"]) + " / Temporal review"
    archive = data["scope"] == "archive"
    scope = "local capture"
    if archive:
        scope = f'run {data["run_id"]}' if data["run_id"] is not None else "all runs"
    description = ("Assertions show what linked tests compare. Only a separate, matched event capture can "
                   "establish a replay result." if archive else
                   "Each stream has its own monotonic clock. The rows below show the events behind each verdict.")
    total = sum(counts.values())
    observed, violations = counts.get("observed", 0), counts.get("violated", 0)
    yield f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>{title}</title><style>{_STYLE}{_CSS}</style></head><body><main>
<header><div class="kicker">grap &nbsp; / &nbsp; Sequence and timing</div>
<h1>{title}</h1><p class="mono">{escape(data["revision"])} &nbsp; · &nbsp; {scope}</p>
<p>{description}</p></header>
<div class="stats"><div><strong>{total}</strong>Checks</div>
<div><strong>{observed}</strong>Observed in replay</div>
<div><strong>{violations}</strong>Violations</div>
<div><strong>{total-observed-violations}</strong>Unresolved</div>"""
    if archive:
        yield f'<div><strong>{sum(data["assertion_summary"].values())}</strong>Source patterns</div>'
    yield "</div>"
    if observed and observed != total:
        yield '<input type="checkbox" id="focus"> <label for="focus">Hide observed checks</label>'
    if not data["event_source"]:
        yield "<p>No event capture was supplied. Expand a check for the required event fields.</p>"
    elif archive:
        yield "<p>Capture supplied separately. A matching run and case establish a link. The archive manifest does not authenticate the capture.</p>"
    for row in sorted(rows, key=_priority):
        checks = row["checks"]
        state = next(s for s in ("violated", "inconclusive", "not_exercised", "no_capture", "observed")
                     if any(c["state"] == s for c in checks))
        opened = "open" if len(rows) <= 5 or _priority(row) < 3 or any(c["streams"] for c in checks) else ""
        name = row["title"] if archive or len(checks) > 1 else f'{row["id"]} · {checks[0]["kind"].replace("_", " ").upper()}'
        yield f'<details class="{state}" {opened}><summary><span>{_LABELS[state]}</span>{escape(name)}</summary><section>'
        if "source" in row:
            src = row["source"]
            yield _link(src.get("url"), row["id"], src["line"])
            yield f'<p>{escape(row["text"])}</p>'
            yield f'<small>Linked test families {row["linked_tests"]} · {escape(_counts(row["origins"]) or "No results")}</small>'
        for f in sorted(row["assertions"], key=lambda a: (a["kind"] != "prefix_only", a["source"]["line"])):
            yield from _finding(f)
        for check in checks:
            yield f'<article class="{check["state"]}"><b>{_LABELS[check["state"]]} · {escape(check["id"])}</b>'
            yield f'<p>{escape(check["claim"])}</p>'
            if "reason" in check:
                yield f'<p>{escape(check["reason"])}</p>'
            for stream in check["streams"]:
                yield from _stream(stream)
            if not check["streams"]:
                for event, fields in check["schema"].items():
                    desc = ", ".join(f"{k} ({v})" for k, v in fields.items())
                    yield f'<p class="mono">{event} &nbsp; {escape(desc)}</p>'
            yield "</article>"
        yield "</section></details>"
    yield f'<footer>Rules from {escape(data["profile"]["path"])}. Event times use microseconds. The JSON report includes file hashes. Observations apply only to the supplied intervals.</footer></main></body></html>'
