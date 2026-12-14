"""Offline review of recording conflicts, predicted experiments and held-out results."""

from html import escape

from . import hidden, hidden_review
from .review import _STYLE


_CSS = """
h2{font-size:21px;margin:26px 0 10px}h3{font-size:16px;margin:14px 0 6px}
section{background:white;border:1px solid #dfe6ea;border-radius:12px;padding:15px 20px}
section p:first-child{margin-top:0}section p:last-child{margin-bottom:0}
table{width:100%;border-collapse:collapse;font-size:14px}
th,td{text-align:left;padding:9px 10px;vertical-align:top;border-bottom:1px solid #e0e8eb}
thead{background:#edf4f6}tr:last-child td,tbody tr:last-child th{border-bottom:0}
.timeline{overflow-x:auto}td,th{overflow-wrap:normal}.timeline table{min-width:540px}
.match{background:#ecf9f4;color:#085944}.bad{color:#94350b}.note{border-left:4px solid #bb662e}
.links{display:flex;flex-wrap:wrap;gap:15px;margin-top:18px}
details>div.body{padding:0 18px 14px}small{display:block}code{color:#184663}summary{overflow-wrap:anywhere}
article{overflow-wrap:anywhere}table code{white-space:nowrap}main>p{color:#425d6c}
"""


def title(report):
    if report["state"] == "matched":
        matched = report["holdout"]["matches"]
        if len(matched) == 1:
            return f"Only candidate #{matched[0]} matched every held-out run"
        return f"{len(matched)} candidates matched every held-out run"
    return {
        "conflict": "Identical input histories produced different outputs",
        "refuted": "Every candidate failed on a held-out run",
        "unmodeled": "A held-out event is outside the learned inputs",
        "repeated": "The held-out runs repeat known inputs",
        "learned": "Candidate controllers from recordings",
        "incomplete": "The search reached a limit",
        "no_fit": "No controller found within the selected model",
    }[report["state"]]


def _ref(ref):
    return f'{escape(ref["run"])} · line {ref["line"]}'


def _word(steps):
    return " → ".join(f'{escape(s["event"])}@{s["us"]}' for s in steps)


def _conflicts(report):
    groups = report["conflicts"]
    runs = {run["id"]: run for run in report["recordings"]["runs"]}
    yield f'<h2>Conflicting input histories · {len(groups)}</h2><section class="note">'
    yield ('<p>Check resets, event ordering, missing inputs and device configuration. '
           'Every conflicting output is retained, regardless of frequency.</p>')
    for group in groups[:10]:
        rows = group["rows"]
        steps = runs[rows[0]["run"]]["steps"][:group["length"]]
        word = _word(steps if len(steps) <= 16 else steps[-16:])
        yield f'<p>Step {len(steps)} · <code>{"… → " if len(steps) > 16 else ""}{word}</code></p>'
        for value in group["outputs"][:10]:
            refs = [_ref(row) for row in rows if row["output"] == value]
            yield (f'<article><strong>Output {value} · {len(refs)} observations</strong>'
                   f'<p>{", ".join(refs[:10])}{" …" if len(refs) > 10 else ""}</p></article>')
    yield '<p class="sub">Times are in µs from reset. The JSON report lists every conflict and source row.</p></section>'


def _candidates(report):
    fit, test = report["fit"], report.get("holdout", {})
    scores = {row["rank"]: row for row in test.get("scores", [])}
    yield '<h2>Candidate comparison</h2><section>'
    if test:
        yield (f'<p>Held out {test["runs"]} runs before fitting. Of {test["samples"]} observations, '
               f'{test["repeated_from_training"]} repeat training inputs. '
               f'Distinct new input histories · <b>{test["new_prefixes"]}</b>.</p>')
    else:
        yield '<p>All candidates reproduce every training observation. No held-out runs were supplied.</p>'
    yield '<div class="timeline"><table><thead><tr><th>Candidate</th><th>Controller</th><th>Assumed cells</th>'
    if test:
        yield '<th>Runs matched</th><th>First discrepancy</th>'
    yield '</tr></thead><tbody>'
    for plan in fit["candidates"]:
        rank = plan["rank"]
        row = scores.get(rank)
        style = ' class="match"' if row and row["state"] == "matched" else ""
        yield (f'<tr{style}><th>#{rank}</th><td>{escape(hidden.describe(plan))}</td>'
               f'<td>{len(plan["defaults"])}</td>')
        if row:
            yield f'<td>{row["matched"]} / {test["runs"]}</td><td>'
            if failures := row["failures"]:
                item = failures[0]
                result = f'predicted {item["predicted"]}' if item["predicted"] is not None else "unknown event"
                yield (f'<span class="bad">{result}, observed {item["output"]}</span>'
                       f'<small>{_ref(item)} · {escape(item["event"])}@{item["us"]}</small>')
            else:
                yield '<strong>All matched</strong>'
            yield '</td>'
        yield '</tr>'
    yield '</tbody></table></div>'
    if attempts := fit["search"].get("attempts"):
        yield (f'<p>Fitted from the first {attempts[-1]["prefixes"]} distinct prefixes in breadth-first order. '
               'Every candidate shown passed replay on the complete training recordings. Other designs may fit.</p>')
    elif fit["search"]["truncated"] or fit["search"]["sampled"]:
        yield '<p class="bad">The search or shortlist reached its limit. More controllers may fit.</p>'
    yield '</section>'


