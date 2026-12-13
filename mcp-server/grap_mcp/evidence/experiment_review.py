"""Offline test review with links to the recordings behind each verdict."""

from html import escape

from .review import _STYLE


_CSS = """
main{width:min(1140px,94%)}header,article,td,th,summary,footer{overflow-wrap:anywhere}
h2{font-size:21px;margin:26px 0 10px}
article{background:white;border-radius:0 10px 10px 0;padding:16px 21px;margin:11px 0}
article.confirmed{border-left:4px solid #ac3441}
article.confirmed b{color:#982b35}
h3{margin:4px 0;font-size:17px}
.args{display:block;color:#154759;background:#ecf4f6;padding:8px 11px;margin:9px 0;border-radius:5px}
.table{overflow:auto;background:#fff;border-radius:9px;border:1px solid #dfe6ea}
table{width:100%;border-collapse:collapse;font-size:14px}
th,td{text-align:left;padding:9px 11px;border-bottom:1px solid #e6eaed}
th{background:#e8eff1;color:#405665}td:first-child{white-space:nowrap}td code{white-space:normal}
td.observed{color:#0e604b;background:#e6f5ee}
td.violated,td.error{color:#9e252c;background:#ffe8e5;font-weight:650}
td.inconclusive,td.not_exercised{color:#804512;background:#fff2db}
small a{margin-right:5px}
#focus:checked~.table .passing{display:none}
@media(max-width:620px){article{padding:10px}th,td{padding:6px 8px}td code{display:block;min-width:135px}}
"""


def _args(args):
    return escape(" ".join(args) or "(no arguments)")


def _link(trial):
    name = f"case-{trial['id']:04d}"
    label = f"#{trial['id']}"
    return f'<a href="{name}.html">{label}</a>' if "capture" in trial else label


def _coverage(data, trials):
    yield f'<h2>Warning samples · {data["sampled"]} of {data["total"]}</h2>'
    yield ('<p>Heartbeat counts by armed period. Each cell links to the first run with that result. '
           'Times are relative to the timeout.</p>')
    yield ('<div class="table"><table><thead><tr><th>Prior period</th><th>Current period</th>'
           '<th>1 µs before</th><th>At timeout</th><th>1 µs after</th></tr></thead><tbody>')
    for row in data["rows"]:
        pulses = row["pulses"]
        previous = pulses[0] if len(pulses) == 2 else "No prior period"
        yield f'<tr><td>{previous}</td><td>{pulses[-1]}</td>'
        for expected, outcomes in zip(("off", "on", "on"), row["samples"]):
            if not outcomes:
                yield "<td>Untested</td>"
                continue
            state = "observed" if set(outcomes) == {expected} else "violated"
            links = " / ".join(f"{value} {_link(trials[i-1])}" for value, i in outcomes.items())
            yield f'<td class="{state}">{links}</td>'
        yield "</tr>"
    yield "</tbody></table></div>"


