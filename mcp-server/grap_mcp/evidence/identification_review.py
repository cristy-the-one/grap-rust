"""Show what each reset sequence rules out and what the state bound buys."""

from html import escape

from .decision_review import _CSS
from .identification_inputs import fault_limit, steps
from .review import _STYLE


_PURPOSE = {"transition": "Observe a transition", "separate": "Distinguish destinations",
            "reset_probe": "Compare histories across a restart", "reset_pair": "Repeat a restart in one run",
            "refine": "Recheck a state assignment", "challenge": "Challenge the model"}
_EXTRA = """
.focus{border-left:4px solid #178774}.warn{border-left:4px solid #b35518}
.stats strong{font-variant-numeric:tabular-nums}tr.missed{background:#fff0e8}
td small{overflow-wrap:anywhere;min-width:100px;max-width:320px}header{overflow-wrap:anywhere}
.panel h2{font-size:18px}td b{color:#154759}a{display:inline-block}
"""


def _path(word):
    return " → ".join(map(str, word)) if word else "Reset"


def _count(number, label):
    return f"{number} {label}" if number == 1 else f"{number} {label}s"


def _forecast(trial):
    if pair := trial.get("comparison"):
        return f'If preserved · {pair["prior_outputs"][trial["side"]]}'
    if "forecast" in trial:
        return _path(trial["forecast"])
    if "predictions" in trial:
        choices = zip(trial["alternatives"], trial["predictions"], strict=True)
        return " · ".join(f"S{i} predicts {value}" for i, value in choices)
    return "—"


def summary(report):
    free = report["max_states"] is None
    scope = "uncontrolled start" if free else f'assumed state limit {report["max_states"]}'
    lines = [report["question"], f'Status  {report["state"]}  {report["spent"]}/{report["budget"]} spent',
             f'{_count(len(report["history"]), "new run")} · measured prefixes {report["prefixes"]} · {scope}']
    if "lower_bound" in report:
        lines.append(f'  At least {_count(report["lower_bound"], "distinguishable state")}.')
    for trial in report["history"]:
        if miss := trial.get("mismatch"):
            origin = trial["source"] + "  " if "resets" in report else ""
            lines.append(f'  {origin}{_path(trial["inputs"])}  step {miss["step"]} predicted {miss["predicted"]}, '
                         f'observed {miss["observed"]}')
    if "reason" in report:
        lines.append("  " + report["reason"])
    for key, finding in report.get("resets", {}).items():
        lines.append(f'  {key}  {finding["effect"]}')
        if witness := finding.get("witness"):
            lines.append(f'    After {_path(witness["suffix"])}  ' + " vs ".join(str(a["output"]) for a in witness["arms"]))
        if recovery := finding.get("recovery"):
            if recovery["inputs"]:
                lines.append(f'    Return to S0  {_path(recovery["inputs"])}  cost {recovery["cost"]}')
    if excluded := report.get("excluded_sources"):
        lines.append("  Excluded runs  " + ", ".join(excluded))
    if trial := report.get("next"):
        start = "Next run" if free else "Next from preparation" if "resets" in report else "Next from reset"
        lines.append(f'  {start}  {_path(trial["inputs"])}  cost {trial["cost"]}')
    return "\n".join(lines)


