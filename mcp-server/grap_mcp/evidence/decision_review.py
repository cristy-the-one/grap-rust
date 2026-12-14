"""Offline decision review with the next measurement and its alternative outcomes."""

from collections import Counter
from html import escape

from .review import _STYLE


_EFFECT = {"change": "Changes", "hold": "Unchanged", "depends": "Models disagree", "unknown": "Unknown"}
_BASIS = {"models": "Predicted", "observed": "Measured", "none": "No answer"}
_CSS = """
.panel{background:white;border:1px solid #dfe6ea;border-radius:10px;padding:14px 18px;margin:12px 0}
.panel h2{margin:0 0 6px;font-size:19px}
.scroll{overflow-x:auto}
thead th{white-space:nowrap}td,th{overflow-wrap:normal}
table{width:100%;border-collapse:collapse;text-align:left;font-size:14px}
th,td{padding:9px;vertical-align:top;border-bottom:1px solid #dfe6ea}
thead{background:#edf4f6}td small,th small{display:block;font-weight:400}
.good{color:#116855}.gap{color:#9c4a0b}.fail{color:#a73530}
ul{padding-left:22px;border-left:2px solid #d3ebe6}li{margin:8px 0}
summary{font-size:15px}p{margin:8px 0}
"""


def _join(values):
    return ", ".join(values) or "—"


def _v(value):
    if isinstance(value, bool):
        return "yes" if value else "no"
    return "?" if value is None else escape(str(value))


def _inputs(case):
    return " · ".join(f"{k} = {_v(v)}" for k, v in case["inputs"].items())


def summary(report):
    lines = [report["spec"]["question"], f'Decision analysis  {report["state"]}']
    if conflict := report.get("conflict"):
        why = "Readings disagree" if conflict["kind"] == "readings" else "No model fits"
        lines.append(f'  {why}  {_join(conflict["cases"])}')
    if report["survivors"]:
        lines.append("  Compatible models  " + _join(report["survivors"]))
    if report["failed_cases"]:
        lines.append("  Incorrect answers  " + _join(report["failed_cases"]))
    lines.append(f'  {len(report["checks"])} comparisons, {len(report["interactions"])} interactions')
    for row in report["checks"][:12]:
        lines.append(f'  {row["base"]} -> {row["edit"]}  {row["effect"]}  {row["basis"]}  {row["verdict"]}')
    plan = report.get("plan", {})
    if plan.get("state") == "optimal":
        lines.append(f'  Next measurement  {plan["tree"]["case"]}  worst cost {plan["worst_cost"]}')
    elif plan.get("state") == "direct":
        lines.append(f'  Measure  {_join(plan["cases"])}  blocked  {_join(plan["blocked"])}')
    elif plan.get("state") == "inseparable":
        lines.append(f'  Cannot separate {_join(plan["models"])}. Missing access to {_join(plan["missing"])}.')
    elif plan.get("state") == "limited":
        lines.append("  Planning limit reached. No optimum reported.")
    if report["pending"]:
        lines.append("  Direct checks still need  " + _join(report["pending"]))
    return "\n".join(lines).replace("—", "-")


def _tree(node):
    if "effects" in node:
        return (f'<b>{_join(node["models"])}</b> · ' +
                " · ".join(f'#{i} {_EFFECT[e]}' for i, e in enumerate(node["effects"], 1)))
    children = "".join(f'<li>If <b>{_v(value)}</b> → {_tree(child)}</li>'
                       for value, child in node["branches"].items())
    return f'Measure <b>{node["case"]}</b> (cost {node["cost"]})<ul>{children}</ul>'


