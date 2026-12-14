"""Render DBC signal comparisons as portable, offline evidence."""

import csv
from html import escape
from io import StringIO

from .review import _STYLE
from .signal_capture import RESPONSE
from .signal_delays import _segments


_CSS = """
h2{font-size:21px;margin:26px 0 10px}p{margin:8px 0}
section{background:white;border:1px solid #dfe6ea;border-radius:12px;padding:14px 18px}
table{width:100%;border-collapse:collapse;font-size:14px;min-width:540px}
th,td{text-align:left;padding:9px 10px;vertical-align:top;border-bottom:1px solid #e0e8eb}
thead{background:#edf4f6}tbody tr:last-child>*{border-bottom:0}
.scroll{overflow-x:auto}.hit{background:#ecf9f4;color:#085944}.bad{color:#94350b}
.note{border-left:4px solid #c67532}article{overflow-wrap:anywhere}
.links{display:flex;flex-wrap:wrap;gap:15px;margin-top:18px}
.body{padding:0 18px 14px}small{display:block}code{color:#184663}summary{overflow-wrap:anywhere}
.chart{min-width:590px}.track{display:grid;grid-template-columns:130px 1fr;align-items:center}
.track span{font-size:13px;font-weight:600;overflow-wrap:anywhere}.axis{display:flex;justify-content:space-between}
.track svg{display:block;width:100%;height:44px;background:#f4f7f8;margin:2px 0}
.meta{border-left:3px solid #369486;background:#f7fbfa;padding:10px 12px}
"""


def _ranges(ranges):
    def interval(low, high):
        return f"{low:,}" if low == high else f"{low:,}–{high:,}"
    values = [interval(*pair) for pair in ranges[:5]]
    if len(ranges) > 5:
        values.append(f"+ {len(ranges) - 5} more")
    return ", ".join(values) or "None"


def _title(report):
    result = report.get("holdout", report["fit"])
    if result["state"] == "single":
        key, = result["possible"]
        rule = next(r for r in report["rules"] if r["id"] == key)
        return f'One rule remains · {rule["expression"]}'
    if result["state"] == "ambiguous":
        return f'{len(result["possible"])} explanations remain possible'
    if result["state"] == "refuted":
        return "Every tested rule conflicts with the recordings"
    return "Insufficient evidence for both output levels"


def summary(report):
    lines = [_title(report)]
    for key in ("fit", "holdout"):
        if key in report:
            result = report[key]
            lines.append(f'  {key}  {len(result["possible"])} possible, {len(result["supported"])} supported')
            for name in result["possible"]:
                score = result["scores"][name]
                expr = next(r["expression"] for r in report["rules"] if r["id"] == name)
                ranges = _ranges(score["possible_us"]).replace("–", "-")
                lines.append(f'    {name}  {expr}  {ranges} us  {score["state"]}')
    lines.append(f'  {len(report["experiments"])} separating experiments. Timing agreement cannot prove causation.')
    return "\n".join(lines)


def experiments_csv(report, *, blind=False):
    stream = StringIO()
    writer = csv.writer(stream, lineterminator="\n")
    names = report["recordings"]["config"]["inputs"]
    keys = report["fit"]["possible"]
    extras = ["observed", "source_line"] if blind else [f"predicted_{k}" for k in keys]
    writer.writerow(["trial", "hold_us", *(f"input_{name}" for name in names), *extras])
    for trial in report["experiments"]:
        values = ["", ""] if blind else [trial["predicted"][k] for k in keys]
        writer.writerow([trial["id"], trial["hold_us"], *(trial["levels"][k] for k in names), *values])
    return stream.getvalue()


def _screening(report):
    fit, final = report["fit"], report.get("holdout")
    yield '<h2>Which rules fit?</h2><section><div class="scroll"><table><thead><tr>'
    yield '<th>Rule</th><th>Training delays (µs)</th>'
    if final:
        yield '<th>After holdout (µs)</th>'
    yield '<th>Evidence</th></tr></thead><tbody>'
    for rule in report["rules"]:
        key = rule["id"]
        score = fit["scores"][key]
        if not score["possible_us"] and fit["possible"]:
            continue
        decision = final["scores"][key] if final else score
        style = ' class="hit"' if decision["supported_us"] else ""
        yield (f'<tr{style}><th>{key} · {escape(rule["expression"])}</th>'
               f'<td>{_ranges(score["possible_us"])}</td>')
        if final:
            yield f'<td>{_ranges(decision["possible_us"])}</td>'
        if decision["state"] == "refuted":
            ref = decision["counterexamples"][0]
            yield f'<td class="bad">Refuted<small>{ref["run"]} · line {ref["line"]}</small></td>'
        elif decision["state"] == "unresolved":
            yield '<td>Unresolved<small>Incomplete coverage</small></td>'
        else:
            yield '<td><strong>Both levels observed</strong>'
            if decision["supported_us"] != decision["possible_us"]:
                yield f'<small>Supported at {_ranges(decision["supported_us"])} µs</small>'
            yield '</td>'
        yield '</tr>'
    yield '</tbody></table></div>'
    yield ('<p class="sub">A delay remains possible until a known input contradicts the response. '
           'Support requires matching both output levels at the same delay in each evaluated split. '
           'Missing input values can leave other explanations open.</p></section>')


