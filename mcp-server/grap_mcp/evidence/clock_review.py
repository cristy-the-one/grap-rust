"""Offline clock evidence, period versus phase plots and prediction-free worksheets."""

import csv
from html import escape
from io import StringIO

from . import clock_probe, signal_review
from .review import _STYLE


_CSS = """
.plots{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,385px),1fr));gap:16px;margin-top:8px}
.plots figure{margin:0;padding:12px;border:1px solid #dfe6ea;border-radius:8px}
.plots figcaption{font-weight:650;font-size:14px}
.plots svg{display:block;width:100%;max-width:680px;margin:auto}
td,th{font-variant-numeric:tabular-nums}
strong.value{color:#106855}section p:first-child{margin-top:0}
"""


def _interval(pair):
    low, high = pair
    return f"{low:,}" if low == high else f"{low:,}–{high:,}"


def _periods(result):
    return signal_review._ranges(clock_probe.ranges(result["periods"]))


def _title(result):
    if result["state"] == "refuted":
        return "No common clock fits within the jitter limit"
    if result["state"] == "insufficient":
        return "Clock candidates need more output evidence"
    count = len(result["envelope"]["periods"])
    if count == 1:
        return f'One possible period · {result["envelope"]["periods"][0]:,} µs'
    return f"{count:,} possible task periods"


def summary(report):
    lines = [_title(report.get("holdout", report["fit"]))]
    for key in ("fit", "holdout"):
        if key not in report:
            continue
        result = report[key]
        scope = "training" if key == "fit" else "combined"
        env = result["envelope"]
        periods = f'  periods {_periods(env)} us' if env["periods"] else ""
        lines.append(f'  {scope} at +/-{env["jitter_us"]} us  {env["possible"]:,} combinations, '
                     f'{env["supported"]:,} supported{periods}')
        if example := result.get("example"):
            tight = result.get("tight", env)
            unit = "combination" if tight["possible"] == 1 else "combinations"
            lines.append(f'    minimum +/-{result["minimum_us"]} us  {tight["possible"]:,} {unit}  '
                         f'example {example["rule"]}, period {example["period_us"]:,} us, '
                         f'phase {example["phase_us"]:,} us')
    probe = report["fit"]["probe"]
    if probe["state"] == "predicted":
        lines.append(f'  Probe readout at {_interval(probe["read_us"])} us from reset')
        for choice in probe["predictions"][:10]:
            lines.append(f'    period {_interval(choice["period_us"])} us predicts {choice["output"]}')
    return "\n".join(lines)


def bands_csv(report):
    stream = StringIO()
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerow(["recordings", "jitter_us", "period_us", "first_phase_us", "last_phase_us", "rule", "supported"])
    for key, label in (("fit", "training"), ("holdout", "combined")):
        if key not in report:
            continue
        for kind in ("envelope", "tight"):
            group = report[key].get(kind)
            if group:
                for row in group["bands"]:
                    writer.writerow([label, group["jitter_us"], row["period_us"], *row["phase_us"],
                                     row["rule"], int(row["supported"])])
    return stream.getvalue()


def experiments_csv(report, *, blind=False):
    probe = report["fit"]["probe"]
    config = report["recordings"]["config"]
    stream = StringIO()
    writer = csv.writer(stream, lineterminator="\n")
    columns = ["observed", "source_line"] if blind else [
        f'prediction_{p["period_us"][0]}_{p["period_us"][1]}_us' for p in probe["predictions"]]
    writer.writerow(["action", "from_us", "through_us", *(f"value_{n}" for n in config["inputs"]), *columns])
    for step in probe["steps"]:
        values = config["clock"]["events"][step["event"]]["values"]
        writer.writerow(["hold", step["low_us"], step["high_us"], *(values[n] for n in config["inputs"]),
                         *([""] * len(columns))])
    values = ["", ""] if blind else [item["output"] for item in probe["predictions"]]
    writer.writerow(["read", *probe["read_us"], *([""] * len(config["inputs"])), *values])
    return stream.getvalue()


