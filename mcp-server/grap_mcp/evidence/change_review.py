"""Explain the difference between first error, detection and possible change points."""

from html import escape
from itertools import groupby

from .decision_review import _CSS
from .identification_review import _count, _path
from .review import _STYLE


_FINDINGS = {
    "consistent": ("All forecasts agree", "There is no observed reason to revise this table."),
    "noise_possible": ("Faulty readings could explain the errors",
                       "The original table fits within the fault allowance. Repeat the disputed trials."),
    "model_gap_possible": ("The model fails, but a single rule still fits",
                           "A rule with more memory could explain the measurements. Challenge the state bound."),
    "change_required": ("One rule cannot explain the measurements",
                        "Even with unlimited memory, identical timed histories require different responses. "
                        "Check for changed conditions, missing inputs or unreliable preparation."),
}
_EXTRA = """
header,small{overflow-wrap:anywhere}td small{max-width:320px}
.finding{border-left:4px solid #178774}.warn{border-left-color:#b35518}
.timeline td,.timeline th{text-align:center;white-space:nowrap;min-width:60px}
.timeline th:first-child{text-align:left;position:sticky;left:0;background:#edf4f6}
.possible{background:#d4f2e8;color:#115547;font-weight:650}
.missed{background:#fff1e5;color:#8f430d}td b{color:#154759}
.stats strong{font-variant-numeric:tabular-nums}
@media(max-width:740px){.stats{display:grid;grid-template-columns:repeat(2,1fr)}.stats div{padding:10px 12px}}
"""


def _ranges(positions):
    parts = []
    for _, group in groupby(enumerate(positions), key=lambda x: x[1] - x[0]):
        ids = [i for _, i in group]
        parts.append(str(ids[0]) if len(ids) == 1 else f"{ids[0]}–{ids[-1]}")
    return ", ".join(parts)


def summary(report):
    lines = [report["question"], f'Finding  {report["state"]}  missed forecasts in {report["mismatches"]} runs  '
             f'minimum changes {report["minimum_changes"]}', _FINDINGS[report["state"]][1]]
    for name, field in (("Frozen table", "model_rejected_at"), ("Single rule", "stationarity_rejected_at")):
        if at := report[field]:
            lines.append(f"{name} first ruled out at run {at}")
    for i, choices in enumerate(report["boundaries"], 1):
        lines.append(f"Change {i} possible after  {_ranges(choices)}  (0 = calibration)")
    if current := report.get("current"):
        lines.append(f'New study  {current["state"]}  from run {report["current_from"]}  current/review.html')
    return "\n".join(lines)


def _timeline(report):
    if not report["boundaries"]:
        return
    yield ('<section class="panel"><h2>When could behavior have changed?</h2>'
           '<p>Each position means just after that run. Position 0 follows calibration. '
           'Each row includes every possible position in a fit with the fewest changes. '
           'Choices in different rows can depend on each other.</p>')
    if len(report["boundaries"]) <= 12:
        yield ('<div class="scroll"><table class="timeline"><thead><tr><th>Run</th><th>0</th>')
        for run in report["history"]:
            yield f'<th>{run["number"]}</th>'
        yield '</tr></thead><tbody><tr><th>Forecast</th><td>Start</td>'
        for run in report["history"]:
            yield '<td class="missed">Miss</td>' if "mismatch" in run else '<td>Match</td>'
        yield '</tr>'
        for i, choices in enumerate(report["boundaries"], 1):
            yield f'<tr><th>Change {i}</th>'
            positions = set(choices)
            for k in range(len(report["history"]) + 1):
                yield f'<td class="possible">After {k}</td>' if k in positions else '<td>·</td>'
            yield '</tr>'
        yield '</tbody></table></div>'
    else:
        for i, choices in enumerate(report["boundaries"], 1):
            yield f'<p>Change {i} · after {_ranges(choices)}</p>'
    yield (f'<p>Every minimum-change explanation puts run <b>{report["current_from"]}</b> '
           'and all later runs in the final interval.</p></section>')


