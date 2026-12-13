"""Offline review of inferred state, rejected hypotheses and separately measured Rust results."""

from collections import Counter
from html import escape

from . import hidden_review, timed
from .adequacy_review import adequacy_review
from .diagnosis_review import _events, _link


def _read(plan, out):
    if out["kind"] == "regions":
        return escape(timed.describe_output(out))
    if out["kind"] == "constant":
        return str(out["value"])
    low, high = out["low"], out["high"]
    if out["kind"] in ("flag", "present"):
        when = "set" if out["kind"] == "flag" else "present"
        return f"{high} if {when}, otherwise {low}"
    clock = "time" if plan["family"] == "stateless" else "age"
    text = f'{low} before {out["cutoff"]} µs, then {high} ({clock})'
    if out["minimum"] != out["cutoff"]:
        text += f' · Any cutoff from {out["minimum"]} to {out["cutoff"]} µs fits'
    if "absent" in out:
        text += f' · {out["absent"]} if empty'
        if not out["absent_observed"]:
            text += " (assumed)"
    return text


def _search(data):
    fields = ", ".join(f'{escape(name)} ({escape(spec["type"])})' for name, spec in data["fields"].items())
    yield (f'<p>Original fields · <code>{fields}</code></p>'
           f'<p>Tested update rules against {data["prefixes"]} distinct prefixes from {data["histories"]} '
           'expanded histories. Each event reads the previous state before updating it.</p>')
    if info := data.get("hidden"):
        yield (f'<p>Tested {info["alphabets"]} delay partitions and {info["tried"]} state choices. '
               'A different response to the same continuation forces two histories into different states.</p>')
        if info["truncated"]:
            yield '<p>The search reached a limit. Additional structures may fit.</p>'
        if info["sampled"]:
            yield '<p>The build shortlist covers only a sample of fitting controllers.</p>'
        return
    if info := data.get("timed"):
        stop = " A search limit was reached." if info["truncated"] else ""
        yield (f'<p>Bounded search over {info["clocks"]} clock histories and {info["modes"]} mode '
               f'partitions. Counts include fitting assignments that simplify to the same design.{stop}</p>')
    if info := data.get("composed"):
        stop = " A search limit was reached." if info["truncated"] else ""
        if info["sampled"]:
            stop += " The build shortlist covers only a sample of fitting designs."
        yield (f'<p>Tested {info["charts"]} assignments of an observed mode to two timed transitions. '
               f'The search split paired thresholds {info["splits"]} times while replaying both clocks. '
               f'Each range pair preserves one training execution. Each compiled pair needs its own proof.{stop}</p>')
    if info := data.get("guarded"):
        stop = " A search limit was reached." if info["truncated"] else ""
        yield (f'<p>Conditional updates with up to {info["writes"]} register writes. '
               'A failed condition leaves every register unchanged. Each fitting policy can supply '
               f'several distinct guard thresholds. Each threshold needs its own proof.{stop}</p>')
    yield ('<div class="timeline"><table><thead><tr><th>Stored state</th>'
           '<th>Update policies tried</th><th>Fit the model</th></tr></thead><tbody>')
    for item in data["families"]:
        css = ' class="fits"' if item["fits"] else ""
        yield (f'<tr><td><code>{escape(item["family"])}</code></td><td>{item["tried"]}</td>'
               f'<td{css}>{item["fits"]}</td></tr>')
    yield '</tbody></table></div>'
    rejected = [item for item in data["families"] if "rejection" in item]
    if rejected:
        yield ('<details><summary>Why simpler designs failed</summary><div class="history">'
               '<p>One rejected update policy per family. Its state cannot distinguish these required outputs.</p>')
        for item in rejected:
            example = item["rejection"]
            policy = ", ".join(f"{escape(e)} {op}" for e, op in example["actions"].items())
            yield f'<p><b>{escape(item["family"])}</b> · {policy}</p>'
            for steps in example["histories"]:
                yield f'<p><code>{_events(steps)}</code> requires <strong>{steps[-1]["expect"]}</strong></p>'
        yield '</div></details>'