def _next(report):
    plan = report.get("plan", {})
    state = plan.get("state")
    yield '<section class="panel"><h2>What evidence would settle this?</h2>'
    if report["failed_cases"]:
        yield f'<p class="fail">Incorrect answers · {_join(report["failed_cases"])}</p>'
    if "neighborhood" in report:
        yield ('<p>Each comparison changes one setting, starting from the selection or one of its '
               'immediate alternatives. The decision is whether the design meets every search limit. '
               'Two rejected designs can fail for different reasons.</p>')
    if conflict := report.get("conflict"):
        issue = ("Repeated readings disagree" if conflict["kind"] == "readings" else
                 "No listed model fits this set of readings. Removing any one from this set restores a possible model")
        yield f'<p class="fail">{issue}. Check {_join(conflict["cases"])}.</p>'
    elif state == "optimal":
        root = plan["tree"]
        yield (f'<p><b>Measure {root["case"]} first.</b> Cost {root["cost"]}. '
               f'The smallest worst-case total cost is <b>{plan["worst_cost"]}</b> '
               'to resolve the effects within the listed models.</p>')
        yield f'<p class="sub">{_inputs(report["spec"]["cases"][root["case"]])}</p>'
        yield f'<details open><summary>Follow the answer</summary><section>{_tree(root)}</section></details>'
    elif state == "limited":
        yield '<p>Planning exceeded its budget. Narrow the set of measurements or supply more evidence.</p>'
    elif state == "inseparable":
        yield (f'<p>Available measurements cannot separate <b>{_join(plan["models"])}</b>. '
               f'They disagree on {_join(plan["missing"])}. Obtain one of these readings to distinguish this pair.</p>')
    elif state == "direct":
        if plan["cases"]:
            yield f'<p>Measure {_join(plan["cases"])}. Total available measurement cost {plan["cost"]}.</p>'
        if plan["blocked"]:
            yield f'<p>Unavailable cases · {_join(plan["blocked"])}.</p>'
    else:
        yield '<p>All requested effects are settled for the supplied evidence and models.</p>'
    if report["pending"]:
        yield f'<p><b>Direct verification still needs</b> · {_join(report["pending"])}.</p>'
    yield ('<p class="sub">A prediction remains conditional. Only direct readings can pass a stated check. '
           '<a href="record.csv">Download a blank worksheet</a></p></section>')


def _checks(report):
    graded = any(r["verdict"] != "unscored" for r in report["checks"])
    yield ('<section class="panel"><h2>One input at a time</h2><div class="scroll"><table><thead><tr>'
           '<th>Cases</th><th>Input</th><th>Effect</th><th>Evidence</th>'
           + ('<th>Expectation</th>' if graded else '') + '</tr></thead><tbody>')
    for i, row in enumerate(report["checks"], 1):
        expected = row.get("expect", "")
        if any(v is not None for v in row["expected"]):
            expected += " " + " → ".join(map(_v, row["expected"]))
        status = row["verdict"]
        style = {"failed": "fail", "passed": "good", "pending": "gap"}.get(status, "")
        basis = _BASIS[row["basis"]]
        evidence = _join(row["support"]) if row["support"] else "Assumptions only" if row["alternatives"] else ""
        if "neighborhood" in report:
            evidence = " → ".join(_v(report["neighborhood"]["reasons"][row[k]]) for k in ("base", "edit"))
        if row["observed"]:
            evidence = " → ".join(map(_v, row["actual"]))
        grade = f'<td class="{style}">{expected or "—"}<small>{status}</small></td>' if graded else ""
        yield (f'<tr><th>#{i} · {row["base"]} → {row["edit"]}</th>'
               f'<td>{row["field"]}<small>{_v(row["before"])} → {_v(row["after"])}</small></td>'
               f'<td><b>{_EFFECT[row["effect"]]}</b><small>{basis}</small></td>'
               f'<td>{evidence}<small>{"Missing " + _join(row["missing"]) if row["missing"] else ""}</small></td>'
               f'{grade}</tr>')
    yield '</tbody></table></div></section>'


