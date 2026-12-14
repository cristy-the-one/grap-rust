"""Portable reviews and worksheets for sampled controller hypotheses."""

import csv
from html import escape
from io import StringIO

from . import signal_review
from .review import _STYLE


_CSS = """
.matrix{min-width:0;width:100%;font-variant-numeric:tabular-nums}
.matrix td,.matrix th{padding:7px 10px;text-align:center;white-space:nowrap}
.matrix th:first-child{text-align:left;position:sticky;left:0;background:#edf4f6;z-index:1}
.matrix td{background:#f4f7f9;color:#526373;border:2px solid white}
.matrix .on{background:#126e66;color:white;font-weight:650}
.matrix .read{background:#f9dda0;color:#6b4005}.matrix .mark{box-shadow:inset 0 -3px #d39720}
.matrix .control{background:#b4d7f0;color:#133857}
.matrix .miss{background:#fae3d6;color:#983009;box-shadow:inset 0 0 0 2px #c45829}
.matrix .actual{font-weight:bold;background:#244960;color:white}
.matrix .pending{color:#81939e}.matrix .win{color:#116855}
"""


def _title(report):
    result = report.get("holdout", report["fit"])
    if report["state"] == "single":
        return f'One controller remains · {result["possible"][0]}'
    if report["state"] == "refuted":
        return "Every candidate conflicts with the recordings"
    if report["state"] == "insufficient":
        return "Insufficient evidence for both output levels"
    return f'{len(result["possible"])} controllers remain possible'


def _ticks(numbers):
    return ("tick " if len(numbers) == 1 else "ticks ") + ", ".join(map(str, numbers))


def _search_text(search):
    state = search["state"]
    if state == "too_many":
        return f'More than {search["limit"]} controllers remain. Add training runs to narrow the search.'
    if state == "unneeded":
        return "No competing controllers remain."
    if state == "shortest":
        count = len(search["steps"])
        unit = "tick" if count == 1 else "ticks"
        return f'Shortest single sequence · {count} {unit} · read {_ticks(search["read_ticks"])}'
    prefix = "Search limit reached" if state == "limited" else "No single sequence separates all pairs"
    return f'{prefix}. Best sequence found separates {search["separated"]} of {search["pairs"]} pairs.'


def _bounds(bounds):
    a = bounds["strict"]["value"]
    b = bounds["inclusive"]
    if bounds["rising"]:
        return f"{a} < release" + (f' <= {b["value"]}' if b else "")
    return (f'{b["value"]} <= ' if b else "") + f"release < {a}"


def summary(report):
    lines = [_title(report), f'  Compared {len(report["rules"])} sampled controllers']
    result = report["fit"]
    for stage in ("fit", "holdout"):
        if stage in report:
            result = report[stage]
            lines.append(f'  {stage}  {len(result["possible"])} possible, {len(result["supported"])} supported')
    rules = {r["id"]: r for r in report["rules"]}
    for key in result["possible"][:10]:
        lines.append(f'    {key}  {rules[key]["expression"]}  {result["scores"][key]["state"]}')
    for bound in result["release_bounds"]:
        lines.append(f'  Necessary for {", ".join(bound["rules"][:8])}  {_bounds(bound)}')
    search = report["search"]
    lines.append("  " + _search_text(search))
    if search["control_ticks"]:
        lines.append("  Additional control readings  " + ", ".join(map(str, search["control_ticks"])))
    if search["missing_levels"]:
        lines.append("  Some controllers need additional evidence for both output levels.")
    return "\n".join(lines)


def experiments_csv(report, *, blind=False):
    config = report["recordings"]["config"]
    search = report["search"]
    stream = StringIO()
    writer = csv.writer(stream, lineterminator="\n")
    keys = report["fit"]["possible"]
    extras = ["observed", "source_line"] if blind else [f"predicted_{k}" for k in keys]
    writer.writerow(["tick", "us", "event", *(f"value_{n}" for n in config["inputs"]), "read", *extras])
    for step in search["steps"]:
        values = config["memory"]["events"][step["event"]]["values"]
        tail = ["", ""] if blind else [step["predicted"][key] for key in keys]
        purpose = ("distinguish" if step["tick"] in search["read_ticks"] else
                   "control" if step["tick"] in search["control_ticks"] else "")
        writer.writerow([step["tick"], step["us"], step["event"], *(values[n] for n in config["inputs"]),
                         purpose, *tail])
    return stream.getvalue()