def _plot(rows, group, example):
    a, b = group
    low = min(row["phase_us"][0] for row in rows)
    high = max(row["phase_us"][1] for row in rows)
    dx, dy = 402 / (b - a + 1), 132 / (high - low + 1)

    def x(period):
        return 101 + (period - a) * dx

    def y(phase):
        return 18 + (high - phase) * dy

    yield (f'<figure><figcaption>Period {_interval(group)} µs</figcaption>'
           '<svg viewBox="0 0 540 215" role="img" aria-label="Possible phase by period in microseconds">'
           '<rect x="101" y="18" width="402" height="132" fill="#eff4f6"/>')
    for axis in (0.25, 0.5, 0.75):
        yield (f'<path d="M101 {18 + axis * 132}h402 M{101 + axis * 402} 18v132" stroke="#d7e3e7"/>')
    for row in sorted(rows, key=lambda r: r["supported"]):
        start, stop = row["phase_us"]
        color = "#198176" if row["supported"] else "#d7a354"
        yield (f'<rect x="{x(row["period_us"]):.4f}" y="{y(stop):.4f}" width="{dx:.4f}" '
               f'height="{dy * (stop - start + 1):.4f}" fill="{color}" shape-rendering="crispEdges">'
               f'<title>{row["rule"]} · period {row["period_us"]:,} µs · phase {_interval(row["phase_us"])} µs'
               '</title></rect>')
    if a <= example["period_us"] <= b:
        yield (f'<circle cx="{x(example["period_us"]) + dx / 2:.4f}" cy="{y(example["phase_us"]) + dy / 2:.4f}" '
               'r="5" stroke="white" stroke-width="2" fill="#142f46"><title>Illustrative clock</title></circle>')
    yield '<g font-size="13" fill="#3b5568">'
    for phase in sorted({low, high}):
        yield f'<text x="92" y="{y(phase) + dy / 2 + 4}" text-anchor="end">{phase:,}</text>'
    for period in sorted({a, b}):
        yield f'<text x="{x(period) + dx / 2}" y="170" text-anchor="middle">{period:,}</text>'
    yield ('<text transform="translate(20 84) rotate(-90)" text-anchor="middle">Phase (µs)</text>'
           '<text x="302" y="196" text-anchor="middle">Period (µs)</text></g></svg></figure>')


def _possibilities(result):
    env = result["envelope"]
    groups = clock_probe.ranges(env["periods"])
    if not groups:
        return
    yield ('<h2>Which schedules fit?</h2><section>'
           f'<p>At ±{env["jitter_us"]:,} µs, a period and phase must work together with one controller '
           'across every run. Each phase is measured from reset.</p>')
    if len(groups) <= 6 and len(env["bands"]) <= 2000:
        yield '<div class="plots">'
        for a, b in groups:
            rows = [r for r in env["bands"] if a <= r["period_us"] <= b]
            yield from _plot(rows, (a, b), result["example"])
        yield ('</div><small>Teal means at least one supported controller. Amber marks unresolved combinations. '
               'The dot shows one replay at the smallest compatible jitter.</small>')
    yield '<p><a href="clock-bands.csv">All period, phase and controller combinations</a></p></section>'


def _probe(report):
    probe = report["fit"]["probe"]
    if probe["state"] != "predicted":
        if probe["state"] != "unneeded":
            cause = ("Planning limit reached." if probe["state"] == "limited" else
                     "No constant input or single interruption separated the period ranges within the search horizon.")
            yield f'<h2>Experiment from training</h2><section>{cause}</section>'
        return
    config = report["recordings"]["config"]
    yield ('<h2>Separate the period ranges</h2><section><p>From reset, keep each input stable throughout the '
           'listed window. The predictions cover every surviving training combination at the allowed jitter.</p>'
           '<div class="scroll"><table><thead><tr><th>Time from reset (µs)</th><th>Action</th></tr></thead><tbody>')
    for row in probe["steps"]:
        values = config["clock"]["events"][row["event"]]["values"]
        inputs = ", ".join(f'{config["signals"][k]["field"]} = {v} {config["signals"][k]["unit"]}'.rstrip()
                           for k, v in values.items())
        yield f'<tr><td>{_interval([row["low_us"], row["high_us"]])}</td><td>Hold {escape(inputs)}</td></tr>'
    yield (f'<tr class="hit"><td>{_interval(probe["read_us"])}</td>'
           f'<td>Read {escape(config["signals"]["response"]["signal"])}</td></tr></tbody></table></div>')
    for prediction in probe["predictions"][:12]:
        yield f'<p>Period {_interval(prediction["period_us"])} µs predicts <b>{prediction["output"]}</b>.</p>'
    if "holdout" in report:
        rows = report["holdout"]["observations"]
        if not rows:
            yield '<p>No held-out reading with the complete input windows confirmed.</p>'
        for row in rows[:8]:
            yield (f'<p class="meta">{row["run"]} line {row["line"]} · observed <b>{row["observed"]}</b> '
                   f'at {row["us"]:,} µs</p>')
    yield '<div class="links"><a href="record.csv">Blank worksheet</a><a href="experiments.csv">Predictions</a></div></section>'


def _timing_bound(result, clock):
    bound = result["bound"]
    if not bound:
        return
    early, late = bound["early"], bound["late"]
    largest = late["high_us"] - early["low_us"] + 2 * clock["max_jitter_us"]
    yield (f'<h2>Why at least ±{bound["minimum_us"]:,} µs?</h2><section>'
           f'<p>{early["run"]} line {early["after"]} requires an update by <b>{early["high_us"]:,} µs</b>. '
           f'{late["run"]} line {late["after"]} requires one at or after <b>{late["low_us"]:,} µs</b>.</p>'
           f'<p>Even allowing the full jitter limit, the nominal times could be at most {largest:,} µs apart. '
           f'The shortest period considered is {clock["period_us"][0]:,} µs, so both updates must belong to '
           f'the same nominal tick in different runs. Covering the {bound["gap_us"]:,} µs gap '
           f'requires at least <strong class="value">±{bound["minimum_us"]:,} µs</strong>.</p></section>')


