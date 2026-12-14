"""Portable task-chain reviews, delay classes and bench worksheets."""

import csv
from html import escape
from io import StringIO

from . import chain_change_review, chain_design_review, chain_resource_review, signal_review
from .chain_format import ms as _number, policy as _policy, span as _span
from .review import _STYLE
from .signal_capture import RESPONSE


_CSS = """
td,th{font-variant-numeric:tabular-nums}
.route{font-weight:600;color:#164660}.time{font-variant-numeric:tabular-nums;white-space:nowrap}
.bar{display:flex;height:34px;background:#edf2f5;border-radius:6px;overflow:hidden}
.bar div{display:flex;align-items:center;justify-content:center;overflow:hidden;white-space:nowrap;
color:white;font-size:13px;font-weight:650}.barblock{margin:12px 0}
.axis small{font-variant-numeric:tabular-nums}.rowtitle{margin:8px 0 4px;font-weight:600}
.legend{display:flex;flex-wrap:wrap;gap:6px 16px;margin-top:8px;font-size:13px}
.legend span{border-left:11px solid;padding-left:6px}
table{min-width:740px}tbody th{min-width:6rem}
@media(max-width:720px){.stats div{flex-basis:calc(50% - 6px);padding:10px 12px}
.bar div{font-size:11px}.bar div span{display:none}}
"""
_COLORS = ("#27617f", "#63509a", "#11776e", "#a14b1c", "#40558b", "#6a576a", "#506678")


def _source(us):
    return "Reset value" if us is None else f"Input at {_number(us)} ms"


def _route(rule):
    return " → ".join(s["name"] for s in rule["stages"])


def _has_delivery(report):
    return any("delivery" in s for s in report["recordings"]["config"]["chain"]["stages"])


def _startup(plan):
    for group in plan.get("startup_only", []):
        yield (f'{", ".join(group["rules"])} agree at the endpoint for every input from '
               f'{_number(group["same_from_us"])} ms onward. Their last distinguishing window '
               f'is {_span(group["last_difference_us"])} ms after reset.')


def _title(result):
    if result["state"] == "single":
        return f'One task chain remains · {result["possible"][0]}'
    if result["state"] == "refuted":
        return "Every proposed chain conflicts with the recordings"
    if result["state"] == "insufficient":
        return "Insufficient evidence for both output levels"
    return f'{len(result["possible"])} task chains remain possible'


def _groups(plan):
    return [group for group in plan.get("endpoint", []) if len(group) > 1]


def _next_reading(report):
    """Rank the frozen readings by access cost and then by worst-case survivors."""
    keys = report.get("holdout", report["fit"])["possible"]
    options = []
    for trial in report["plan"]["experiments"]:
        for reading in trial["readings"]:
            high = sum(reading["predicted"][key] for key in keys)
            if 0 < high < len(keys):
                cost = (reading["channel"] != RESPONSE, not reading["mapped"], max(high, len(keys) - high))
                options.append((cost, trial, reading))
    if options:
        _, trial, reading = min(options, key=lambda item: item[0])
        channel = reading["channel"]
        action = f"Read {channel}" if reading["mapped"] else f"Instrument {channel}"
        if trial["edge_us"] == [0, 0]:
            return (f'{reading["id"]} · Hold the input predicate at 1 from reset. '
                    f'{action} at {_span(reading["read_us"])} ms after reset.')
        return (f'{reading["id"]} · Switch the input predicate from 0 to 1 at {_span(trial["edge_us"])} ms. '
                f'{action} at {_span(reading["read_us"])} ms. Both times start at reset.')