def _matrix(report):
    search = report["search"]
    if not search["steps"]:
        return
    config = report["recordings"]["config"]
    clock = config["memory"]
    steps = search["steps"]
    reads = search["read_ticks"]
    yield ('<p>Start from reset. Apply each input at its tick. Read the output after that evaluation and '
           'before the next one. Gold marks a minimum set of readings to distinguish the predictions. '
           'The input rows show example physical values for each band.</p>')
    if search["control_ticks"]:
        controls = _ticks(search["control_ticks"])
        yield (f'<p><b>Also read {controls}</b> (blue) to check low and high responses '
               'wherever the sequence permits.</p>')
    if search["missing_levels"]:
        gaps = ", ".join(f'{r["rule"]} = {r["level"]}' for r in search["missing_levels"])
        yield f'<p class="sub">This sequence alone cannot exercise {gaps}.</p>'
    yield '<div class="scroll"><table class="matrix"><thead><tr><th>Tick</th>'
    for row in steps:
        style = (' class="read"' if row["tick"] in reads else
                 ' class="control"' if row["tick"] in search["control_ticks"] else "")
        yield f'<th{style}>{row["tick"]}</th>'
    yield '</tr></thead><tbody>'
    for name in [clock["trigger"], clock["cancel"]]:
        if not name:
            continue
        spec = config["signals"][name]
        yield f'<tr><th>{escape(spec["field"])} {escape(spec["unit"])}</th>'
        for row in steps:
            value = clock["events"][row["event"]]["values"][name]
            yield f'<td title="{row["us"]:,} us">{value}</td>'
        yield '</tr>'
    final = report.get("holdout", report["fit"])
    observed = final.get("observations")
    for key in report["fit"]["possible"]:
        score = final["scores"][key]
        style = ' class="win"' if score["state"] == "supported" else ""
        yield f'<tr><th{style}>{key}</th>'
        for row in steps:
            bit = row["predicted"][key]
            css = "on" if bit else ""
            if row["tick"] in reads:
                css += " mark"
            if observed and any(r["observed"] != bit for r in observed[row["tick"] - 1]):
                css += " miss"
            yield f'<td class="{css}" title="State {row["phases"][key]} after tick {row["tick"]}">{bit}</td>'
        yield '</tr>'
    if "holdout" in report:
        # Never combine observations from separate runs into a single output history.
        by_run = {}
        for i, rows in enumerate(report["holdout"]["observations"]):
            for ref in rows:
                by_run.setdefault(ref["run"], {}).setdefault(i, []).append(ref)
        for run, observations in list(by_run.items())[:8]:
            yield f'<tr><th>Observed {run}</th>'
            for i in range(len(steps)):
                refs = observations.get(i, [])
                values = "/".join(str(v) for v in sorted({r["observed"] for r in refs}))
                lines = ", ".join(str(r["line"]) for r in refs)
                style = "actual" if values else "pending"
                yield f'<td class="{style}" title="Lines {lines}">{values or "?"}</td>'
            yield '</tr>'
    yield ('</tbody></table></div><p class="sub">Orange marks disagreement with a credited reading. '
           'Hover over a prediction to inspect the state after the tick. '
           'Observed rows need a matching input history from reset. A question mark means no credited reading. '
           'All measured outputs still participate in the recording check.</p>'
           '<div class="links"><a href="record.csv">Blank worksheet</a><a href="experiments.csv">Predictions</a></div>')


