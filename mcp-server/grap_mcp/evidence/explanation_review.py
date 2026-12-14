"""Show what the trials distinguish, including mechanisms that remain equivalent."""

from html import escape

from .decision_review import _CSS
from .identification_review import _count, _path
from .identification_inputs import steps
from .review import _STYLE


_FINDINGS = {
    "stationary_possible": ("A single rule still fits", "The timeline does not require a change. Check the original state bound."),
    "original_possible": ("The original behavior could have returned",
                          "At least one possible final interval fits the original table."),
    "no_match": ("No single edit fits", "Check for missing inputs, further changes or too many faulty runs."),
    "isolated": ("One edit fits the evidence", "At least one fresh run confirms a difference from the original table."),
    "equivalent": ("These edits look identical from the available starts",
                   "They agree on every possible input sequence. Repeating ordinary trials cannot separate them."),
    "waiting": ("A measurement is needed", "Collect an independent run from the requested preparation."),
    "budget": ("More budget is needed", "Use --add-budget to continue this study."),
    "limited": ("The search reached a limit", "The remaining alternatives may still be distinguishable."),
}
_EXTRA = """
header,small{overflow-wrap:anywhere}.panel h2{font-size:18px}
.focus{border-left:4px solid #178774}.warn{border-left:4px solid #b35518}
.live{background:#e5f6ef}.live b{color:#115547}.missed{background:#fff0e8}
@media(max-width:740px){.stats{display:grid;grid-template-columns:repeat(2,1fr)}.stats div{padding:10px 12px}}
"""


def _edit(edit):
    old, new = edit["before"], edit["after"]
    if edit["kind"] == "start":
        return f"Preparation · Starting state S{old} → S{new}"
    action = f'S{edit["state"]} · {edit["input"]}'
    if edit["kind"] == "output":
        return f"{action} · Output {old} → {new}"
    return f"{action} · Destination S{old} → S{new}"


def instructions(report, request):
    name = request["preparation"]
    setup = report["preparations"][name]
    lines = [f'Trial {request["id"]}', f'Preparation {name}', setup["instruction"],
             "Use the times in record.csv from this preparation. Fill only the output column in a copy."]
    return "\n".join(lines) + "\n"


def summary(report):
    state = report["state"]
    lines = [report["question"], f'Status  {state}  {report["spent"]}/{report["budget"]} spent',
             _FINDINGS[state][0]]
    for candidate in report["candidates"]:
        if candidate["id"] in report["survivors"]:
            lines.append(f'  {candidate["id"]}  {_edit(candidate["edit"])}')
    if trial := report.get("next"):
        lines.append(f'  Next  {trial["preparation"]}  {_path(trial["inputs"])}  cost {trial["cost"]}')
    if hint := report.get("suggestion"):
        lines.append(f'  If independently available, prepare S{hint["state"]} and try {_path(hint["inputs"])}.')
    return "\n".join(lines)


def _forecasts(trial):
    yield ('<div class="scroll"><table><thead><tr><th>Rule</th><th>Predicted outputs in order</th>'
           '<th>Comparison</th></tr></thead><tbody>')
    for name, outputs in {"Original": trial["original"], **trial["predictions"]}.items():
        css, result = "", "Pending"
        if "outputs" in trial:
            if trial["outputs"] == outputs:
                result = "Matched"
            else:
                css, result = "missed", "Disagreed"
        yield f'<tr class="{css}"><td>{name}</td><td>{_path(outputs)}</td><td>{result}</td></tr>'
    yield '</tbody></table></div>'