def summary(report):
    result = report.get("holdout", report["fit"])
    lines = [_title(result), f'  Training  {len(report["fit"]["possible"])} of {len(report["rules"])} possible']
    for group in _groups(report["plan"])[:8]:
        lines.append(f'  Same endpoint for every input  {", ".join(group)}')
    lines.extend(f"  Startup only  {message}" for message in _startup(report["plan"]))
    if suggestion := _next_reading(report):
        lines.append(f"  Next measurement  {suggestion}")
    if report["plan"]["state"] == "limited":
        lines.append("  Comparison budget reached. Some differences may be unresolved.")
    for rule in report["rules"]:
        if rule["id"] in result["possible"][:10]:
            latency = rule["latency"]
            bounds = _span(latency["range_us"]) + " ms" if "range_us" in latency else "cycle limit reached"
            policies = [f'{s["name"]} → {r["name"]} · {_policy(s)}'
                        for s, r in zip(rule["stages"], rule["stages"][1:]) if "delivery" in s]
            detail = f'  {", ".join(policies)}' if policies else ""
            lines.append(f'  {rule["id"]}  {_route(rule)}  step response {bounds}{detail}')
    for trial in report["plan"]["experiments"][:10]:
        change = ("start high at reset and hold" if trial["edge_us"] == [0, 0] else
                  f'change input at {_span(trial["edge_us"])} ms')
        lines.append(f'  {trial["id"]}  {change}')
        for q in trial["readings"]:
            label = q["channel"] if q["mapped"] else "Instrument " + q["channel"]
            lines.append(f'    {label} at {_span(q["read_us"])} ms')
    if len(report["plan"]["experiments"]) > 10:
        lines.append("  Further steps in experiments.csv")
    if report["plan"].get("controls"):
        lines.append("  The worksheet includes steady inputs to cover missing endpoint levels.")
    if "what_if" in report:
        if "resources" in report:
            lines.append("  Timing only, before CPU and bus scheduling")
        lines.extend(chain_change_review.summary(report["what_if"]))
    if "resources" in report:
        lines.extend(chain_resource_review.summary(report["resources"], search="synthesis" in report))
    if "synthesis" in report:
        lines.extend(chain_design_review.summary(report["synthesis"]))
    return "\n".join(lines).replace("→", "->").replace("–", "-").replace("·", "-")


def chains_csv(report):
    stream = StringIO()
    writer = csv.writer(stream, lineterminator="\n")
    policies = ["kind", "capacity", "overflow", "writes", "every", "offset"] if _has_delivery(report) else []
    extra = ["worst_refresh_us", "steady_from_us"] if policies else []
    writer.writerow(["chain", "training", "holdout", "step_min_us", "step_max_us", "position",
                     "stage", "period_us", "phase_us", "transfer_min_us", "transfer_max_us", "observe",
                     "best_span_us", "worst_span_us", "worst_wait_min_us", "worst_wait_max_us",
                     *(f"delivery_{k}" for k in policies), *extra])
    for rule in report["rules"]:
        key = rule["id"]
        test = report.get("holdout", {}).get("scores", {}).get(key, {})
        latency = rule.get("latency", {})
        timing = latency.get("range_us", ["", ""])
        for i, stage in enumerate(rule["stages"], 1):
            spans = [""] * 4
            refresh = ""
            if "worst_path" in latency:
                worst = latency["worst_path"][i - 1]
                spans = [latency["best_path"][i - 1]["span_us"], worst["span_us"], *worst["wait_us"]]
                refresh = worst.get("refresh_us", 0)
            policy = stage.get("delivery", {"kind": "latest"} if i < len(rule["stages"]) else {})
            details = [refresh, latency.get("steady_from_us", "")] if policies else []
            writer.writerow([key, report["fit"]["scores"][key]["state"], test.get("state", ""), *timing, i,
                             stage["name"], stage["period_us"], stage["phase_us"], *stage["transfer_us"],
                             stage["observe"] or "", *spans, *(policy.get(k, "") for k in policies), *details])
    return stream.getvalue()