def _interpret(rule, config):
    clock = config["memory"]

    def condition(name, op=None, value=None):
        spec = config["signals"][name]
        symbol = {"ge": "≥", "le": "≤", "eq": "="}[op or spec["op"]]
        return f'{spec["field"]} {symbol} {value or spec["value"]} {spec["unit"]}'.rstrip()

    sentences = [f'Trigger when {condition(clock["trigger"])}.']
    if rule["periods"]:
        duration = rule["qualify_us"]
        span = f"{duration // 1000:,} ms" if duration % 1000 == 0 else f"{duration:,} µs"
        sentences.append(f'Activation takes {rule["periods"] + 1} qualifying ticks ({span} if uninterrupted).')
        action = "preserves" if rule["resume"] else "clears"
        sentences.append(f"An interruption {action} the pending count.")
    else:
        sentences.append("Activation is immediate.")
    band = rule["release_band"]
    if band is None:
        sentences.append("The output latches on.")
    elif band == 1:
        sentences.append("The output clears as soon as the trigger becomes false.")
    else:
        op = "ge" if config["signals"][clock["trigger"]]["op"] == "le" else "le"
        value = clock["release_values"][band - 2]
        sentences.append(f'The tested release condition is {condition(clock["trigger"], op, value)}.')
    if rule["cancel"]:
        sentences.append(f'{condition(clock["cancel"])} clears both the count and the output.')
    elif clock["cancel"]:
        sentences.append(f'The controller ignores {config["signals"][clock["cancel"]]["field"]}.')
    return escape(" ".join(sentences))


def _constraints(result, config):
    if not result["release_bounds"]:
        return
    spec = config["signals"][config["memory"]["trigger"]]
    yield ('<h2>What constrains the release threshold?</h2><section><p>These necessary bounds use the trigger '
           'and consecutive output readings. Other thresholds within the bounds may also fit.</p>')
    for bounds in result["release_bounds"]:
        yield (f'<article class="ok"><strong>{escape(_bounds(bounds))} {escape(spec["unit"])}</strong>'
               f'<small>Applies to {", ".join(bounds["rules"])}</small>')
        for key in ("strict", "inclusive"):
            ref = bounds[key]
            if not ref:
                continue
            if "run" not in ref:
                yield '<p>The profile puts the release threshold outside the trigger.</p>'
                continue
            action = "stayed on" if key == "strict" else "switched off"
            lines = ", ".join(map(str, ref["lines"]))
            yield (f'<p>{ref["run"]} · tick {ref["tick"]} · output {action} '
                   f'(lines {ref["before"]} and {ref["after"]}). '
                   f'{escape(spec["field"])} at line {lines} sets the bound of {ref["value"]} '
                   f'{escape(spec["unit"])}.</p>')
        yield '</article>'
    yield '</section>'


def _result(score):
    if failure := score.get("failure"):
        why = " after earlier observations" if failure["conditional"] else ""
        return (f'<span class="bad">Predicted {failure["predicted"]}{why}, saw {failure["observed"]}</span>'
                f'<small>{failure["run"]} · tick {failure["tick"]} · line {failure["line"]}</small>')
    low, high = score["matched"]
    return f'{score["state"].capitalize()}<small>{low} low · {high} high · {score["unknown"]} uncertain</small>'


def _scores(report, rules):
    yield '<div class="scroll"><table><thead><tr><th>Controller</th><th>Training</th>'
    if "holdout" in report:
        yield '<th>Held out</th>'
    yield '</tr></thead><tbody>'
    for rule in rules:
        key = rule["id"]
        score = report["fit"]["scores"][key]
        test = report.get("holdout", {}).get("scores", {}).get(key)
        style = ' class="hit"' if (test or score)["state"] == "supported" else ""
        yield f'<tr{style}><td><b>{key}</b> · {escape(rule["expression"])}</td><td>{_result(score)}</td>'
        if "holdout" in report:
            yield f'<td>{_result(test) if test else "Excluded in training"}</td>'
        yield '</tr>'
    yield '</tbody></table></div>'


