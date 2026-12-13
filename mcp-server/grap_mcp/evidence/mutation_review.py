"""Self-contained mutation matrix with links to the paired execution evidence."""

from html import escape

from .review import _STYLE


_CSS = """
main{width:min(1180px,94%)}header,article,td,th,summary{overflow-wrap:anywhere}
h2{font-size:21px;margin:27px 0 9px}h3{margin:0 0 6px;font-size:17px}
.alert{padding:15px 20px;margin:15px 0;background:#fff2dd;border-left:4px solid #ca7735}
.pack{border-left:4px solid #198174;background:white;padding:13px 20px}
.pack a,.alert a{font-weight:bold}.pack p:last-child{margin-bottom:3px}
.scroll{overflow:auto;background:white;border-radius:9px;border:1px solid #dfe6ea}
table{width:100%;border-collapse:collapse;font-size:14px}
th,td{text-align:left;padding:9px 11px;border-bottom:1px solid #dfe6ea}
th{background:#e8eff1;color:#405665}tbody th{background:white}
.grid th,.grid td{padding:0;text-align:center;min-width:40px}
.grid tr>:first-child{padding:9px 14px;text-align:left;min-width:205px;position:sticky;left:0}
.grid th code{display:block;color:#567;margin-top:3px}
.grid td{border-left:1px solid white}.grid td a{display:block;padding:13px 6px}
.grid thead th{padding:9px 3px}.grid thead a{color:#405665}
td a,.tag{font-weight:bold}.tag{padding:2px 6px;margin-right:3px;border-radius:4px}
.killed,.observed{background:#def4ec;color:#125b4b}
.survived{background:#ffeacb;color:#8f4b0d}.unreached{background:#eef1f4;color:#53626f}
.incomplete{background:#ffe1de;color:#9e252c}.grid td a{color:inherit;text-decoration:none}
.grid td a:is(:hover,:focus){outline:2px solid currentColor;outline-offset:-3px}
.evidence td:last-child{min-width:170px}.evidence td:first-child{white-space:nowrap}
.evidence td:target,tr:target{outline:2px solid #278577;outline-offset:-2px}
details:target{border-color:#278577}details summary span{color:inherit}
.change{display:grid;grid-template-columns:1fr 1fr;gap:8px;margin:12px 0}
.change code{background:#f3f6f7;padding:8px 12px;white-space:pre-wrap}
small{color:#49616d}.key{display:inline-block;margin:3px 14px 3px 0}
@media(max-width:660px){.change{grid-template-columns:1fr}.grid tr>:first-child{min-width:135px}
section{padding:10px}details summary span{float:none;display:block}}
"""

_STATES = {"killed": ("D", "Detected"), "survived": ("S", "Survived"),
           "unreached": ("–", "Not reached"), "incomplete": ("?", "Incomplete"),
           "observed": ("✓", "Observed")}


def _label(i):
    return f"T{i}" if i else "Main"


def _links(folder, outcome):
    links = []
    for trial in outcome["trials"]:
        if "capture" in trial:
            prefix = f"{folder}/case-{trial['id']:04d}"
            links.append(f'<a href="{prefix}.html">#{trial["id"]}</a> <a href="{prefix}.json">trace</a>')
    return " · ".join(links)


def _evidence(folder, outcomes):
    yield ('<div class="scroll"><table class="evidence"><thead><tr><th>Input</th>'
           '<th>Result</th><th>Finding</th><th>Run and repeat</th></tr></thead><tbody>')
    for i, o in enumerate(outcomes):
        state = o["state"]
        yield (f'<tr id="{folder}-{i}"><td><a href="#input-{i}">{_label(i)}</a></td>'
               f'<td class="{state}">{_STATES[state][1]}</td><td>{escape(o["finding"])}</td>'
               f'<td>{_links(folder, o)}</td></tr>')
    yield "</tbody></table></div>"


