"""Offline context, instrumentation, experimental controls and source witnesses."""

import csv
from html import escape
from io import StringIO

from . import context_features, context_probes
from .review import _STYLE
from .trace_review import _CSS, _ref


_CONTEXT_STYLE = """
article b{text-transform:none;font:600 14px ui-monospace,monospace}
header{overflow-wrap:anywhere}
@media(max-width:700px){.stats{display:grid;grid-template-columns:repeat(2,minmax(0,1fr))}
.stats div{padding:10px 12px}.timeline table{min-width:0}th,td{padding:7px 8px}}
"""


def values_csv(report):
    out = StringIO()
    writer = csv.writer(out, lineterminator="\n")
    names = list(report["config"]["costs"])
    writer.writerow(["split", "run", "step", "line", "us", "output", *names])
    for key in ("training", "validation"):
        for r in report[key]:
            writer.writerow([key, r["run"], r["step"], r["line"], r["us"], r["output"],
                             *(r["values"][v] for v in names)])
    return out.getvalue()


def experiments_csv(report, *, blind=False):
    out = StringIO()
    writer = csv.writer(out, lineterminator="\n")
    plan = report["fit"]["plan"]
    ids = [c["id"] for c in report["fit"]["candidates"]]
    extra = ["output"] if blind else ["requested_sensor_value", *ids]
    writer.writerow(["run", "us", "event", *extra])
    for probe in plan["probes"]:
        for i, step in enumerate(probe["steps"], 1):
            values = [""]
            if not blind:
                last = i == len(probe["steps"])
                values = [step.get("output", ""), *(probe["predictions"][k] if last else "" for k in ids)]
            writer.writerow([probe["id"], step["us"], step["event"], *values])
    return out.getvalue()


def _modes(report):
    return report.get("observed_modes") or report["fit"].get("latent")


def summary(report):
    fit, advice = report["fit"], report["instrumentation"]
    count = len(fit["candidates"])
    lines = [f'Context for {report["config"]["target"]}  {report["state"]}',
             f'  {len(report["training"])} responses, {fit["pairs"]} disagreeing pairs, '
             f'{count} explanation{"s" if count != 1 else ""}']
    if modes := _modes(report):
        lines.append(f'  At least {modes["minimum"]} startup modes for deterministic replay')
    if "candidate" in advice:
        lines.append(f'  {advice["candidate"]}  capture {", ".join(advice["variables"]) or "no extra variables"}'
                     f'  cost {advice["cost"]}')
    lines.append("  " + advice["action"])
    if plan := fit.get("plan"):
        if plan["probes"]:
            first = next(p for p in plan["probes"] if p["id"] == plan["tree"]["case"])
            lines.append(f'  Training experiment {first["id"]}  {first["edit"]}  predictions {first["predictions"]}')
        else:
            lines.append(f'  Experiment search  {plan["state"]}')
    for score in report.get("holdout", {}).get("scores", [])[:8]:
        lines.append(f'  Holdout {score["id"]}  {score["state"]}  {score["matches"]}/{len(report["validation"])}')
    return "\n".join(lines)


def _title(report):
    if modes := _modes(report):
        return f'{modes["minimum"]} startup modes are needed for deterministic replay'
    if report["state"] == "matched":
        matched = [s["id"] for s in report["holdout"]["scores"] if s["state"] == "matched"]
        if len(matched) == 1:
            return f'Only {matched[0]} predicted every held-out response'
        return f'{len(matched)} explanations predicted every held-out response'
    if report["state"] == "repeated":
        return "The held-out runs repeat known input histories"
    if report["state"] == "conflict":
        return "The recorded context leaves a disagreement"
    if report["state"] == "refuted":
        return "Fresh observations ruled out every explanation"
    if report["state"] == "unmodeled":
        return "The held-out runs need more evidence"
    if not report["fit"]["pairs"]:
        return "Training found only one response"
    return f'What changes the response to {report["config"]["target"]}?'


def _advice(report):
    advice = report["instrumentation"]
    yield '<h2>What to record next</h2><section>'
    if "candidate" in advice:
        basis = "matching held-out runs" if report.get("holdout") else "training only"
        yield (f'<p><b>{advice["candidate"]}</b> · Lowest capture cost <b>{advice["cost"]}</b> · {basis}</p>')
    yield f'<p>{advice["action"]}</p>'
    for item in advice.get("measurements", []):
        yield (f'<article class="ok"><b>{item["variable"]} · cost {item["cost"]}</b>'
               f'<p>{item["action"]}</p></article>')
    if advice.get("missing"):
        yield f'<p>Missing or stale readings · {", ".join(advice["missing"])}</p>'
    if advice.get("disabled"):
        yield f'<p>Disabled variables that separate the example · {", ".join(advice["disabled"])}</p>'
    yield '<p><a href="instrumentation.json">Capture instructions</a> · <a href="context.csv">Values at each decision</a></p></section>'