def experiments_csv(report, *, blind=False):
    stream = StringIO()
    writer = csv.writer(stream, lineterminator="\n")
    chain = report["recordings"]["config"]["chain"]
    keys = report["fit"]["possible"]
    extras = ["observed", "source_line"] if blind else [f"predicted_{k}" for k in keys]
    include_sources = not blind and _has_delivery(report)
    if include_sources:
        extras.extend(f"source_us_{k}" for k in keys)
    writer.writerow(["run", "reading", "input", "before", "after", "change_from_us", "change_through_us",
                     "observe", "mapped", "read_from_us", "read_through_us", *extras])
    for trial in report["plan"]["experiments"]:
        for row in trial["readings"]:
            values = ["", ""] if blind else [row["predicted"][key] for key in keys]
            if include_sources:
                values.extend(row["sources"][k] if row["sources"][k] is not None else "reset" for k in keys)
            before, after = chain["levels"]
            if trial["edge_us"] == [0, 0]:
                before = after
            writer.writerow([trial["id"], row["id"], chain["input"], before, after, *trial["edge_us"],
                             row["channel"], int(row["mapped"]), *row["read_us"], *values])
    for control in report["plan"].get("controls", []):
        level = control["level"]
        value = chain["levels"][level]
        values = ["", ""] if blind else [level] * len(keys)
        if include_sources:
            values.extend([""] * len(keys))
        writer.writerow([control["id"], "control", chain["input"], value, value, "", "",
                         RESPONSE, 1, control["read_from_us"], "", *values])
    return stream.getvalue()


def _screening(report):
    show_sources = _has_delivery(report)
    yield ('<h2>Which routes fit?</h2><section><div class="scroll"><table><thead><tr>'
           '<th>Route and task periods (ms)</th><th>Transfer after each task (ms)</th>'
           '<th>Step response (ms)</th><th>Evidence</th></tr></thead><tbody>')
    for rule in report["rules"]:
        key, stages = rule["id"], rule["stages"]
        fit = report["fit"]["scores"][key]
        test = report.get("holdout", {}).get("scores", {}).get(key)
        latest = test or fit
        style = ' class="hit"' if latest["state"] == "supported" else ""
        transfers = [f'{s["name"]} · {_span(s["transfer_us"])}' +
                     (f'<small>{_policy(s)}</small>' if "delivery" in s else "")
                     for s in stages if s["transfer_us"][1] or "delivery" in s]
        periods = " → ".join(_number(s["period_us"]) for s in stages)
        phases = " → ".join(_number(s["phase_us"]) for s in stages)
        yield (f'<tr{style}><td><b>{key}</b> · <span class="route">{_route(rule)}</span>'
               f'<small>Periods {periods}</small><small>Phases {phases}</small></td>'
               f'<td>{"<br>".join(transfers) or "Immediate"}</td>')
        latency = rule.get("latency")
        timing = "Excluded" if not latency else _span(latency["range_us"]) if latency["state"] == "exact" else "Limited"
        yield f'<td class="time">{timing}</td><td>'
        if row := latest.get("failure"):
            reason = f'predicted {row["predicted"]}, observed {row["observed"]}'
            if conflict := latest.get("conflict"):
                reason = f'conflicts with line {conflict["line"]} on the same input sample'
            elif show_sources:
                reason = f'{_source(row["source_us"])} · {reason}'
            yield (f'<b class="bad">Refuted</b><small>{row["run"]} line {row["line"]} · {row["channel"]}'
                   f' · {reason}</small>')
        else:
            low, high = latest["matched"]
            label = "Held out" if test else "Training"
            yield (f'<b>{latest["state"].capitalize()}</b><small>{label} · {low} low · {high} high</small>'
                   f'<small>{latest["unknown"]} uncertain · {latest["reset_readings"]} before first delivery</small>')
        yield '</td></tr>'
    yield ('</tbody></table></div><p class="sub">Step response covers every onset phase for a persistent change. '
           'Support requires known low and high readings at the endpoint in each split. '
           'Transfer intervals cover all compatible integer delays in the class.</p>'
           '<a href="task-chains.csv">All candidates and task parameters</a></section>')


