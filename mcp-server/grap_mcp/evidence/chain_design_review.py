"""Offline review and machine-readable exports for the finite schedule search."""

import csv
from html import escape
from io import StringIO
import json

from .chain_format import ms
from .chain_resource_review import _test


_GOALS = {"edits": "fewest edits", "cpu_us_per_s": "least CPU time", "bus_us_per_s": "least bus time",
          "worst_us": "shortest worst response"}
_REASONS = {"phase": "Phase outside period", "priority": "Priority conflict", "load": "Load limit",
            "deadline": "End-to-end deadline", "job": "Job deadline", "regression": "Same input slower"}


def _verdict(data):
    if data["state"] == "infeasible":
        return "No design in this grid meets all limits."
    if data["state"] != "complete":
        return "No recommendation. " + data["reason"]
    choice = data["choice"]["id"]
    row = data["designs"][choice - 1]
    return (f'D{choice} · worst response {ms(row["worst_us"])} ms · '
            f'{ms(data["request"]["deadline_us"] - row["worst_us"])} ms margin')


def _value(key, value):
    return f"{ms(value)} ms" if key.endswith("_us") else str(value)


def _label(key):
    section, name, field = key.split(".")
    if section == "frames":
        name += " frame"
    return f'{name} {"CPU" if field == "cpu" else field.removesuffix("_us")}'


def _change(edit):
    old = " or ".join(_value(edit["key"], v) for v in edit["before"])
    return f'{_label(edit["key"])} · {old} → {_value(edit["key"], edit["after"])}'


def _result(row):
    if row["state"] == "feasible":
        return f'Still feasible · worst {ms(row["worst_us"])} ms'
    detail = row["detail"]
    if row["state"] == "deadline":
        detail = f'Response takes {ms(row["response_us"])} ms'
    elif row["state"] == "job":
        detail = f'{row["job"]} misses its deadline by {ms(-row["margin_us"])} ms'
    elif row["state"] == "regression":
        detail = f'Same input delayed by {ms(row["delay_increase_us"])} ms'
    return " · ".join(filter(None, (row.get("chain"), detail)))


def _limits(data, row):
    allowed = data["request"].get("max_regression_us", 0)
    if "delta_us" in row:
        lo, hi = row["delta_us"]
        yield f'Same input, selected minus original · {ms(lo)} to {ms(hi)} ms'
    if allowed is not None:
        yield f'Maximum allowed delay increase · {ms(allowed)} ms'
    else:
        yield 'No limit on delay increases for individual inputs'


def summary(data):
    yield f'  Architecture search  {len(data["designs"])} of {data["count"]} checked, ' \
          f'{data.get("counts", {}).get("feasible", 0)} feasible'
    yield "  " + _verdict(data)
    if choice := data.get("choice"):
        for edit in choice["changes"]:
            yield "    " + _change(edit)
        yield "  " + " · ".join(_limits(data, data["designs"][choice["id"] - 1]))
        if "test" in choice:
            yield "  Bench test  " + _test(choice["test"])
        yield "  All designs in designs.csv · replay the selection with --synthesize chosen-design.json"


def selected(report):
    choice = report.get("synthesis", {}).get("choice")
    if choice:
        return json.dumps(choice["settings"], indent=2, allow_nan=False) + "\n"


def export(report):
    if "synthesis" not in report:
        return None
    data = report["synthesis"]
    points = {i: rank for rank, group in enumerate(data["frontier"], 1) for i in group}
    chosen = data.get("choice", {}).get("id")
    stream = StringIO()
    writer = csv.writer(stream, lineterminator="\n")
    fields = ("edits", "cpu_us_per_s", "bus_us_per_s", "worst_us")
    writer.writerow(["design", "state", "selected", "frontier_group", *data["axes"], *fields,
                     "margin_us", "delta_min_us", "delta_max_us", "cases", "failed_chain", "first_failure"])
    for row in data["designs"]:
        i = row["id"]
        margin = data["request"]["deadline_us"] - row["worst_us"] if "worst_us" in row else None
        writer.writerow([f"D{i}", row["state"], int(chosen == i), points.get(i), *row["values"],
                         *(row.get(field) for field in fields), margin, *row.get("delta_us", ["", ""]),
                         row.get("cases"), row.get("chain"), row.get("detail")])
    return stream.getvalue()