def _next(report):
    state = report["state"]
    if state == "identified":
        proof = report["verification"]
        matches = "The table matches every included run." if proof.get("excluded_sources") else "The table matches every reading."
        yield (f'<section class="panel focus"><h2>Identified {_count(proof["states"], "state")}</h2>'
               f'<p>{matches} The checker verified {_count(proof["pairs"], "state pair")} '
               f'and {_count(proof["transitions"], "transition")} from measured histories.</p>'
               '<p><a href="certificate.json">Independent certificate</a> · '
               '<a href="controller.rs">Rust controller and tests</a></p></section>')
    elif state == "retention_detected":
        yield f'<section class="panel focus"><h2>History survived a restart</h2><p>{escape(report["reason"])}</p></section>'
    elif state == "waiting":
        trial = report["next"]
        start = "In one continuous run, try" if report["max_states"] is None else "From reset, try"
        if "resets" in report and report["max_states"] is not None:
            start = "From the initial preparation, try"
        yield (f'<section class="panel focus"><h2>{start} {_path(trial["inputs"])}</h2>'
               f'<p>{_PURPOSE[trial["purpose"]]} · Cost {trial["cost"]}</p>')
        if attempts := trial.get("previous_runs"):
            yield f'<p>Use a fresh acquisition. Previous runs of this sequence · {attempts}</p>'
        if comparison := trial.get("comparison"):
            other = comparison["words"][1 - trial["side"]]
            yield f'<p>Compare the output after {_path(comparison["suffix"])} with the run {_path(other)}.</p>'
        if trial["purpose"] == "reset_pair":
            yield f'<p>Compare the two responses after {trial["restart"]} → {_path(trial["suffix"])}.</p>'
        if "alternatives" in trial:
            a, b = trial["alternatives"]
            yield f'<p>Use {_path(trial["suffix"])} to distinguish S{a} and S{b}.</p>'
        if "counterexample" in trial:
            yield (f'<p>The current table fails on {_path(trial["counterexample"])} '
                   f'from {escape(trial["counterexample_source"])}.</p>')
        timing = steps(report["inputs"], trial["inputs"])
        yield "<p>" + " · ".join(f'{s["event"]} at {s["us"]} µs' for s in timing) + "</p>"
        yield '<p>Return a filled copy of the <a href="record.csv">blind worksheet</a> with the original run ID.</p>'
        if "forecast" in trial or "predictions" in trial or "comparison" in trial:
            yield f'<details><summary>Frozen predictions</summary><section>{_forecast(trial)}</section></details>'
        yield '</section>'
    else:
        yield f'<section class="panel warn"><h2>Why the study stopped</h2><p>{escape(report["reason"])}</p>'
        if trial := report.get("next"):
            start = "Next run" if "resets" in report else "Next from reset"
            yield f'<p>{start} · {_path(trial["inputs"])} · Cost {trial["cost"]}</p>'
        if conflict := report.get("conflict"):
            for pair in conflict.get("conflicts", [conflict]):
                yield f'<p>{_path(pair["inputs"])}</p>'
                for source, value in zip(pair["sources"], pair["outputs"], strict=True):
                    yield f'<p>{escape(source)} returned <b>{value}</b></p>'
        yield '</section>'
    if state != "identified" and "verified_through" in report:
        yield f'<p>The completed checks cover systems with at most {_count(report["verified_through"], "state")}.</p>'


def _scope(report, journal):
    profile = journal["profile"]
    limit = fault_limit(profile)
    if limit is None:
        yield (f'<p>Scope · Exact readings, repeatable reset and deterministic behavior with at most '
               f'{_count(report["max_states"], "reachable state")}. Only the listed events and delays are covered.</p>')
        return
    start = ("The starting state is uncontrolled. Matching trials cannot certify erasure." if report["max_states"] is None
             else f'The initial preparation is repeatable. State bound · {report["max_states"]}.')
    yield (f'<p>{start} At most {_count(limit, "faulty run")} across the study. '
           'Conclusions assume deterministic responses at the listed delays.</p>')
    if excluded := report.get("excluded_sources"):
        yield ('<p class="gap">Excluded from model replay · ' + ", ".join(map(escape, excluded)) +
               '. The original readings remain in the certificate.</p>')
    titles = dict(retains="Prior history can survive", restores="Returns to the initial state",
                  reinitializes="Always enters the same different state", unresolved="Effect still open")
    for key, finding in report.get("resets", {}).items():
        yield f'<section class="panel"><h2>{key} · {titles[finding["effect"]]}</h2>'
        if witness := finding.get("witness"):
            yield (f'<p>Different responses after the same continuation · <b>{key} → {_path(witness["suffix"])}</b></p>'
                   '<div class="scroll"><table><thead><tr><th>Before restart</th><th>Final output</th>'
                   '<th>Supporting runs</th></tr></thead><tbody>')
            for arm in witness["arms"]:
                before = _path(arm["before"]) if arm.get("before") else "Start" if "before" in arm else "Uncontrolled"
                sources = [escape(s) for s in arm["sources"]]
                if "steps" in arm:
                    sources = [f"{s} at step {n}" for s, n in zip(sources, arm["steps"], strict=True)]
                yield f'<tr><td>{before}</td><td><b>{arm["output"]}</b></td><td>{", ".join(sources)}</td></tr>'
            yield '</tbody></table></div>'
        if "destinations" in finding:
            yield '<p>' + " · ".join(f'S{i} → S{j}' for i, j in enumerate(finding["destinations"])) + '</p>'
            recovery = finding["recovery"]
            if recovery is None:
                yield '<p>No single input sequence returns every possible destination to S0.</p>'
            elif recovery["inputs"]:
                yield (f'<p>Lowest cost return to S0 after {key} under the model · '
                       f'<b>{_path(recovery["inputs"])}</b> · Cost {recovery["cost"]}</p>')
        yield '</section>'