def _equivalence(report):
    plan = report["plan"]
    if plan["state"] == "unneeded":
        return
    yield '<h2>What can the endpoint reveal?</h2><section>'
    if "endpoint" not in plan:
        yield 'The common schedule exceeded the comparison budget. Equivalence is unresolved.</section>'
        return
    if "startup_only" in plan:
        yield (f'<p>Grap compared startup and a full {_number(plan["cycle_us"])} ms repeating schedule '
               'of the training survivors.</p>')
        for message in _startup(plan):
            yield f'<p class="meta"><b>Startup only</b> · {message}</p>'
    else:
        yield (f'<p>Grap compared source sample times throughout the {_number(plan["cycle_us"])} ms '
               'repeating schedule of the training survivors.</p>')
    for group in _groups(plan):
        yield (f'<p class="meta"><b>{", ".join(group)}</b> use the same input sample for every endpoint '
               'reading. No input waveform can distinguish them at the endpoint under this model.</p>')
    if not _groups(plan):
        yield '<p>Every pair can be distinguished at the endpoint.</p>'
    for group in plan.get("instrumented", []):
        if len(group) > 1:
            yield (f'<p>{", ".join(group)} agree at all stages present in every training survivor. '
                   'Check the presence of optional tasks separately.</p>')
    if plan["state"] == "limited":
        yield '<p>Further comparisons exceeded the budget. The completed comparisons still apply.</p>'
    if plan["selection"] == "refinement":
        yield '<p>Grap split the remaining groups in stages. A shorter experiment list may also work.</p>'
    yield '</section>'


def _predictions(reading, bit, show_sources):
    keys = [key for key, predicted in reading["predicted"].items() if predicted == bit]
    if not show_sources:
        return ", ".join(keys)
    groups = {}
    for key in keys:
        groups.setdefault(reading["sources"][key], []).append(key)
    return "".join(f'{", ".join(group)}<small>{_source(us)}</small>' for us, group in groups.items())


def _experiments(report):
    trials = report["plan"]["experiments"]
    if not trials:
        return
    config = report["recordings"]["config"]
    chain = config["chain"]
    name = config["signals"][chain["input"]]
    before, after = chain["levels"]
    show_sources = _has_delivery(report)
    yield '<h2 id="steps">Distinguishing experiments</h2><section>'
    initial = any(t["edge_us"] == [0, 0] for t in trials)
    if initial:
        yield (f'<p>For a run marked <b>Start high</b>, set {escape(name["signal"])} to '
               f'{after} {escape(name["unit"])} at reset and hold it. High means predicate 1.</p>')
    prefix = "For all other runs, switch" if initial else "Start each run from reset. Switch"
    if not initial or len(trials) > 1:
        yield (f'<p>{prefix} {escape(name["signal"])} from {before} to {after} '
               f'{escape(name["unit"])} once in the change window. Hold through all readouts. '
               'Values in the same predicate bands give the same predictions.</p>')
    yield ('<div class="scroll"><table><thead><tr><th>Run · change (ms)</th><th>Read (ms)</th>'
           '<th>Predict 0</th><th>Predict 1</th><th>Held-out readings</th></tr></thead><tbody>')
    for trial in trials:
        for reading in trial["readings"]:
            signal = config["signals"].get(reading["channel"], {}).get("signal")
            label = escape(signal) if signal else "Instrument " + reading["channel"]
            change = "Start high" if trial["edge_us"] == [0, 0] else _span(trial["edge_us"])
            yield (f'<tr><td>{reading["id"]} · {change}</td>'
                   f'<td><b>{label}</b><small>{_span(reading["read_us"])}</small></td>')
            for bit in (0, 1):
                yield f'<td>{_predictions(reading, bit, show_sources)}</td>'
            hits = report.get("holdout", {}).get("observations", {}).get(reading["id"], [])
            text = "<br>".join(f'<b>{r["observed"]}</b> · {r["run"]} line {r["line"]}' for r in hits[:6])
            yield f'<td>{text or "Open"}</td></tr>'
    stimulus = ("with the specified initial level and any rise inside the change window." if initial else
                "with one rise bracketed inside the change window.")
    yield ('</tbody></table></div><p class="sub">Times run from reset. Readings with the same run number '
           'share a step. Credit requires coverage from reset through that reading, '
           f'{stimulus} All measured rows still test the routes.</p>')
    if controls := report["plan"].get("controls"):
        yield ('<h3>Control readings</h3><p>Steps alone can miss an endpoint level. '
               'Use these separate runs if the recordings lack matching low or high readings.</p>')
        for control in controls:
            value = chain["levels"][control["level"]]
            yield (f'<p><b>{control["id"]}</b> · Hold {value} {escape(name["unit"])} from reset. '
                   f'Read the endpoint at or after {_number(control["read_from_us"])} ms '
                   f'for {", ".join(control["needed_by"])}.</p>')
    yield ('<div class="links"><a href="record.csv">Blank worksheet</a>'
           '<a href="experiments.csv">Predictions</a></div></section>')