def _schedule(report):
    yield ('<h2>Trace each decision</h2><p>Each tick lists the possible input events and the original frame lines. '
           'Responses appear under the most recent evaluation. An empty cell supplies no output evidence.</p>')
    config = report["recordings"]["config"]
    for key, event in config["memory"]["events"].items():
        values = ", ".join(f'{escape(config["signals"][name]["field"])} = {value}'
                           for name, value in event["values"].items())
        yield f'<small><code>{key}</code> · example {values}</small>'
    for run in report["schedules"][:20]:
        yield (f'<details><summary>{run["id"]} · {len(run["ticks"])} ticks · {len(run["skipped"])} '
               'inactive or pre-clock responses</summary><div class="body scroll"><table><thead>'
               '<tr><th>Tick</th><th>Time (µs)</th><th>Events</th><th>Input lines</th>'
               '<th>Measured output</th></tr></thead><tbody>')
        for i, tick in enumerate(run["ticks"][:200], 1):
            sources = "<br>".join(f'{escape(k)} · {", ".join(map(str, v)) or "no rows"}'
                                   for k, v in tick["inputs"].items())
            samples = "<br>".join(f'{r["observed"]} · line {r["line"]} at {r["us"]:,} µs'
                                   for r in tick["responses"][:8])
            style = ' class="bad"' if len(tick["events"]) > 1 else ""
            yield (f'<tr><th>{i}</th><td>{tick["us"]:,}</td><td{style}>{", ".join(tick["events"])}</td>'
                   f'<td>{sources}</td><td>{samples}</td></tr>')
        yield '</tbody></table></div></details>'
    yield '<small>Showing up to 20 runs, 200 ticks per run and 8 readings per tick. The JSON contains all rows.</small>'


def _page(report):
    data = report["recordings"]
    config = data["config"]
    clock = config["memory"]
    final = report.get("holdout", report["fit"])
    fit, search = report["fit"], report["search"]
    ambiguous = sum(len(t["events"]) > 1 for r in report["schedules"] for t in r["ticks"])
    yield ('<!doctype html><html lang="en"><meta charset="utf-8">'
           '<meta name="viewport" content="width=device-width,initial-scale=1">'
           '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'">'
           f'<title>Grap · Controller memory</title><style>{_STYLE}{signal_review._CSS}{_CSS}</style><main><header>'
           f'<div class="kicker">Grap · Controller memory</div><h1>{_title(report)}</h1>'
           f'<p>{escape(config["signals"]["response"]["signal"])} · evaluation every {clock["period_us"]:,} µs '
           f'· first tick {clock["phase_us"]:,} µs from reset</p></header><div class="stats">')
    for count, label in ((len(report["rules"]), "Controllers tested"), (len(fit["possible"]), "After training"),
                         (len(final["possible"]), "Still possible"), (ambiguous, "Ticks with uncertain input")):
        yield f'<div><strong>{count}</strong>{label}</div>'
    yield '</div>'
    if report["state"] == "single":
        rule = next(r for r in report["rules"] if r["id"] == final["possible"][0])
        yield f'<section class="meta"><b>{rule["id"]}</b> · {_interpret(rule, config)}</section>'
    if ambiguous:
        yield ('<section class="note">Uncertain ticks branch into all compatible input events. '
               'An earlier observation may rule out a branch. Only predictions forced by inputs alone '
               'count toward support.</section>')
    yield f'<h2>Experiment from training</h2><section><b>{_search_text(search)}</b>'
    yield from _matrix(report)
    yield '</section>'
    yield from _constraints(final, config)
    yield '<h2>Which controllers fit?</h2><section>'
    remaining = [r for r in report["rules"] if r["id"] in fit["possible"]]
    if remaining:
        yield from _scores(report, remaining)
    excluded = [r for r in report["rules"] if r["id"] not in fit["possible"]]
    if excluded:
        yield f'<details><summary>{len(excluded)} excluded during training</summary>'
        yield from _scores(report, excluded)
        yield '</details>'
    yield ('<p class="sub">Support requires forced low and high readings in each split. A contradiction '
           'excludes the controller when no continuous history remains. Qualification time assumes '
           'uninterrupted triggering. Other schedules and controller designs may fit.</p>')
    if fit.get("rust_checks"):
        yield (f'<p><a href="controllers.rs">Rust controllers</a> · {fit["rust_checks"]} known training '
               'ticks with observations per controller. The caller must enforce the clock.</p>')
    yield '</section>'
    yield from _schedule(report)
    yield from signal_review._timelines(data)
    yield from signal_review._sources(data)


def render(report):
    return "".join(_page(report))