def _conflict(report):
    rows = report["training"] + report["validation"]
    if modes := _modes(report):
        yield ('<h2>Identical inputs, different answers</h2><section>'
               '<p>Assume one unobserved setting stays fixed from each reset and that the readings are exact. '
               'The runs marked as witnesses disagree pairwise on a shared input history. '
               f'They require at least <b>{modes["bits"]} bits</b> of initial information. '
               'The assignment below attains the bound. Timing errors or missing events could also explain it.</p>'
               '<div class="timeline"><table><thead><tr><th>Run</th><th>Target responses in order</th>'
               '<th>One possible mode</th></tr></thead><tbody>')
        answers = {}
        for row in rows:
            answers.setdefault(row["run"], []).append(str(row["output"]))
        for run, label in list(modes["assignments"].items())[:32]:
            role = " · witness" if run in modes["witness_runs"] else ""
            yield f'<tr><th>{escape(run)}{role}</th><td>{" → ".join(answers[run])}</td><td>M{label}</td></tr>'
        yield '</tbody></table></div>'
        for group in report["collisions"][:6]:
            yield '<p>' + " · ".join(f'{_ref(rows[i])} returned {rows[i]["output"]}' for i in group[:8]) + '</p>'
        if len(answers) > 32 or len(report["collisions"]) > 6:
            yield '<p class="sub">Showing up to 32 runs and six conflicting histories. Full assignments are in the report.</p>'
        yield '</section>'
    elif pair := report["fit"].get("witness"):
        a, b = [rows[i] for i in pair]
        yield (f'<h2>Unresolved pair</h2><section><p>{_ref(a)} returned {a["output"]}. '
               f'{_ref(b)} returned {b["output"]}. Every available variable has the same value.</p></section>')


def _condition(term, bit):
    if "equals" in term:
        return ("= " if bit == "1" else "≠ ") + term["equals"]
    return f'≥ {term["high"]}' if bit == "1" else f'≤ {term["low"]}'


def _candidates(report):
    candidates = report["fit"]["candidates"]
    if not candidates:
        return
    scores = {s["id"]: s for s in report.get("holdout", {}).get("scores", [])}
    yield ('<h2>Explanations that fit the training runs</h2><section><div class="timeline"><table>'
           '<thead><tr><th>Table</th><th>Variables</th><th>Cost</th><th>Fewest runs per cell</th>'
           '<th>Held-out performance</th></tr></thead><tbody>')
    for candidate in candidates:
        key = candidate["id"]
        score = scores.get(key)
        status = "Untested"
        if score:
            status = f'{score["state"].capitalize()} · {score["matches"]}/{len(report["validation"])}'
        style = "match" if score and score["state"] == "matched" else "bad" if score else ""
        support = min(cell["runs"] for cell in candidate["table"].values())
        yield (f'<tr><th>{key}</th><td>{", ".join(candidate["variables"]) or "Constant"}</td>'
               f'<td>{candidate["cost"]}</td><td>{support}</td><td class="{style}">{status}</td></tr>')
    yield ('</tbody></table></div><p class="sub">Each test has an observed pair that would be indistinguishable '
           'without it. A good fit alone cannot establish cause. Each variable is charged once.</p></section>')
    for c in candidates:
        show = c["id"] == report["instrumentation"].get("candidate")
        yield (f'<details{" open" if show else ""}><summary>{c["id"]} · '
               f'{", ".join(c["variables"]) or "Constant"}</summary><div class="body timeline"><table><thead><tr>')
        yield "".join(f'<th>{t["variable"]}</th>' for t in c["terms"])
        yield '<th>Response</th><th>Examples</th></tr></thead><tbody>'
        for signature, cell in c["table"].items():
            terms = "".join(f'<td>{_condition(t, bit)}</td>' for t, bit in zip(c["terms"], signature))
            yield f'<tr>{terms}<td>{cell["output"]}</td><td>{len(cell["rows"])}</td></tr>'
        yield '</tbody></table><h3>Why each test matters</h3>'
        for term, pair in zip(c["terms"], c["witnesses"]):
            a, b = [report["training"][j] for j in pair]
            v = term["variable"]
            yield (f'<p><b>{v}</b> · {_ref(a)} at {a["values"][v]} returned {a["output"]}. '
                   f'{_ref(b)} at {b["values"][v]} returned {b["output"]}.</p>')
        yield '</div></details>'