def _evidence(result):
    yield ('<h2>Measured transitions</h2><section><p>A changed output requires an update after the last '
           'opposite reading and no later than the new reading. The assumed output at reset is zero.</p>'
           '<div class="scroll"><table><thead><tr><th>Run</th><th>Source lines</th>'
           '<th>New level</th><th>Update window (µs)</th></tr></thead><tbody>')
    for e in result["edges"][:60]:
        yield (f'<tr><td>{e["run"]}</td><td>{e["before"] or "reset"} → {e["after"]}</td><td>{e["level"]}</td>'
               f'<td>{_interval([e["low_us"], e["high_us"]])}</td></tr>')
    yield '</tbody></table></div><small>Up to 60 transitions shown. All source rows are in the JSON report.</small></section>'
    if example := result.get("example"):
        yield ('<h2>One feasible replay</h2><p>The execution times and states below are inferred. '
               'Only the CAN frames were measured. An asterisk marks a choice among uncertain inputs.</p>')
        for run in example["runs"][:20]:
            yield (f'<details open><summary>{run["run"]} · {len(run["ticks"])} ticks</summary>'
                   '<div class="body scroll"><table><thead><tr><th>Nominal (µs)</th><th>Example (µs)</th>'
                   '<th>Offset (µs)</th><th>Event and input lines</th><th>State</th><th>Output and lines</th>'
                   '</tr></thead><tbody>')
            for tick in run["ticks"][:100]:
                mark = "*" if len(tick["alternatives"]) > 1 else ""
                inputs = ", ".join(str(n) for lines in tick["inputs"].values() for n in lines)
                outputs = ", ".join(map(str, tick["lines"][:8]))
                yield (f'<tr><td>{tick["nominal_us"]:,}</td><td>{tick["us"]:,}</td><td>{tick["offset_us"]:+,}</td>'
                       f'<td>{tick["event"]}{mark}<small>{inputs or "unknown"}</small></td>'
                       f'<td>{tick["state"]}</td><td>{tick["output"]}<small>{outputs or "unmeasured"}</small></td></tr>')
            yield '</tbody></table></div></details>'


def _page(report):
    data = report["recordings"]
    config = data["config"]
    result = report.get("holdout", report["fit"])
    env = result["envelope"]
    minimum = result["minimum_us"]
    yield ('<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
           '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'">'
           f'<title>Grap · Task clock</title><style>{_STYLE}{signal_review._CSS}{_CSS}</style><main><header>'
           f'<div class="kicker">Grap · Execution clock</div><h1>{_title(result)}</h1>'
           f'<p>{escape(config["signals"]["response"]["signal"])} · period search '
           f'{_interval(config["clock"]["period_us"])} µs · jitter limit ±{env["jitter_us"]:,} µs</p></header>'
           '<div class="stats">')
    for n, label in (("—" if minimum is None else f"±{minimum:,} µs", "Minimum compatible jitter"),
                     (f'{env["possible"]:,}', "Clock and controller combinations"),
                     (f'{env["supported"]:,}', "With both levels supported"), (len(env["rules"]), "Controllers that fit")):
        yield f'<div><strong>{n}</strong>{label}</div>'
    yield '</div>'
    if example := result.get("example"):
        rule = next(r for r in report["rules"] if r["id"] == example["rule"])
        tight = result.get("tight", env)
        yield (f'<section class="meta">At ±{minimum:,} µs, {tight["possible"]:,} compatible '
               f'{"combination remains" if tight["possible"] == 1 else "combinations remain"}. '
               f'The example uses <b>{example["period_us"]:,} µs period</b> and <b>{example["phase_us"]:,} µs phase</b>. '
               f'{rule["id"]} · {escape(rule["expression"])}.</section>')
    yield ('<h2>How much did the recordings narrow the search?</h2><section><div class="scroll"><table><thead>'
           '<tr><th>Recordings</th><th>Period ranges (µs)</th><th>Combinations</th><th>Minimum jitter</th></tr></thead><tbody>')
    for key, title in (("fit", "Training"), ("holdout", "Training and held out")):
        if key in report:
            row = report[key]
            limit = "None fits" if row["minimum_us"] is None else f'±{row["minimum_us"]:,} µs'
            yield (f'<tr><th>{title}</th><td>{_periods(row["envelope"])}</td>'
                   f'<td>{row["envelope"]["possible"]:,}</td><td>{limit}</td></tr>')
    yield ('</tbody></table></div><p class="sub">Minimum jitter is a lower bound under the selected controller model. '
           'Scheduling, signal publication and measurement uncertainty can contribute. '
           'Support requires forced readings at both output levels in each split.</p></section>')
    yield from _possibilities(result)
    yield from _timing_bound(result, config["clock"])
    yield from _probe(report)
    yield from _evidence(result)
    yield from signal_review._timelines(data)
    yield from signal_review._sources(data)


def render(report):
    return "".join(_page(report))