def _model(report):
    origin = "preparation" if "resets" in report else "reset"
    def route(index):
        return "Initial preparation" if index == 0 and "resets" in report else _path(report["access"][index])

    if rows := report.get("model"):
        yield ('<section class="panel"><h2>What happens next</h2><div class="scroll"><table>'
               f'<thead><tr><th>State and route from {origin}</th>')
        for key in report["inputs"]:
            yield f'<th>{key}</th>'
        yield '</tr></thead><tbody>'
        for i, row in enumerate(rows):
            yield f'<tr><td><b>S{i}</b><small>{route(i)}</small></td>'
            for key in report["inputs"]:
                edge = row[key]
                yield f'<td>Return <b>{edge["output"]}</b> → S{edge["to"]}</td>'
            yield '</tr>'
        yield '</tbody></table></div></section>'
    if pairs := report.get("distinctions"):
        yield ('<section class="panel"><h2>Why these states differ</h2>'
               '<p>Replay each starting history, then send the same continuation. Compare the final outputs.</p>'
               '<div class="scroll"><table><thead><tr><th>First history</th><th>Second history</th>'
               '<th>Continuation</th><th>First output</th><th>Second output</th></tr></thead><tbody>')
        for pair in pairs:
            yield '<tr>'
            for i in pair["states"]:
                yield f'<td><b>S{i}</b><small>{route(i)}</small></td>'
            yield f'<td>{_path(pair["suffix"])}</td>'
            for source, value in zip(pair["sources"], pair["outputs"], strict=True):
                yield f'<td>{value}<small>{escape(source)}</small></td>'
            yield '</tr>'
        yield '</tbody></table></div></section>'


def _history(report):
    if not report["history"]:
        return
    origin = "Inputs in order" if "resets" in report else "Inputs from reset"
    yield ('<section class="panel"><h2>Measurements in order</h2><div class="scroll"><table>'
           f'<thead><tr><th>Run</th><th>{origin}</th><th>Predicted before</th>'
           '<th>Observed</th><th>Cost</th></tr></thead><tbody>')
    for i, trial in enumerate(report["history"], 1):
        prediction = _forecast(trial)
        miss = trial.get("mismatch")
        note = f'<small class="gap">Prediction failed at step {miss["step"]}</small>' if miss else ""
        if trial["source"] in report.get("excluded_sources", ()):
            note = '<small class="gap">Excluded from model replay</small>'
        yield (f'<tr class="{"missed" if miss else ""}"><td>{i}</td><td>{_path(trial["inputs"])}'
               f'<small>{_PURPOSE[trial["purpose"]]}</small></td><td>{prediction}{note}</td>'
               f'<td>{_path(trial["outputs"])}<small>{escape(trial["source"])}</small></td><td>{trial["cost"]}</td></tr>')
    yield '</tbody></table></div></section>'


def render(report, journal):
    stats = ((report.get("lower_bound", "—"), "States distinguished"), (report["max_states"], "Assumed maximum"),
             (len(report["history"]), "New reset runs"), (f'{report["spent"]} / {report["budget"]}', "Cost / budget"))
    if report["max_states"] is None:
        stats = ((len(report["resets"]), "Restarts tested"), (len(report["history"]), "New continuous runs"), stats[-1])
    cards = "".join(f'<div><strong>{count}</strong>{label}</div>' for count, label in stats)
    menu = " · ".join(f'{k} = {v["event"]} after {v["after_us"]} µs' for k, v in report["inputs"].items())
    return "".join([
        '<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">',
        f'<title>Controller identification</title><style>{_STYLE}{_CSS}{_EXTRA}</style><main><header>'
        f'<div class="kicker">Grap · Identification · {report["state"].replace("_", " ").upper()}</div>'
        f'<h1>{escape(report["question"])}</h1><p>{menu}</p></header><div class="stats">{cards}</div>',
        *_next(report), *_scope(report, journal),
        *_model(report), *_history(report),
        f'<footer>{_count(len(journal["initial"]), "initial run")} · measured input histories {report["prefixes"]} · '
        '<a href="report.json">Full report</a> · <a href="journal.json">Replay journal</a></footer></main></html>\n'])