def _validation(report):
    if not (test := report.get("holdout")):
        return
    candidates = report["fit"]["candidates"]
    yield (f'<h2>Test on held-out runs</h2><section><p>New input histories · {test["new_histories"]}. '
           'An uncovered range or unseen combination receives a question mark.</p>'
           '<div class="timeline"><table><thead><tr><th>Source</th><th>Observed</th>')
    yield "".join(f'<th>{c["id"]}</th>' for c in candidates)
    yield '</tr></thead><tbody>'
    for row in report["validation"][:20]:
        yield f'<tr><th>File {_ref(row)}</th><td>{row["output"]}</td>'
        for c in candidates:
            answer = context_features.predict(c, row["values"])
            style = "match" if answer == row["output"] else "bad"
            yield f'<td class="{style}">{answer if answer is not None else "?"}</td>'
        yield '</tr>'
    yield '</tbody></table></div>'
    if len(report["validation"]) > 20:
        yield '<p class="sub">Showing the first 20 responses. All scores use the complete holdout.</p>'
    yield '</section>'


def _experiments(report):
    if not (plan := report["fit"].get("plan")):
        return
    yield '<h2>Controlled experiment from training</h2><section>'
    if plan["skipped"]:
        yield f'<p>Skipped {plan["skipped"]} prefixes longer than {context_probes.MAX_PREFIX} steps.</p>'
    if not plan["probes"]:
        why = ("The experiment search reached a limit." if plan["state"] == "limited" else
               "No fully predicted one-edit experiment separates these tables.")
        yield f'<p>{why}</p></section>'
        return
    probe = next(p for p in plan["probes"] if p["id"] == plan["tree"]["case"])
    base = report["training"][probe["base"]]
    yield (f'<p><b>{probe["id"]}</b> · Start from reset and replay {_ref(base)} through the target. '
           f'{probe["edit"]}. Keep everything else fixed.</p>')
    for answer, branch in plan["tree"]["branches"].items():
        action = f' · Run {branch["case"]} next' if "case" in branch else ""
        yield f'<p>If the answer is <b>{answer}</b>, keep {", ".join(branch["models"])}{action}.</p>'
    if plan["state"] == "partial":
        yield '<p>Some tables agree on every generated experiment. This plan separates groups only.</p>'
    hits = report.get("holdout", {}).get("experiments", {}).get(probe["id"], [])
    if hits:
        row = report["validation"][hits[0]]
        yield f'<p class="match">File {_ref(row)} recorded this experiment. The response was <b>{row["output"]}</b>.</p>'
    yield (f'<p class="sub">Worst-case experiment length · {plan["worst_cost"]} recorded steps. '
           'Confirm that the proposed conditions are feasible before testing. '
           '<a href="experiments.csv">Conditions and predictions</a> · '
           '<a href="record.csv">Blind recording sheet</a></p></section>')


def render(report):
    fit = report["fit"]
    stats = ((len(report["training"]), "Training responses"), (fit["pairs"], "Disagreeing pairs"),
             (len(fit["candidates"]), "Explanations"), (len(report["validation"]), "Held-out responses"))
    cards = "".join(f'<div><strong>{n}</strong>{label}</div>' for n, label in stats)
    files = list(report["recordings"].get("sources", []))
    for key in ("context", "can_map"):
        if profile := report["recordings"].get(key):
            files.append(profile)
    sources = "".join(f'<p>{f["id"]} · {escape(f["name"])}<small>{f["sha256"]}</small></p>' for f in files)
    return "".join([
        '<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">',
        f'<title>Context review</title><style>{_STYLE}{_CSS}{_CONTEXT_STYLE}</style><main><header>',
        f'<div class="kicker">Grap · Context review · {report["state"].upper()}</div><h1>{_title(report)}</h1>',
        f'<p>Target · {report["config"]["target"]} · History begins at each reset</p></header>',
        f'<div class="stats">{cards}</div>', *_advice(report), *_conflict(report), *_validation(report),
        *_experiments(report), *_candidates(report), '<h2>Sources</h2><section>', sources, '</section>',
        '<div class="links"><a href="report.json">Full report</a><a href="context.json">Frozen training result</a></div>',
        '</main></html>\n'])