def _trials(report):
    if not report["experiments"]:
        return
    results = report.get("holdout", {}).get("observations", {})
    delay = report["experiments"][0]["hold_us"]
    yield ('<h2>Separate the explanations</h2><section><p>These input combinations were chosen '
           f'using training data alone. Hold each combination for at least {delay:,} µs, '
           'then observe the response. Use an approved test environment.</p>'
           '<div class="scroll"><table><thead><tr><th>Trial</th><th>Input levels</th>'
           '<th>Predict 0</th><th>Predict 1</th><th>Held-out observation</th></tr></thead><tbody>')
    for trial in report["experiments"]:
        key = trial["id"]
        values = " · ".join(f"{escape(name)} = {level}" for name, level in trial["levels"].items())
        yield f'<tr><th>{key}</th><td>{values}</td>'
        for value in (0, 1):
            rules = [k for k, v in trial["predicted"].items() if v == value]
            yield f'<td>{", ".join(rules)}</td>'
        observations = results.get(key, [])
        yield '<td>'
        for value in sorted({r["observed"] for r in observations}):
            row = next(r for r in observations if r["observed"] == value)
            yield f'<b>{value}</b> · {row["run"]} line {row["line"]}<br>'
        n = len(observations)
        yield 'Open' if not n else f'<small>{n} matching input {"window" if n == 1 else "windows"}</small>'
        yield '</td></tr>'
    yield ('</tbody></table></div><p><a href="record.csv">Blank observation sheet</a> · '
           '<a href="experiments.csv">Predictions</a></p></section>')


def _chart(run, config):
    last = max((rows[-1]["us"] for rows in run["samples"].values() if rows), default=0)

    def x(us):
        return f"{1 + 98 * us / max(1, last):.5f}%"

    yield '<div class="scroll"><div class="chart">'
    for name, rows in run["samples"].items():
        yield (f'<div class="track"><span>{escape(name)}</span>'
               f'<svg role="img" aria-label="{escape(name)} samples, time in microseconds">')
        color = "#3e6393" if name == RESPONSE else "#127869"
        for tick in (1, 25.5, 50, 74.5, 99):
            yield f'<line x1="{tick}%" x2="{tick}%" y1="0" y2="44" stroke="#dbe4eb"/>'
        if name in config["inputs"]:
            for a, b, level in _segments(rows, config["signals"][name]["max_gap_us"]):
                y = 33 - level * 22
                yield f'<line x1="{x(a)}" x2="{x(b)}" y1="{y}" y2="{y}" stroke="{color}" stroke-width="2"/>'
        for row in rows:
            if row["level"] is not None:
                title = f'Line {row["line"]} · {row["us"]} µs · {row["value"]} · level {row["level"]}'
                yield (f'<circle cx="{x(row["us"])}" cy="{33 - 22 * row["level"]}" r="4" '
                       f'fill="{color}"><title>{title}</title></circle>')
        yield '</svg></div>'
    yield ('<div class="track"><span>Time (µs)</span><div class="axis">' +
           "".join(f'<small>{last * i // 4:,}</small>' for i in range(5)) + '</div></div></div></div>')


def _timelines(data):
    config = data["config"]
    yield ('<h2>Recorded signals</h2><p>Dots mark samples. High means 1 and low means 0. '
           'A line joins equal input levels within the configured gap. Blank intervals are unknown. '
           'Hover over a dot for its value and source line.</p>')
    runs = data["runs"]
    for i, run in enumerate(runs[:20]):
        count = sum(map(len, run["samples"].values()))
        gaps = run["gaps"]
        opened = " open" if not i or gaps or run["id"] == runs[-1]["id"] else ""
        yield (f'<details{opened}><summary>{run["id"]} · {run["split"]} · {count} samples · '
               f'{len(gaps)} {"gap" if len(gaps) == 1 else "gaps"}</summary><div class="body">')
        if count <= 2000:
            yield from _chart(run, config)
        else:
            yield '<p>More than 2,000 samples in this run. Inspect individual rows in the JSON report.</p>'
        for gap in gaps[:8]:
            a, b = gap["lines"]
            yield (f'<p class="bad">{escape(gap["signal"])} · {gap["duration_us"]:,} µs gap '
                   f'between lines {a} and {b}</p>')
        yield '</div></details>'
    if len(runs) > 20:
        yield '<p>The first 20 runs are shown. The JSON report contains every run.</p>'