def _proof(plan):
    proof = plan["proof"]
    if proof["state"] == "proved":
        yield f'<article class="ok"><b>#{plan["rank"]} · All modeled histories</b>'
        for key, counts in proof["models"].items():
            yield (f'<p><strong>{escape(key)}</strong> · {counts["states"]} reachable regions · '
                   f'{counts["checks"]} transition checks · {counts["overflow"]} excluded by clock range</p>')
        yield (f'<p>{_link(proof["certificate"], "Checkable certificate")} · '
               f'{_link(plan["source"], "Generated Rust")} · {_link(plan["patch"], "Verified patch")} · '
               f'{_link(plan["suite"]["report"], "Build report")}</p></article>')
    elif proof["state"] == "counterexample":
        ex = proof["counterexample"]
        rows = ex["steps"]
        last = rows[-1]
        counts = Counter(r["event"] for r in rows[:-1])
        prefix = ", ".join(f"{n} × {escape(e)}" for e, n in counts.items())
        yield (f'<article><b>#{plan["rank"]} · Failed after {len(rows)} events · Reproduced twice</b>'
               f'<p>Law <strong>{escape(ex["law"])}</strong> · Training depth {ex["depth"]} · '
               f'Prior inputs · {prefix or "None"}</p>'
               f'<p><code>{escape(last["event"])}@{last["us"]}</code> µs returned '
               f'<strong>{ex["actual"]}</strong>, expected <strong>{last["expect"]}</strong>. '
               f'{plan["remaining_fits"]} update policies fit after adding this history.</p>'
               f'<details><summary>Full sequence in µs</summary><div class="history">'
               f'<code>{_events(rows)}</code></div></details>'
               f'<p>{_link(plan["source"], "Rejected Rust")} · {_link(ex["source"], "Replay test")} · '
               f'{_link(ex["logs"][0], "Run 1")} · {_link(ex["logs"][1], "Run 2")}</p></article>')
    else:
        yield (f'<article><b>#{plan["rank"]} · Proof incomplete · Patch withheld</b>'
               f'<p>{escape(plan["reason"])}</p></article>')


def _policies(data):
    plans = data["candidates"]
    if not plans:
        return
    yield (f'<h3>Selected for compilation · {len(plans)} designs · {data["fits"]} initial policies fit</h3>'
           '<p>Stamp stores the current time. Refresh updates a timestamp only when one is present. '
           'Clear restores the initial value.</p>')
    yield '<div class="timeline"><table class="policies"><thead><tr><th>Event</th>'
    for plan in plans:
        interval = ""
        if probe := plan.get("mode_probe"):
            interval = f'<br>Mode reported by {escape(probe)}'
        if pair := plan.get("guard_interval_us"):
            interval = f'<br>Guard range on training histories<br>{pair[0]}–{pair[1]} µs'
        for event, (low, high) in plan.get("guard_intervals_us", {}).items():
            interval += f'<br>{escape(event)} {low}-{high} µs'
        yield f'<th>#{plan["rank"]} · {escape(plan["family"])}{interval}</th>'
    yield '</tr></thead><tbody>'
    for event in plans[0]["actions"]:
        yield f'<tr><td><code>{escape(event)}</code></td>'
        values = [(timed.describe_action(plan["actions"][event]), _read(plan, plan["outputs"][event]))
                  for plan in plans]
        css = ' class="mismatch"' if len(set(values)) > 1 else ''
        for action, out in values:
            yield f'<td{css}><b>{escape(action.capitalize())}</b> · {out}</td>'
        yield '</tr>'
    yield '</tbody></table></div>'