def _bar(path, start, end, reaction):
    """Both paths share a time axis. Each segment ends when the named consumer runs."""
    def block(a, b, color, label):
        width = 100 * (b - a) / (end - start)
        title = f"{label} · {_number(b - a)} ms"
        duration = _number(b - a)
        text = f"<span>{label} ·&nbsp;</span>{duration} ms" if width >= 24 else duration if width >= 8 else ""
        return f'<div style="width:{width:.6f}%;background:{color}" title="{title}">{text}</div>'

    yield '<div class="bar">'
    at = start
    for i, stage in enumerate(path):
        if reaction and "refresh_us" in stage:
            yield block(at, at + stage["refresh_us"], "#946017", "Later write")
            at += stage["refresh_us"]
        if stage["us"] > at:
            if not reaction and i == 0:
                yield f'<span style="width:{100 * (stage["us"] - at) / (end - start):.6f}%"></span>'
            else:
                yield block(at, stage["us"], _COLORS[i], stage["stage"])
        at = stage["us"]
    if at < end:
        yield block(at, end, _COLORS[-1], "logger")
    yield '</div>'


def _journey(result):
    for key in result["supported"]:
        ref = next((r for r in result["scores"][key]["examples"] if r.get("reaction")), None)
        if ref:
            break
    else:
        return
    step = ref["reaction"]
    start, end = step["example_us"], ref["us"]
    action = "react" if step["previous_level"] == 0 else "deliver"
    yield (f'<h2>{_number(step["latency_us"])} ms to {action} · {_number(ref["age_us"])} ms sample age</h2>'
           f'<section><p><b>{key} · {ref["run"]} line {ref["line"]}</b> · '
           f'For a persistent change at {_number(start)} ms, the first delivery is at '
           f'{_number(step["path"][-1]["us"])} ms. The logger reads at {_number(end)} ms. '
           f'The value it sees uses the sample from {_number(ref["source_us"])} ms.</p>')
    if step["previous_level"] == 1:
        yield '<p class="meta">The endpoint was already high. The intervening low pulse never reached it.</p>'
    elif step["previous_level"] is None:
        yield '<p class="meta">The previous endpoint level is unknown. This delivery may be a refresh.</p>'
    if step["onset_us"][0] != start or step["constraints"]:
        yield (f'<p class="meta">A single step can start at {_span(step["onset_us"])} ms. '
               f'The arrival window is {_span(step["arrival_us"])} ms. This example uses the latest onset.</p>')
    for bound in step["constraints"]:
        yield (f'<p>{bound["channel"]} on line {bound["line"]} requires input {bound["observed"]} '
               f'at {_number(bound["source_us"])} ms.</p>')
    for sender, receiver in zip(step["path"], step["path"][1:]):
        if "skipped" in receiver:
            yield (f'<p class="meta">The first {sender["stage"]} write at {_number(sender["us"])} ms '
                   f'was {receiver["skipped"]}. The {receiver["stage"]} task picked the write at '
                   f'{_number(receiver["inbox"]["write_us"])} ms, {_number(receiver["refresh_us"])} ms later.</p>')
    refresh = any("refresh_us" in hop for hop in step["path"])
    if end > start:
        yield '<div class="scroll"><div class="barblock">'
        for label, item in (("First delivery", step), ("Selected sample", ref)):
            yield f'<div class="rowtitle">{label}</div>'
            yield from _bar(item["path"], start, end, item is step)
        yield f'<div class="axis"><small>{_number(start)} ms</small><small>{_number(end)} ms</small></div>'
        yield '<div class="legend">'
        for i, stage in enumerate(step["path"]):
            yield f'<span style="border-color:{_COLORS[i]}">{stage["stage"]}</span>'
        if refresh:
            yield '<span style="border-color:#946017">Until later write</span>'
        yield f'<span style="border-color:{_COLORS[-1]}">logger</span></div></div></div>'
    extra = '<th>Until later write (ms)</th>' if refresh else ""
    yield ('<div class="scroll"><table><thead><tr><th>Task</th><th>First delivery (ms)</th>'
           f'{extra}<th>Incoming transfer (ms)</th><th>Wait for first delivery (ms)</th>'
           '<th>Selected update (ms)</th><th>Wait for selected update (ms)</th></tr></thead><tbody>')
    for first, last in zip(step["path"], ref["path"], strict=True):
        wait = _span(last["wait_us"]) if "wait_us" in last else "—"
        extra = f'<td>{_number(first.get("refresh_us", 0))}</td>' if refresh else ""
        yield (f'<tr><th>{last["stage"]}</th><td>{_number(first["us"])}</td>{extra}'
               f'<td>{_span(first["transfer_us"])}</td><td>{_span(first["wait_us"])}</td>'
               f'<td>{_number(last["us"])}</td><td>{wait}</td></tr>')
    yield ('</tbody></table></div><p class="sub">Transfer and wait share one fixed interval. '
           'Each extra microsecond in transit removes one microsecond of waiting. '
           f'Input edge on lines {step["lines"][0]} and {step["lines"][1]}. '
           f'Selected input on line(s) {", ".join(map(str, ref["input_lines"]))}.</p></section>')