def _changes(data, choice):
    if not choice["changes"]:
        yield '<p>The current settings already meet the requested limits.</p>'
        return
    yield ('<div class="scroll"><table><thead><tr><th>Selected change</th>'
           '<th>Restore only this setting</th></tr></thead><tbody>')
    for edit in choice["changes"]:
        detail = "Original value outside the grid or different across chains"
        if i := edit.get("undo"):
            detail = f'D{i} · {escape(_result(data["designs"][i - 1]))}'
        yield f'<tr><th>{_change(edit)}</th><td>{detail}</td></tr>'
    yield '</tbody></table></div>'


def _tradeoffs(data):
    groups = data["frontier"]
    yield ('<h3>Trade-offs</h3><p>For each design here, no other feasible design improves one objective '
           'without worsening another. Grid order breaks ties.</p>'
           '<div class="scroll"><table><thead><tr><th>Design</th><th>Edits</th>'
           '<th>CPU (ms/s)</th><th>Bus (ms/s)</th><th>Worst (ms)</th>'
           '<th>Differences from the selection</th></tr></thead><tbody>')
    first = data["designs"][groups[0][0] - 1]
    for group in groups[:12]:
        for i in group[:4]:
            row = data["designs"][i - 1]
            delta = [f'{_label(k)} {_value(k, b)}' for k, a, b in zip(data["axes"], first["values"], row["values"])
                     if a != b]
            style = ' class="hit"' if row is first else ""
            tie = "<small>Tied</small>" if i != group[0] else ""
            yield (f'<tr{style}><th>D{i}{tie}</th><td>{row["edits"]}</td>'
                   f'<td>{row["cpu_us_per_s"] / 1000:,.6g}</td><td>{row["bus_us_per_s"] / 1000:,.6g}</td>'
                   f'<td>{ms(row["worst_us"])}</td><td>{", ".join(delta) or "Selected settings"}</td></tr>')
    yield ('</tbody></table></div><p class="sub">Demand includes background work and is summed across devices. '
           'Showing up to four designs per score and twelve scores. The CSV lists all designs.</p>')


def _loads(choice, request):
    loads = {}
    for case in choice["cases"]:
        for device, load in case["schedule"]["loads"].items():
            loads[device] = max(loads.get(device, 0), load * 100)
    caps = request.get("max_load_pct", {})
    return " · ".join(f'{name} {load:.5g}% (limit {caps.get(name, 100):g}%)' for name, load in sorted(loads.items()))


def _bars(baseline, chosen, target):
    scale = max(baseline, target)
    for name, value in (("Original", baseline), ("Selected", chosen)):
        color = "#ba5721" if value > target else "#12766d"
        yield (f'<div class="track"><b>{name}<small>{ms(value)} ms</small></b>'
               '<div style="background:#edf2f5;position:relative;height:21px">'
               f'<div style="width:{100 * value / scale:.5f}%;height:100%;background:{color}"></div>'
               f'<i style="position:absolute;top:-3px;height:27px;border-left:2px solid #142738;'
               f'left:{100 * target / scale:.5f}%"></i></div></div>')


def section(report):
    data = report["synthesis"]
    count = data.get("counts", {})
    target = data["request"]["deadline_us"]
    yield ('<h2 id="synthesis">Architecture search</h2><section>'
           f'<p class="meta"><b>{escape(_verdict(data))}</b></p>'
           f'<p>Checked {len(data["designs"])} of {data["count"]} combinations. '
           f'{count.get("feasible", 0)} meet all limits, including the {ms(target)} ms deadline. '
           f'Preference order · {" → ".join(_GOALS[g] for g in data["objectives"])}.</p>')
    if choice := data.get("choice"):
        baseline = report["resources"]["baseline"].get("worst_us")
        row = data["designs"][choice["id"] - 1]
        if baseline is not None:
            yield from _bars(baseline, row["worst_us"], target)
        yield (f'<p>{" · ".join(_limits(data, row))}</p>'
               f'<p>Highest utilization across cases · {_loads(choice, data["request"])}</p>')
        yield from _changes(data, choice)
        yield from _tradeoffs(data)
        if "test" in choice:
            yield (f'<h3>Test D{choice["id"]}</h3><p>Use separate reset runs. All times start at reset. '
                   f'{_test(choice["test"])}</p>')
        yield '<a href="chosen-design.json">Replay the selected settings</a> · '
    yield '<a href="designs.csv">Download the search results</a>'
    reasons = [(label, count[k]) for k, label in _REASONS.items() if count.get(k)]
    if reasons:
        yield ('<p class="sub">First failed check per rejected design · '
               + " · ".join(f"{label} {n}" for label, n in reasons) + '.</p>')
    yield ('<p class="sub">Predictions cover the stated grid and the surviving timing models. '
           'Execution costs, wiring and message loss stay fixed.</p></section>')
