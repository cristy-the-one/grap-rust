"""Static, offline review of proposed acquisition points."""

from html import escape

from .review import _STYLE, _link


_LABELS = {"instrument": "Collector ready", "review": "Needs binding", "exercise": "Exercise again",
           "link": "Trace a handoff",
           "investigate": "Investigate", "blocked": "Check requirement", "observed": "Observed"}


def _source(site):
    line = site.get("function_line", site["line"])
    label = f"{site['path'].rsplit('/', 1)[-1]} · {line}"
    return _link(site.get("url"), label, line)


def _article(check):
    action = check["action"]
    ready = action in ("instrument", "observed")
    parts = [f'<details class="{"done" if ready else ""}"{" open" if action != "observed" else ""}>',
             f'<summary><span>{_LABELS[action]}</span>{escape(check["id"])}</summary><section>',
             f'<small>{escape(check["requirement"])} · {escape(check["state"].replace("_", " "))}</small>',
             f'<p>{escape(check["claim"])}</p>']
    if "finding" in check:
        parts.append(f'<p class="sub">{escape(check["finding"])}</p>')
    if "collector" in check:
        parts.append(f'<article class="ok"><b>{check["collector"]} · {check["clock"]}</b>')
        for site in check["sites"]:
            method = site["function"].split(".py::")[-1]
            counts = " · ".join(f"{n} {status}" for status, n in site.get("counts", {}).items())
            parts.append(f'<p>{_source(site)} · <code>{escape(method)}</code> · {escape(site["event"])}'
                         f' · {escape(site["at"])}'
                         f'{" · " + escape(counts) if counts else ""}</p>')
        parts.append("</article>")
    elif check["sites"]:
        parts.append("<p>Candidate functions · " + " · ".join(
            f'{escape(s["function"])} ({_source(s)})' for s in check["sites"]) + "</p>")
    if check["issues"]:
        parts.append("<article>" + "".join(f"<p>{escape(issue)}</p>" for issue in check["issues"]) + "</article>")
    elif action != "observed":
        parts.append(f'<p class="sub">{escape(check["advice"])}</p>')
    anchors = [f'{_source(s)} {escape(s.get("function", ""))}' for s in check.get("anchors", [])]
    if anchors:
        parts.append('<p class="sub">Requirement references · ' + " · ".join(anchors) + "</p>")
    schema = [f'{name}({", ".join(fields)})' for name, fields in check["schema"].items()]
    parts.append(f'<p class="mono">{escape(" · ".join(schema))}</p></section></details>')
    return "".join(parts)


def render_plan(plan):
    archive = plan["scope"] == "archive"
    note = ("Run the pytest collector on a new attempt after confirming log order and completeness. "
            "Historical test counts provide context only." if archive else
            "Review event meanings before compiling the copy. Join all recorded workers before main returns.")
    checks = plan["checks"]
    if plan["summary"].get("link"):
        note = ("Identify the channel, scheduling signal or other synchronization behind the missing paths. "
                "Only record a handoff if it actually happened.")
    stats = [(len(checks), "Checks"), (sum(c["state"] == "no_capture" for c in checks), "Without capture"),
             (plan["summary"].get("instrument", 0), "Ready to record"),
             (plan["summary"].get("review", 0) + plan["summary"].get("link", 0), "Need binding")]
    cards = "".join(f"<div><strong>{count}</strong>{label}</div>" for count, label in stats)
    run = f' · Run {plan["run_id"]}' if plan["run_id"] else ""
    return f"""<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>{escape(plan['project'])} · Probe plan</title><style>{_STYLE}
header,summary{{overflow-wrap:anywhere}}section>p{{margin:7px 0}}
</style><main><header><div class="kicker">Grap · Temporal evidence</div>
<h1>{escape(plan['project'])} · Probe plan</h1>
<p class="mono">{escape(plan['revision'])}{run}</p><p>{note}</p></header>
<div class="stats">{cards}</div>
{''.join(_article(c) for c in checks)}
<footer>Profile · {escape(plan['profile']['path'])} · <code>{plan['profile']['sha256']}</code></footer>
</main></html>"""