def _inboxes(report, result):
    """Distinguish observations from message counts implied by each surviving rule."""
    if not _has_delivery(report):
        return
    examples = []
    for rule in report["rules"]:
        key = rule["id"]
        if key not in result["possible"]:
            continue
        refs = result["scores"][key]["examples"]
        ref = next((r for r in refs if r["channel"] == RESPONSE and r["observed"]), None)
        if ref:
            for sender, hop in zip(rule["stages"], ref["path"][1:]):
                if "inbox" in hop:
                    examples.append((key, ref, sender, hop))
    if not examples:
        return
    yield ('<h2>Which write did the receiver use?</h2><section>'
           '<p>Each row traces a confirmed high reading. The model infers the inbox contents '
           'at the poll that supplied that reading.</p><div class="scroll"><table><thead><tr>'
           '<th>Chain and measurement</th><th>Receiver · poll (ms)</th><th>Write used (ms)</th>'
           '<th>Behind latest (ms)</th><th>Offered</th><th>Dropped</th><th>Queued</th></tr></thead><tbody>')
    for key, ref, sender, hop in examples:
        inbox = hop["inbox"]
        yield (f'<tr><th>{key} · {ref["run"]} line {ref["line"]}<small>{_policy(sender)}</small></th>'
               f'<td>{hop["stage"]} · {_number(hop["us"])}</td><td>{_number(inbox["write_us"])}</td>'
               f'<td>{_number(inbox["behind_us"])}</td><td>{inbox["offered"]}</td>'
               f'<td>{inbox["dropped"]}</td><td>{inbox["pending"]}</td></tr>')
    yield ('</tbody></table></div><p class="sub">Offered counts writes due by the poll since reset. '
           'Dropped counts FIFO overflow or periodic loss. Queued counts items left after consumption. '
           'The age difference compares the chosen write with the newest one due, before losses.</p></section>')