def _candidates(data):
    plans = data["candidates"]
    if not plans:
        return
    if "hidden" in data:
        yield from hidden_review.controllers(plans)
    else:
        yield from _policies(data)
    if "cases" in data:
        yield (f'<p>Each build starts with {data["cases"]} cases across all supplied laws. '
               'Every selected test runs twice. Patches are separate alternatives.</p>')
    if "proof_limit" in data:
        yield (f'<h3>Beyond the training depth</h3><p>Up to {data["proof_limit"]} regions per design. '
               'A certificate covers the generated controller on every history allowed by the transition '
               'tables, including loops, up to the nonwrapping u64 clock limit. Other inputs remain unspecified.</p>')
    for plan in plans:
        if "proof" in plan:
            yield from _proof(plan)
        elif plan["state"] == "verified":
            yield (f'<article class="ok"><b>#{plan["rank"]} · Passed twice</b>'
                   f'<p>{_link(plan["source"], "Generated Rust")} · {_link(plan["patch"], "Verified patch")} · '
                   f'{_link(plan["suite"]["report"], "Build report")}</p></article>')
        elif "reason" in plan:
            yield f'<article><b>#{plan["rank"]} · {plan["state"]}</b><p>{escape(plan["reason"])}</p></article>'
    if "sources" in data:
        yield '<details><summary>Acceptance tests and evidence</summary><div class="history">'
        yield '<p>' + ' · '.join(_link(path, path.rsplit("/", 1)[-1]) for path in data["sources"]) + '</p>'
        for plan in plans:
            for test in plan.get("tests", []):
                links = " · ".join(_link(log, f"Run {i}") for i, log in enumerate(test["logs"], 1))
                yield f'<p>#{plan["rank"]} · {escape(test["name"])} · {test["state"]} · {links}</p>'
        yield '</div></details>'


def _question(trial):
    if trial["state"] != "distinguished":
        reason = trial.get("reason", "No difference found within the short input search.")
        yield f'<p>Exploratory comparison · {escape(reason)}</p>'
        return
    p, q = trial["probes"][0], trial["question"]
    yield ('<article><b>Open requirement outside the model</b>'
           f'<p>From startup, is <code>{_events([*p["history"], p])}</code> (µs) allowed? '
           'If so, what should it return?</p>')
    for item in q["alternatives"]:
        label = f'{escape(item["label"])} ({item["value"]})' if item["label"] else item["value"]
        ranks = ", ".join(f"#{r}" for r in item["ranks"])
        yield (f'<p><strong>{ranks} returned {label}</strong> · '
               f'{_link(item["law"], "Try this answer")} · {q["cases"]} cases</p>')
    if not q["includes_suite"]:
        yield '<p>The laws file reached its size limit. Each answer includes only the new case.</p>'
    yield '<p class="sub">Both runs agreed. Each file assumes the observed prefix outputs. No answer is approved.</p>'
    yield f'<p>{_link(trial["source"], "Observation test")}'
    for row in p["responses"]:
        for i, path in enumerate(row["logs"], 1):
            yield " · " + _link(path, f'#{row["rank"]} run {i}')
    yield '</p></article>'


def synthesis_review(reports, laws):
    yield ('<h2 id="synthesis">State synthesis</h2>'
           '<p>These experiments leave the original verdict unchanged. Each design is evaluated separately.</p>')
    if not reports:
        yield '<p>No state machine laws were supplied.</p>'
    for data in reports:
        css = ' class="done"' if data["state"] == "verified" else ""
        yield (f'<details open{css}><summary><span>{escape(data["state"].capitalize())}</span>'
               f'{escape(data["function"])}</summary><section>')
        if "reason" in data:
            yield f'<p>{escape(data["reason"])}</p>'
        if conflict := data.get("conflict"):
            yield (f'<p>Conflicting requirements for <code>{_events(conflict["inputs"])}</code> '
                   f'give outputs {escape(str(conflict["expected"]))}.</p>')
        if "adequacy" in data:
            yield from adequacy_review(data["adequacy"])
        if data.get("families"):
            if "proof_limit" in data:
                yield '<details><summary>Exact transition tables covered by the proof search</summary>'
                for key in data["laws"]:
                    initial = escape(laws[key]["model"]["initial"])
                    yield (f'<div class="history"><b>{escape(key)}</b> · Initial state {initial}'
                           '<div class="timeline"><table>')
                    yield ('<thead><tr><th>From</th><th>Event</th><th>Delay (µs)</th>'
                           '<th>Required output</th><th>To</th></tr></thead><tbody>')
                    for row in laws[key]["model"]["transitions"]:
                        yield (f'<tr><td>{escape(row["from"])}</td><td>{escape(row["event"])}</td>'
                               f'<td>{row.get("after_us", 0)}</td><td>{row["expect"]}</td>'
                               f'<td>{escape(row["to"])}</td></tr>')
                    yield '</tbody></table></div></div>'
                yield '</details>'
            yield from _search(data)
            yield from _candidates(data)
        if trial := data.get("comparison"):
            yield from _question(trial)
        yield '</section></details>'