def _interactions(report):
    rows = report["interactions"]
    if not rows:
        return
    outcomes = report["spec"].get("models", {}).get("schedule", {}) if "neighborhood" in report else {}
    if outcomes:
        rows = sorted(rows, key=lambda r: outcomes[r["hold"][0]] != "meets limits")
    yield '<section class="panel"><h2>When the same edit has a different effect</h2>'
    for i, row in enumerate(rows):
        if i == 2:
            yield f'<details><summary>Show {len(rows) - 2} more interactions</summary><section>'
        change, hold = row["change"], row["hold"]
        cases, field, context = report["spec"]["cases"], row["field"], row["context"]
        a, b = [cases[k]["inputs"] for k in change]
        other = cases[hold[0]]["inputs"]
        yield (f'<article><b>{field} · {_v(a[field])} → {_v(b[field])}</b>'
               f'<p>Changes the decision at {context} = {_v(a[context])} ({" → ".join(change)}). '
               f'Preserves it at {context} = {_v(other[context])} ({" → ".join(hold)}).</p>')
        if outcomes:
            yield ('<p class="sub">' + " · ".join(f"{k} {outcomes[k]}" for k in change + hold) + "</p>")
        yield '</article>'
    if len(rows) > 2:
        yield '</section></details>'
    yield '<p class="sub">One example per pair of fields. All other inputs match.</p></section>'


def _evidence(report):
    spec = report["spec"]
    if report["observations"]:
        yield '<section class="panel"><h2>Recorded evidence</h2>'
        for row in report["observations"]:
            yield (f'<p><b>{row["case"]}</b> · {_v(row["answer"])} · {_v(row["source"])} '
                   f'<small>{row["file"]} line {row["line"]}</small></p>')
        yield '</section>'
    if models := spec.get("models"):
        yield '<details><summary>Predictions and exclusions</summary><section>'
        for name in models:
            rejected = report["excluded"].get(name)
            reason = "Disagrees with " + _join(rejected) if rejected else "Compatible"
            yield f'<p><b>{name}</b> · {reason}</p>'
        for i, row in enumerate(report["checks"], 1):
            values = [f'{_join(g["models"])} · {_v(g["before"])} → {_v(g["after"])}' for g in row["alternatives"]]
            yield f'<p>#{i} · {" &nbsp; / &nbsp; ".join(values) or "No surviving predictions"}</p>'
        yield '</section></details>'
    yield '<details><summary>Inputs and measurement costs</summary><section>'
    for key, case in spec["cases"].items():
        fields = _inputs(case)
        if "expected" in case:
            fields += " · Expected " + _v(case["expected"])
        cost = case.get("cost", 1)
        yield f'<p><b>{key}</b> · {"Unavailable" if cost is None else f"Cost {cost}"}<br>{fields}</p>'
    yield '</section></details><footer>'
    for source in report["sources"]:
        yield f'<p>{source["id"]} · {_v(source["name"])} · SHA-256 <code>{source["sha256"]}</code></p>'
    yield '<a href="report.json">Full decision record</a></footer>'


def render(report):
    counts = Counter(c["effect"] for c in report["checks"])
    cards = ((counts["change"], "Changes"), (counts["hold"], "Unchanged"),
             (counts["unknown"] + counts["depends"], "Undecided"),
             (sum(bool(c["observed"]) for c in report["checks"]), "Measured pairs"))
    stats = "".join(f'<div><strong>{n}</strong>{label}</div>' for n, label in cards)
    opening = ('<!doctype html><html lang="en"><meta charset="utf-8">'
               '<meta name="viewport" content="width=device-width,initial-scale=1">'
               f'<title>Decision review</title><style>{_STYLE}{_CSS}</style><main><header>'
               f'<div class="kicker">GRAP · DECISION REVIEW · {report["state"].upper()}</div>'
               f'<h1>{_v(report["spec"]["question"])}</h1>'
               f'<p>{len(report["survivors"])} compatible models · {len(report["checks"])} comparisons</p>'
               f'</header><div class="stats">{stats}</div>')
    return "\n".join([opening, *_next(report), *_interactions(report), *_checks(report),
                      *_evidence(report), "</main></html>"]) + "\n"