def _latency(report, result):
    """Keep simultaneous bounds together so readers can add the elapsed times."""
    rules = [r for r in report["rules"] if r["id"] in result["possible"]
             and r["latency"]["state"] == "exact"]
    if not rules:
        return
    explanation = ('Elapsed time includes any wait for a later write, its transfer and the wait for the consumer.'
                   if _has_delivery(report) else
                   'Elapsed time includes the incoming transfer and the wait for that task.')
    yield ('<h2>Where does the time go?</h2><p>Each column follows one complete step from onset to '
           f'the final task. {explanation}</p>')
    for rule in rules:
        timing = rule["latency"]
        best, worst = timing["range_us"]
        fill = (f'. Startup is included. The path repeats from {_number(timing["steady_from_us"])} ms '
                f'every {_number(timing["cycle_us"])} ms' if "steady_from_us" in timing else
                f' in a {_number(timing["cycle_us"])} ms cycle')
        refresh = any("refresh_us" in hop for hop in timing["worst_path"])
        extra = '<th>Until later write (ms)</th>' if refresh else ""
        yield (f'<details{" open" if len(rules) == 1 else ""}><summary>{rule["id"]} · {_route(rule)} · '
               f'{_span(timing["range_us"])} ms</summary><div class="body">'
               f'<p>The fastest step begins at {_number(timing["best_onset_us"])} ms and the slowest '
               f'at {_number(timing["worst_onset_us"])} ms{fill}.</p>'
               '<div class="scroll"><table><thead><tr><th>Task</th><th>Fastest step (ms)</th>'
               f'<th>Slowest step (ms)</th>{extra}<th>Incoming transfer (ms)</th>'
               '<th>Wait on slowest step (ms)</th></tr></thead><tbody>')
        for fast, slow in zip(timing["best_path"], timing["worst_path"], strict=True):
            extra = f'<td>{_number(slow.get("refresh_us", 0))}</td>' if refresh else ""
            yield (f'<tr><th>{slow["stage"]}</th><td>{_number(fast["span_us"])}</td>'
                   f'<td>{_number(slow["span_us"])}</td>{extra}<td>{_span(slow["transfer_us"])}</td>'
                   f'<td>{_span(slow["wait_us"])}</td></tr>')
        yield (f'<tr class="hit"><th>Total</th><td>{_number(best)}</td><td>{_number(worst)}</td>'
               f'<td colspan="{3 if refresh else 2}">Excludes logger delay</td></tr></tbody></table></div>')
        if any(s["transfer_us"][0] != s["transfer_us"][1] for s in rule["stages"]):
            yield ('<p class="sub">Every delay in one interval gives each consumer tick the same input. '
                   'To separate travel time from waiting, timestamp departure and arrival of the same '
                   'message on a common clock.</p>')
        yield '</div></details>'


def _page(report):
    data = report["recordings"]
    result = report.get("holdout", report["fit"])
    name = data["config"]["signals"][RESPONSE]["signal"]
    model = ("Periodic tasks use the configured delivery policies." if _has_delivery(report) else
             "Periodic tasks read the latest delivered value.")
    yield ('<!doctype html><html lang="en"><meta charset="utf-8">'
           '<meta name="viewport" content="width=device-width,initial-scale=1">'
           '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'">'
           f'<title>Grap · Task chains</title><style>{_STYLE}{signal_review._CSS}{_CSS}</style><main><header>'
           f'<div class="kicker">Grap · Distributed execution</div><h1>{_title(result)}</h1>'
           f'<p>{escape(name)} · {model} '
           'Timing agreement alone cannot establish the architecture.</p></header><div class="stats">')
    gaps = sum(len(r["gaps"]) for r in data["runs"])
    for n, label in ((len(report["rules"]), "Task chains"), (len(report["fit"]["possible"]), "After training"),
                     (len(result["possible"]), "Still possible"), (gaps, "Gaps over the limit")):
        yield f'<div><strong>{n}</strong>{label}</div>'
    yield '</div>'
    if gaps or result["state"] == "insufficient":
        yield ('<section class="note">Check coverage. Missing input samples may keep a route open. '
               'Support needs known low and high readings at the endpoint in each split.</section>')
    if suggestion := _next_reading(report):
        yield f'<p class="meta"><b>Next measurement</b> · {suggestion} <a href="#steps">See predictions</a></p>'
    if "synthesis" in report:
        yield from chain_design_review.section(report)
    if "resources" in report:
        yield from chain_resource_review.section(report)
    if "what_if" in report:
        yield from chain_change_review.section(report)
    yield from _journey(result)
    yield from _inboxes(report, result)
    yield from _latency(report, result)
    yield from _equivalence(report)
    yield from _screening(report)
    yield from _experiments(report)
    yield from signal_review._timelines(data)
    yield from signal_review._sources(data)


def render(report):
    return "".join(_page(report))