def _questions(report):
    data = report["fit"]["experiments"]
    if data["state"] == "insufficient":
        return
    yield '<h2>Experiments chosen from training data</h2><section>'
    if not data["probes"]:
        reason = data.get("reason", f'No separating input found through {data["depth"]} events.')
        yield f'<p>{escape(reason)}</p></section>'
        return
    yield (f'<p>These experiments separate {data["separated"]} of {data["pairs"]} candidate pairs '
           f'within {data["depth"]} events. Start each run from reset. Times are absolute µs. '
           'Check that each input sequence is permitted before trying it.</p>')
    answers = report.get("holdout", {}).get("experiments")
    yield ('<div class="timeline"><table><thead><tr><th>Run from reset</th>'
           '<th>Final gap</th><th>Predicted final output</th><th>Recorded output</th></tr></thead><tbody>')
    for i, probe in enumerate(data["probes"]):
        groups = {}
        for rank, value in zip(data["ranks"], probe["predicted"], strict=True):
            groups.setdefault(value, []).append(f"#{rank}")
        yield (f'<tr><td><strong>Experiment {i + 1}</strong><br><code>{_word([*probe["history"], probe])}</code></td>'
               f'<td>{probe["after_us"]} µs</td><td>')
        for value, names in groups.items():
            yield f'<b>{value}</b> · {", ".join(names)}<br>'
        yield '</td><td>'
        if answers and answers[i]:
            for obs in answers[i][:5]:
                yield f'<strong>{obs["output"]}</strong><small>{_ref(obs)}</small>'
        else:
            yield 'Open'
        yield '</td></tr>'
    yield ('</tbody></table></div><p><a href="record.csv">Blank recording sheet</a> · '
           'Save a copy and record the actual times and outputs. Supply that copy as '
           '<code>--holdout</code> in a new run.</p></section>')


def _tables(report):
    fit, test = report["fit"], report.get("holdout", {})
    yield '<h2>Inferred states and supporting rows</h2>'
    yield ('<p>Start in S0. Each cell gives the output and next state. Delays run from the preceding input '
           'or reset. State IDs describe an inferred model of the recordings.</p>')
    first = next(iter(test.get("matches", [])), 1)
    for plan in fit["candidates"]:
        proof, rank = plan["separation"], plan["rank"]
        opened = " open" if rank == first else ""
        yield (f'<details{opened}><summary>#{rank} · {escape(hidden.describe(plan))}</summary>'
               '<div class="body">')
        yield from hidden_review.state_table(plan)
        basis = "exact input delays" if proof["exact_delays"] else "the selected delay bands"
        yield (f'<p>Replayed {plan["replayed"]} distinct training prefixes. '
               f'At least <strong>{proof["minimum"]} states</strong> are needed for {basis}.</p>')
        if proof["pairs"]:
            yield f'<details><summary>Inspect {proof["pairs"]} distinguishing pairs</summary><div class="body">'
            yield from hidden_review.pairs(plan)
            yield '</div></details>'
        yield '</div></details>'


def _page(report):
    fit, training = report["fit"], report["training"]
    yield ('<!doctype html><html lang="en"><meta charset="utf-8">'
           '<meta name="viewport" content="width=device-width,initial-scale=1">'
           '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'">'
           f'<title>Grap · Recorded behavior</title><style>{_STYLE}{_CSS}</style><main><header>'
           f'<div class="kicker">Grap · Recorded behavior</div><h1>{title(report)}</h1>'
           '<p>Hypotheses from recorded inputs and outputs. A match covers only the histories shown.</p>'
           '</header><div class="stats">')
    for count, label in ((training["runs"], "Training runs"), (training["samples"], "Observations"),
                         (training["new_prefixes"], "Distinct input prefixes"), (len(fit["candidates"]), "Candidates")):
        yield f'<div><strong>{count}</strong>{label}</div>'
    yield '</div>'
    if report["conflicts"]:
        yield from _conflicts(report)
    if fit["candidates"]:
        yield from _candidates(report)
        yield from _questions(report)
        yield from _tables(report)
    elif fit["state"] != "conflict":
        yield ('<section>Fitting considers up to eight states and two inter-event boundaries. '
               'Review the search limits in the report before drawing conclusions about the device.</section>')
        for attempt in reversed(fit["search"].get("attempts", [])):
            if attempt["rejected"]:
                row = attempt["rejected"][0]
                yield (f'<p>The fit using {attempt["prefixes"]} prefixes predicted {row["predicted"]} '
                       f'at {_ref(row)}. The recorded output was {row["output"]}.</p>')
                break
    yield '<h2>Source recordings</h2><section>'
    for file in report["recordings"]["sources"]:
        ignored = f' · {file["ignored_frames"]} ignored frames' if "ignored_frames" in file else ""
        yield (f'<p><strong>{file["id"]} · {escape(file["name"])}</strong> · {file["split"]} · '
               f'{file["runs"]} runs · {file["samples"]} observations{ignored}'
               f'<small class="mono">{file["sha256"]}</small></p>')
    if profile := report["recordings"]["can_map"]:
        yield f'<p>CAN map · {escape(profile["name"])}<small class="mono">{profile["sha256"]}</small></p>'
    yield '</section><div class="links"><a href="report.json">Full JSON report</a>'
    if fit["candidates"]:
        yield '<a href="controllers.rs">Rust controllers and replay tests</a>'
        if fit["experiments"]["probes"]:
            yield '<a href="experiments.csv">Sequences with predictions</a>'
    yield '</div></main></html>'


def render(report):
    return "".join(_page(report))