def _finding(report):
    state = report["state"]
    heading, text = _FINDINGS[state]
    css = "focus" if state in ("isolated", "waiting") else "warn"
    yield f'<section class="panel {css}"><h2>{heading}</h2><p>{report.get("reason", text)}</p>'
    for group in report["groups"]:
        if len(group) > 1:
            yield f'<p>Identical predictions from all available starts · <b>{", ".join(group)}</b></p>'
    if state == "isolated":
        winner = next(c for c in report["candidates"] if c["id"] in report["survivors"])
        yield f'<p><b>{winner["id"]} · {_edit(winner["edit"])}</b></p>'
    if report["support"]:
        yield f'<p>Fresh contrasts with the original · {", ".join(map(escape, report["support"]))}</p>'
    if hint := report.get("suggestion"):
        answers = " · ".join(f"{key} predicts {_path(values)}" for key, values in hint["predictions"].items())
        yield (f'<article><b>What would separate them?</b><p>Independently prepare S{hint["state"]}, then '
               f'try <strong>{_path(hint["inputs"])}</strong>.</p><p>{answers}</p>'
               '<p>Only use a fixture that can establish this state without relying on the disputed transitions.</p></article>')
    if trial := report.get("next"):
        name = trial["preparation"]
        setup = report["preparations"][name]
        purpose = "Separate explanations" if trial["purpose"] == "distinguish" else "Confirm a changed response"
        yield (f'<h3>{purpose} · {_path(trial["inputs"])}</h3>'
               f'<p><strong>{name}</strong> · {escape(setup["instruction"])}</p><p>Trial cost {trial["cost"]}</p>')
        timing = steps(report["inputs"], trial["inputs"])
        yield "<p>" + " · ".join(f'{s["event"]} at {s["us"]} µs' for s in timing) + "</p>"
        if "worst_cost" in trial:
            yield (f'<p>Budget to distinguish all observable behaviors in the worst case · {trial["worst_cost"]}. '
                   'Confirmation can cost extra.</p>')
        if "partial" in trial:
            yield '<p>This trial reduces disagreement within the available budget.</p>'
        if state == "waiting":
            yield '<p>Give the operator the <a href="instructions.txt">instructions</a> and a copy of the <a href="record.csv">worksheet</a>.</p>'
        yield '<details><summary>Predictions before measurement</summary>'
        yield from _forecasts(trial)
        yield '</details>'
    yield '</section>'


def _candidates(report):
    if not report["candidates"]:
        return
    yield ('<section class="panel"><h2>Which edits fit?</h2>'
           '<p>Positions count runs after calibration. Each edit must also account for faulty readings before the last change.</p>'
           '<div class="scroll"><table><thead><tr><th>Rule</th><th>Single edit to the original table</th>'
           '<th>Possible after</th><th>Minimum faults</th></tr></thead><tbody>')
    for row in report["candidates"]:
        css = "live" if row["after"] else ""
        positions = ", ".join(map(str, row["after"])) or "Ruled out"
        yield (f'<tr class="{css}"><td><b>{row["id"]}</b></td><td>{_edit(row["edit"])}</td>'
               f'<td>{positions}</td><td>{row["faults"]}</td></tr>')
    yield '</tbody></table></div></section>'


def render(report, journal):
    stats = ((report["tested"], "Edits tested"), (len(report["survivors"]), "Surviving edits"),
             (len(report["groups"]), "Distinct behaviors"), (f'{report["spent"]} / {report["budget"]}', "Cost / budget"))
    cards = "".join(f'<div><strong>{count}</strong>{label}</div>' for count, label in stats)
    parts = ['<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">',
             f'<title>Explaining change</title><style>{_STYLE}{_CSS}{_EXTRA}</style><main><header>'
             f'<div class="kicker">Grap · Explaining change</div><h1>{escape(report["question"])}</h1>'
             f'<p>At most {_count(report["max_faults"], "faulty run")} across monitoring and new trials</p></header>'
             f'<div class="stats">{cards}</div>', *_finding(report), *_candidates(report)]
    for i, trial in enumerate(report["history"], 1):
        parts.extend([f'<section class="panel"><h2>Trial {i} · {_path(trial["inputs"])}</h2>'
                      f'<p>{trial["preparation"]} · {escape(trial["source"])} · cost {trial["cost"]}</p>'
                      f'<p>Measured outputs · <b>{_path(trial["outputs"])}</b></p>',
                      *_forecasts(trial), '</section>'])
    routes = " · ".join(f'S{i} = {_path(word)}' for i, word in enumerate(journal["baseline"]["access"]))
    parts.append(f'<p>Routes in the original table · {routes}</p>'
                 '<p>These are behavioral states. An edit explains the observations within the single-edit family. '
                 'The physical cause can differ. The final behavior and independent preparations must remain stable.</p>'
                 '<footer><a href="report.json">Full report</a> · <a href="journal.json">Replay journal</a></footer></main></html>\n')
    return "".join(parts)
