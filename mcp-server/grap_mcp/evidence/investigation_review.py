"""Readable experiment history with forecasts kept separate from later evidence."""

from html import escape

from .decision_review import _CSS, _inputs, _join, _v
from .discovery_review import _rule
from .review import _STYLE


_PURPOSE = {"challenge": "Challenge the rule", "distinguish": "Separate alternatives", "verify": "Verify directly"}
_STYLE_EXTRA = """
.stats{display:grid;grid-template-columns:repeat(4,1fr)}
header,section,.stats div{overflow-wrap:anywhere}
.panel h2{margin-bottom:10px}.panel h3{margin:12px 0 5px}
.focus{border-left:4px solid #178774}.muted{color:#49616d}
.forecast{font-variant-numeric:tabular-nums}tr.refuted{background:#ffefe8}
@media(max-width:700px){.stats{grid-template-columns:repeat(2,minmax(0,1fr))}}
"""


def summary(report):
    lines = [report["question"], f'Investigation  {report["state"]}  {report["spent"]}/{report["budget"]} spent']
    for i, row in enumerate(report["history"], 1):
        lines.append(f'  {i}. G{row["generation"]}  {row["purpose"]}  {row["case"]}  '
                     f'{row["reading"]["answer"]}  cost {row["cost"]}')
    choice = report["next"]
    if "request" in choice:
        lines.append(f'  Next  {choice["case"]}  {choice["purpose"]}  cost {choice["cost"]}')
    else:
        lines.append("  " + choice["reason"])
    return "\n".join(lines)


def _forecasts(row):
    return "<br>".join(f'<b>{model}</b> · {_v(values)}' for model, values in row["forecast"].items()) or "Direct test"


def _next(report):
    choice = report["next"]
    if "request" not in choice:
        yield f'<h2>Why the investigation stopped</h2><p>{escape(choice["reason"])}</p>'
        if "case" in choice:
            yield f'<p>Measuring <b>{choice["case"]}</b> would cost {choice["cost"]}.</p>'
    else:
        yield (f'<h2>Measure {choice["case"]} next</h2>'
               f'<p>{_PURPOSE[choice["purpose"]]} · Cost {choice["cost"]}</p>'
               f'<p>{_inputs(choice["request"])}</p>')
        if "control" in choice:
            yield f'<p>Start from <b>{choice["control"]}</b> and change only <b>{choice["field"]}</b>.</p>'
        if partial := choice.get("partial"):
            yield (f'<p>The budget cannot guarantee a complete answer. The plan reduces weighted disagreement '
                   f'from {partial["before"]} to at most {partial["worst_remaining"]} under the model.</p>')
        elif "worst_cost" in choice:
            yield f'<p>Worst cost for this stage under the current assumptions · {choice["worst_cost"]}</p>'
        yield ('<p>Fill a copy of the <a href="record.csv">blind worksheet</a> using a fresh source.</p>'
               f'<details><summary>Frozen predictions</summary><section>{_forecasts(choice)}</section></details>')
    if report["generations"]:
        yield ('<p class="gap">The original model set conflicts with the evidence. '
               'Each revision uses only the readings available when it was proposed.</p>')


def _history(report):
    if not report["history"]:
        return
    yield ('<section class="panel"><h2>Measurements in order</h2><div class="scroll"><table><thead>'
           '<tr><th>Round</th><th>Experiment</th><th>Predicted before</th><th>Observed</th>'
           '<th>Remaining</th><th>Cost</th></tr></thead><tbody>')
    for i, step in enumerate(report["history"], 1):
        row = step["reading"]
        refuted = step["forecast"] and not step["survivors"]
        remaining = "All ruled out" if refuted else _join(step["survivors"])
        control = f'<small>Vary {step["field"]} from {step["control"]}</small>' if "control" in step else ""
        yield (f'<tr class="{"refuted" if refuted else ""}"><th>{i}<small>G{step["generation"]}</small></th>'
               f'<td><b>{step["case"]}</b><small>{_PURPOSE[step["purpose"]]}</small>{control}</td>'
               f'<td class="forecast">{_forecasts(step)}</td><td>{_v(row["answer"])}'
               f'<small>{escape(row["source"])}</small></td><td>{remaining}</td><td>{step["cost"]}</td></tr>')
    yield '</tbody></table></div></section>'


def _generations(report):
    for i, group in reversed(list(enumerate(report["generations"], 1))):
        current = i == len(report["generations"])
        count = len(group["proposals"])
        yield (f'<details{" open" if current else ""}><summary>G{i} · {count} proposed table{"s" if count != 1 else ""} '
               f'after {group["fit_count"]} readings</summary><section>')
        for candidate in group["proposals"]:
            active = current and candidate["id"] in report["assessment"]["survivors"]
            status = "Compatible" if active else "Ruled out"
            yield f'<p><b>{candidate["id"]}</b> · {status} · {escape(_rule(candidate["rules"][0]))}</p>'
            if len(candidate["rules"]) > 1:
                yield f'<p class="muted">{len(candidate["rules"])} rules give this table. See the report for all rules.</p>'
        yield '</section></details>'


def render(report, journal):
    stats = ((len(report["history"]), "Experiments"), (report["spent"], "Cost so far"),
             (report["remaining"], "Budget left"), (len(report["generations"]), "Revisions"))
    cards = "".join(f'<div><strong>{count}</strong>{label}</div>' for count, label in stats)
    comparisons = "".join(
        f'<p><b>{c["base"]} → {c["edit"]}</b> · {c["effect"]} · {c["basis"]} · {c["verdict"]}</p>'
        for c in report["assessment"]["checks"][:32])
    initial = "".join(f'<p><b>{r["case"]}</b> · {_v(r["answer"])} · {escape(r["source"])}</p>'
                      for r in journal["initial"][:32])
    return "".join([
        '<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">',
        f'<title>Investigation</title><style>{_STYLE}{_CSS}{_STYLE_EXTRA}</style><main><header>'
        f'<div class="kicker">Grap · Investigation · {report["state"].upper()}</div>'
        f'<h1>{escape(report["question"])}</h1></header><div class="stats">{cards}</div>',
        '<section class="panel focus">', *_next(report), '</section>', *_history(report), *_generations(report),
        f'<section class="panel"><h2>Decision checks</h2>{comparisons}</section>',
        f'<details><summary>Initial evidence · {len(journal["initial"])} readings</summary><section>{initial}</section></details>',
        '<p class="muted">Showing up to 32 checks and 32 initial readings. A fit alone cannot establish cause.</p>'
        '<p><a href="report.json">Full report</a> · <a href="journal.json">Replay journal</a></p></main></html>\n'])