def _example(report):
    example = report["example"]
    yield ('<section class="panel"><h2>One possible explanation</h2>'
           '<p>The same timed inputs from preparation must give the same outputs within each interval.</p>')
    for i, pair in enumerate(example["contrasts"]):
        yield (f'<article class="ok"><b>After {example["cuts"][i]} · Change {i + 1}</b>'
               f'<strong>{_path(pair["inputs"])}</strong><p>')
        yield " &nbsp; → &nbsp; ".join(f'{escape(s)} returned <strong>{v}</strong>'
                                      for s, v in zip(pair["sources"], pair["outputs"], strict=True))
        yield '</p></article>'
    if excluded := example["excluded"]:
        yield (f'<p>Set aside in this explanation · <b>{", ".join(map(escape, excluded))}</b>. '
               'The data alone cannot establish that these acquisitions were faulty.</p>')
    else:
        yield '<p>This explanation keeps all acquisitions.</p>'
    if report["max_faults"]:
        yield '<p>Minimum changes by fault allowance · ' + ' · '.join(
            f'{_count(i, "fault")} → {n}' for i, n in enumerate(report["sensitivity"])) + '</p>'
    yield '</section>'


def _history(report):
    yield ('<section class="panel"><h2>Forecasts from the original table</h2><div class="scroll"><table>'
           '<thead><tr><th>Run</th><th>Inputs</th><th>Forecast</th><th>Observed</th>'
           '<th>First error</th></tr></thead><tbody>')
    for run in report["history"]:
        note, css = "—", ""
        if miss := run.get("mismatch"):
            basis = "Tested in calibration" if miss["measured"] else "New history"
            note = f'Step {miss["step"]}<small>{basis}</small>'
            css = "missed"
        yield (f'<tr class="{css}"><td><b>{run["number"]}</b><small>{escape(run["source"])}</small></td>'
               f'<td>{_path(run["inputs"])}</td><td>{_path(run["forecast"])}</td>'
               f'<td>{_path(run["outputs"])}</td><td>{note}</td></tr>')
    yield '</tbody></table></div></section>'


def render(report, log):
    heading, reason = _FINDINGS[report["state"]]
    style = " warn" if report["model_rejected_at"] else ""
    stats = ((len(report["history"]), "New runs"), (report["mismatches"], "Mismatched runs"),
             (report["max_faults"], "Allowed faulty runs"), (report["minimum_changes"], "Minimum changes"))
    cards = "".join(f'<div><strong>{count}</strong>{label}</div>' for count, label in stats)
    explanation = ""
    at = report["model_rejected_at"]
    if at and at == report["stationarity_rejected_at"]:
        explanation = f'<p>Run <b>{at}</b> first rules out both the original table and any single rule.</p>'
    elif at:
        explanation += f'<p>The table first exceeds the fault allowance at run <b>{at}</b>.</p>'
        if at := report["stationarity_rejected_at"]:
            explanation += f'<p>A single rule first becomes impossible at run <b>{at}</b>.</p>'
    handoff = ""
    if current := report.get("current"):
        handoff = (f'<section class="panel finding"><h2>Learn from run {report["current_from"]} onward</h2>'
                   f'<p><a href="current/review.html">Open the new study</a> · {current["state"]} · '
                   f'At most {_count(current["max_states"], "state")}. '
                   'This assumes the final behavior persists through the new trials.</p></section>')
    menu = log["baseline"]["profile"]["inputs"]
    timing = " · ".join(f'{k} = {v["event"]} after {v["after_us"]} µs' for k, v in menu.items())
    return "".join([
        '<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">',
        f'<title>Behavior over time</title><style>{_STYLE}{_CSS}{_EXTRA}</style><main><header>'
        f'<div class="kicker">Grap · Behavior over time</div><h1>{escape(report["question"])}</h1>'
        f'<p>{timing}</p></header><div class="stats">{cards}</div>'
        f'<section class="panel finding{style}"><h2>{heading}</h2><p>{reason}</p>{explanation}</section>',
        *_timeline(report), handoff, *_example(report), *_history(report),
        '<p>Assumptions · Repeatable preparation, independent acquisitions, deterministic responses within each '
        f'interval and changes only between runs. Calibration allows {_count(report["baseline"].get("fault_limit", 0), "faulty run")}. '
        'The new fault allowance applies across the entire timeline.</p>'
        '<footer><a href="report.json">Full report</a> · <a href="journal.json">Replay journal</a></footer></main></html>\n'])