def _explain(report):
    yield '<h2>Check the timing evidence</h2>'
    for rule in report["rules"]:
        key = rule["id"]
        score = report["fit"]["scores"][key]
        final = report.get("holdout", {}).get("scores", {}).get(key)
        latest = final or score
        opened = " open" if latest["state"] == "supported" and report["state"] == "single" else ""
        yield (f'<details{opened}><summary>{key} · {escape(rule["expression"])} · '
               f'{latest["state"]}</summary><div class="body">')
        for label, stage in (("Training", score), ("Held out", final)):
            if not stage:
                continue
            yield f'<h3>{label}</h3>'
            if replay := stage.get("replay"):
                zero, one = replay["matched"]
                yield (f'<p class="meta">Example at <b>{replay["delay_us"]:,} µs</b> · '
                       f'{zero} matched low · {one} matched high · {replay["unknown"]} unknown</p>')
            for ref in stage["counterexamples"][:8]:
                inputs = []
                for item in ref["inputs"]:
                    lines = ", ".join(str(n) for n in item["lines"])
                    level = item["level"] if item["level"] is not None else "unknown"
                    inputs.append(f'{escape(item["signal"])} = {level} ({lines or "no rows"})')
                yield (f'<article><b>Excluded {_ranges([ref["excluded_us"]])} µs</b>'
                       f'<p>{ref["run"]} line {ref["line"]} at {ref["us"]:,} µs · predicted '
                       f'{ref["predicted"]}, observed {ref["observed"]}</p>'
                       f'<small>Input rows for the {ref["delay_us"]:,} µs example · {" · ".join(inputs)}</small></article>')
            if len(stage["counterexamples"]) > 8:
                yield '<small>Further exclusions are listed in the JSON report.</small>'
        yield '</div></details>'


def _page(report):
    data = report["recordings"]
    config = data["config"]
    result = report.get("holdout", report["fit"])
    yield ('<!doctype html><html lang="en"><meta charset="utf-8">'
           '<meta name="viewport" content="width=device-width,initial-scale=1">'
           '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'">'
           f'<title>Grap · Signal delays</title><style>{_STYLE}{_CSS}</style><main><header>'
           f'<div class="kicker">Grap · Asynchronous CAN</div><h1>{escape(_title(report))}</h1>'
           f'<p>{escape(config["signals"][RESPONSE]["signal"])} · {_ranges([config["delay_us"]])} µs search · '
           'Observational agreement alone cannot establish cause.</p></header><div class="stats">')
    gaps = sum(len(r["gaps"]) for r in data["runs"])
    for n, label in ((len(report["rules"]), "Rules compared"), (len(report["fit"]["possible"]), "After training"),
                     (len(result["possible"]), "Still possible"), (gaps, "Gaps over the limit")):
        yield f'<div><strong>{n}</strong>{label}</div>'
    yield '</div>'
    if report["state"] == "insufficient" or gaps:
        yield ('<section class="note">Review missing coverage before drawing conclusions. '
               'Inactive signals and long gaps leave input values unknown. An output gap supplies no evidence '
               'about the intervening response.</section>')
    yield from _screening(report)
    yield from _trials(report)
    yield from _timelines(data)
    yield from _explain(report)
    yield from _sources(data)


def _sources(data):
    config = data["config"]
    yield '<h2>Signals and sources</h2><section>'
    for name, spec in config["signals"].items():
        operator = {"eq": "=", "ge": "≥", "le": "≤"}[spec["op"]]
        yield (f'<p><b>{escape(name)}</b> · {spec["identifier"]} · {escape(spec["signal"])} '
               f'{operator} {spec["value"]} {escape(spec["unit"])} · gap limit {spec["max_gap_us"]:,} µs</p>')
    for item in (data["dbc"], data["profile"], *data["sources"]):
        yield (f'<p>{item["id"]} · {escape(item["name"])}<small class="mono">{item["sha256"]}</small></p>')
    yield '</section><div class="links"><a href="report.json">Full report and decoded rows</a></div></main></html>'


def render(report):
    return "".join(_page(report))