def _results(report):
    mutants = report["mutants"]
    count = len(mutants)
    stats = [(f"{report['main_counts'].get('killed', 0)} / {count}", "Detected by main"),
             (f"{report['counts'].get('killed', 0)} / {count}", "Detected across all inputs"),
             (len(report["additional"]), "Additional detections"),
             (len(report["inputs"]), "Inputs tested twice")]
    yield '<div class="stats">' + "".join(f"<div><strong>{n}</strong>{label}</div>" for n, label in stats) + "</div>"
    if report["exit_code"] == 2:
        yield ('<article class="alert">Incomplete campaign. Inspect the missing trials or raise the '
               'mutant limit before drawing conclusions.</article>')
    for m in mutants:
        for i, o in enumerate(m["outcomes"]):
            if diff := o.get("difference"):
                old, new = ("on" if diff[k] else "off" for k in ("original", "mutated"))
                yield (f'<article class="alert"><h3>{m["id"]} changed a warning outside the checked window</h3>'
                       f'<p>{_label(i)} at {diff["us"]:,} µs · Original <strong>{old}</strong> · '
                       f'Edited <strong>{new}</strong>. The check passed both times. '
                       f'Review whether the requirement should cover this sample.</p>'
                       f'<small>Original {_links("baseline", report["baseline"][i])} &nbsp; '
                       f'Edited {_links(m["id"], o)}</small></article>')
                break
    yield '<h2>Which inputs detect each change?</h2>'
    yield '<p>' + "".join(f'<span class="key"><b class="tag {s}">{v}</b> {label}</span>'
                          for s, (v, label) in _STATES.items() if s != "observed") + '</p>'
    yield '<div class="scroll"><table class="grid"><thead><tr><th>Single source edit</th>'
    for i in range(len(report["inputs"])):
        yield f'<th><a href="#input-{i}">{_label(i)}</a></th>'
    yield "</tr></thead><tbody>"
    for m in mutants:
        key = m["id"]
        yield (f'<tr><th><a href="#{key}">{key}</a> · Line {m["line"]} · '
               f'{m["operator"].replace("_", " ")}<code>{escape(m["before"])}</code></th>')
        for i, o in enumerate(m["outcomes"]):
            state = o["state"]
            mark, label = _STATES[state]
            yield (f'<td class="{state}"><a href="#{key}-{i}" aria-label="{key}, {_label(i)}, {label}" '
                   f'title="{escape(o["finding"])}">{mark}</a></td>')
        yield "</tr>"
    yield '</tbody></table></div><p><small>Select a cell for the finding and both recordings.</small></p>'
    if report.get("selection"):
        yield ('<article class="pack"><h3>Selected regression inputs</h3>'
               'These histories detect every change caught by the generated tests. '
               '<a href="regressions.json">Save regression suite</a>')
        for case in report["selection"]:
            i = case["index"]
            yield (f'<p><a href="#input-{i}">{_label(i)}</a> · {", ".join(case["detects"])}'
                   f'<br><code>{escape(" ".join(report["inputs"][i]))}</code></p>')
        yield "</article>"


def render_mutations(report):
    rule = report["check"]
    ran = "exit_code" in report
    title = {None: "Mutation plan", 0: "All edits detected", 1: "Undetected edits",
             2: "Incomplete comparison"}[report.get("exit_code")]
    body = [f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>{escape(report["project"])} / {title}</title><style>{_STYLE}{_CSS}</style><main><header>
<div class="kicker">Grap · Mutation testing · {escape(rule["requirement"])} · {escape(rule["id"])}</div>
<h1>{escape(report["project"])} / {title}</h1><p>{escape(rule["claim"])}</p>
<p>{escape(report["source"])} · {len(report["mutants"])} of {report["available"]} edits ·
{escape(report["profile"]["path"])}</p></header>"""]
    if not ran:
        body.append(f'<p>Preview only. Up to {report["max_executions"]} executions. No code has run.</p>')
    elif report.get("blocked"):
        body.append(f'<article class="alert"><h3>Baseline blocked mutation testing</h3>'
                    f'{escape(report["blocked"])}</article>')
    else:
        body.extend(_results(report))
    body.append('<h2>Inputs and baseline</h2><details><summary>Test inputs and original runs</summary><section>')
    for i, args in enumerate(report["inputs"]):
        body.append(f'<p id="input-{i}"><b>{_label(i)}</b> &nbsp; '
                    f'<code>{escape(" ".join(args) or "Original main without arguments")}</code></p>')
    if report.get("baseline"):
        body.extend(_evidence("baseline", report["baseline"]))
    body.append('</section></details><h2>Source changes and evidence</h2>')
    for m in report["mutants"]:
        status = _STATES[m["state"]][1] if "state" in m else "Proposed"
        opened = " open" if not ran else ""
        body.append(f'<details id="{m["id"]}"{opened}><summary><span>{status}</span>'
                    f'{m["id"]} · {escape(m["function"])} · Line {m["line"]} · '
                    f'{m["operator"].replace("_", " ")}</summary><section>'
                    f'<div class="change"><code>{escape(m["before"])}</code><code>{escape(m["after"])}</code></div>'
                    f'<p class="mono">{m["revision"]}</p>')
        if "outcomes" in m:
            body.extend(_evidence(m["id"], m["outcomes"]))
        body.append("</section></details>")
    link = ' · <a href="report.json">Results</a>' if ran else ""
    body.append(f'<footer>Source SHA-256 · <code>{report["revision"]}</code><br>'
                f'<a href="plan.json">Plan</a>{link} · Results cover the listed edits and inputs only. '
                'An undetected edit may be equivalent under this requirement.</footer></main></html>')
    return "".join(body)