def _results(report, checks):
    trials = report["trials"]
    findings = report["counterexamples"]
    confirmed = sum(f["status"] == "confirmed" for f in findings)
    stats = [(report["unique_inputs"], "Distinct inputs"), (len(trials), "Executions"),
             (report["counts"].get("violated", 0), "Violations across runs"),
             (report["counts"].get("observed", 0), "Observations across runs") if report["regression_of"]
             else (confirmed, "Confirmed examples")]
    yield '<div class="stats">' + "".join(f"<div><strong>{n}</strong>{label}</div>" for n, label in stats) + "</div>"
    if report["budget_exhausted"]:
        yield "<article><b>Budget reached</b>Some inputs or confirmations remain untested.</article>"
    if report["regression_of"]:
        yield f'<p>Replaying regression inputs from <code>{escape(report["regression_of"])}</code></p>'
    if findings:
        yield "<h2>Counterexamples</h2>"
    for finding in findings:
        check, status = finding["check"], finding["status"]
        case = trials[finding["case"] - 1]
        seed = trials[finding["seed"] - 1]
        result = case["checks"][check]
        yield (f'<article class="{status}"><b>{status} · {escape(check)}</b>'
               f'<h3>{escape(result["finding"])}</h3><p>{escape(checks[check]["claim"])}</p>'
               f'<code class="args">{_args(case["args"])}</code>')
        links = [f"First found {_link(seed)}", f"Selected input {_link(case)}"]
        if finding["confirmation"]:
            links.append("Repeated " + _link(trials[finding["confirmation"] - 1]))
        if finding["controls"]:
            links.append("Simpler inputs " + " ".join(_link(trials[i - 1]) for i in finding["controls"]))
        yield "<small>" + " &nbsp; · &nbsp; ".join(links) + "</small>"
        if not finding["reductions_complete"]:
            yield "<p>Reduction stopped at the execution budget.</p>"
        yield "</article>"
    if confirmed:
        yield '<p><a href="regressions.json">Regression inputs</a> · Replay these on a revised controller with <code>--regress</code>.</p>'
    if "coverage" in report:
        yield from _coverage(report["coverage"], trials)
    if (report.get("prior") or {}).get("states"):
        yield '<details><summary>Prior recording</summary><section>'
        for key, state in report["prior"]["states"].items():
            if key in checks:
                yield f'<p>{escape(key)} · {escape(state.replace("_", " "))}</p>'
        yield '</section></details>'
    yield '<h2>Execution history</h2><input id="focus" type="checkbox"> <label for="focus">Hide fully observed runs</label>'
    yield '<div class="table"><table><thead><tr><th>Run</th><th>Inputs</th>'
    for key in checks:
        yield f"<th>{escape(key)}</th>"
    yield "</tr></thead><tbody>"
    for trial in trials:
        passing = all(c["state"] == "observed" for c in trial["checks"].values())
        raw = f' · <a href="{escape(trial["capture"])}">Trace</a>' if "capture" in trial else ""
        yield (f'<tr class="{"passing" if passing else ""}"><td>{_link(trial)} · {trial["purpose"]}{raw}</td>'
               f'<td><code>{_args(trial["args"])}</code></td>')
        for key in checks:
            c = trial["checks"][key]
            state = c["state"]
            label = escape(c["finding"]) if state == "error" or c.get("changed") else state.replace("_", " ")
            yield f'<td class="{state}" title="{escape(c["finding"])}">{label}</td>'
        yield "</tr>"
    yield "</tbody></table></div>"


def render_experiment(report):
    checks = {c["id"]: c for c in report["checks"]}
    domain = report["domain"]
    driven = domain["mode"] == "silence"
    label = "Watchdog state transitions" if driven else "Command-line switches"
    if "trials" not in report:
        verdict = "Test plan"
    else:
        verdict = ["Observed", "Violation", "Incomplete"][report["exit_code"]]
    if report["regression_of"]:
        count = len(report["seeds"])
        scope = f'{count} saved input{"s" if count != 1 else ""} · Two executions per input requested'
    elif driven:
        gaps = sum(len(w["missing_us"]) for w in domain["windows"])
        scope = (f'{domain["histories"]} histories · {domain["limit_us"]:,} µs timeout · '
                 f'{gaps} boundary samples absent from prior evidence')
    else:
        scope = f'{len(domain["switches"])} source switches · {domain["combinations"]} possible inputs'
    title = f'{escape(report["project"])} / {verdict}'
    body = [f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>{title}</title><style>{_STYLE}{_CSS}</style><main><header>
<div class="kicker">Grap · {label}</div><h1>{title}</h1>
<p>{scope}</p><p class="mono">{report["revision"]}</p></header>"""]
    if "trials" in report:
        body.extend(_results(report, checks))
    else:
        body.append("<h2>Proposed inputs</h2><p>No code has run. Review the generated source before execution.</p>")
        body.extend(f'<code class="args">{_args(args)}</code>' for args in report["seeds"])
    body.append('<details><summary>Test domain and source</summary><section>')
    if driven and not report["regression_of"]:
        body.append("<p>Each number counts heartbeats during one armed period. Values are offsets from arming or the last pulse.</p>")
        for w in domain["windows"]:
            history = " then ".join(map(str, w["pulses"]))
            missing = ", ".join(str(t) for t in w["missing_us"]) or "none"
            body.append(f"<p>{history} · Missing samples before this search (µs) · {missing}</p>")
    elif not driven:
        for switch, line in domain["switches"].items():
            body.append(f'<p>Line {line} · <code>{escape(switch)}</code></p>')
    records = ' · <a href="report.json">Results</a>' if "trials" in report else ""
    body.append(f'<p><a href="plan.json">Plan</a> · <a href="instrumented.rs">Generated Rust</a>{records}</p></section></details>')
    body.append("<footer>Repeated results apply to the executions shown. Input reduction is local to the tested alternatives.</footer></main></html>")
    return "".join(body)
