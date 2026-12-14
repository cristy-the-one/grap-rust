"""Show hypothetical changes separately from recorded observations and fitted paths."""

import csv
from html import escape
from io import StringIO

from .chain_format import ms, policy, span


def _change(changes):
    def describe(edit):
        if edit.get("bypass"):
            return "bypass"
        parts = []
        for field in ("period", "phase"):
            if field + "_us" in edit:
                parts.append(f'{field} {ms(edit[field + "_us"])} ms')
        if "transfer_us" in edit:
            parts.append(f'transfer {span(edit["transfer_us"])} ms')
        if "delivery" in edit:
            parts.append(policy(edit))
        return ", ".join(parts)

    return " · ".join(f"{task} {describe(edit)}" for task, edit in changes.items())


def _rate(values):
    return " to ".join(f"{n:+.5g}" if n else "0" for n in dict.fromkeys(values))


def _deltas(values):
    return " to ".join(("+" if n > 0 else "") + ms(n) for n in dict.fromkeys(values))


def _benefit(study):
    if study["state"] == "unavailable":
        return "All proposed baselines were refuted. No changes were evaluated."
    if study["state"] == "limited":
        return "The comparison limit was reached. The shortlist is withheld."
    if study["shortlist"]:
        return "Shortlisted changes · " + ", ".join(study["shortlist"])
    return "No change qualifies for the shortlist."


def summary(study):
    yield "  What if?  " + _benefit(study)
    if "baseline_us" in study:
        yield f'  Baseline worst case  {ms(study["baseline_us"])} ms'
    if study["deadline_us"] is not None:
        yield f'  Deadline  {ms(study["deadline_us"])} ms'
    for s in study["scenarios"]:
        if s["state"] == "exact":
            yield (f'    {s["name"]}  worst {ms(s["worst_us"])} ms  '
                   f'paired change {_deltas(s["delta_us"])} ms  extra ticks/s {_rate(s["extra_ticks_per_s"])}')
        else:
            yield f'    {s["name"]}  unresolved'


def _elapsed(ticks, onset):
    return ticks[-1] - onset


def export(report):
    if "what_if" not in report:
        return None
    study = report["what_if"]
    stream = StringIO()
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerow(["scenario", "changes", "scenario_state", "shortlisted", "chain", "evidence", "case_state",
                     "absent_tasks", "outgoing_delays_us", "extra_ticks_per_s", "deadline_us",
                     "before_min_us", "before_max_us", "after_min_us", "after_max_us",
                     "delta_min_us", "delta_max_us", "worst_onset_us",
                     "run", "line", "onset_us", "replay_before_us", "replay_after_us",
                     *(f"{key}_{field}_us" for key in ("earlier", "later")
                       for field in ("edge_from", "edge_through", "read_from", "read_through"))])
    for s in study["scenarios"]:
        for case in s["cases"]:
            links = " ".join(f'{t["name"]}={lo}..{hi}' for t in case["stages"][:-1]
                             for lo, hi in [t["transfer_us"]])
            row = [s["name"], _change(s["changes"]), s["state"], int(s["name"] in study["shortlist"]),
                   case["chain"], case["evidence"], case["state"], " ".join(case["absent"]), links,
                   case["extra_ticks_per_s"], study["deadline_us"]]
            for field in ("before_us", "after_us", "delta_us"):
                row.extend(case.get(field, ["", ""]))
            examples = case.get("examples", {})
            row.append(examples.get("worst", {}).get("onset_us"))
            if replay := case.get("replay"):
                at = replay["onset_us"]
                row.extend([replay["run"], replay["line"], at, _elapsed(replay["before_ticks"], at),
                            _elapsed(replay["after_ticks"], at)])
            else:
                row.extend([""] * 5)
            for key in ("earlier", "later"):
                for field in ("edge_us", "read_us"):
                    row.extend(examples.get(key, {}).get(field, ["", ""]))
            writer.writerow(row)
    return stream.getvalue()


def _bar(delta, scale):
    lo, hi = delta
    gain, loss = max(-lo, 0) * 50 / scale, max(hi, 0) * 50 / scale
    return (f'<span class="time">{_deltas(delta)}</span>'
            '<div style="background:#e8eef1;height:8px;position:relative;margin:5px 0" aria-hidden="true">'
            f'<i style="position:absolute;background:#12766d;right:50%;height:100%;width:{gain:.4f}%"></i>'
            f'<i style="position:absolute;background:#b85224;left:50%;height:100%;width:{loss:.4f}%"></i>'
            '<i style="position:absolute;left:50%;top:-2px;height:12px;border-left:1px solid #253a52"></i></div>')


def _shared_step(scenarios):
    """Only align replays in the table when they refer to the same original step."""
    steps = set()
    for s in scenarios:
        for case in s["cases"]:
            replay = case.get("replay")
            if not replay:
                return None
            at = replay["onset_us"]
            steps.add((replay["run"], replay["line"], at, _elapsed(replay["before_ticks"], at)))
    return next(iter(steps)) if len(steps) == 1 else None


def _table(study):
    deadline = study["deadline_us"]
    exact = [s for s in study["scenarios"] if "delta_us" in s]
    scale = max([1] + [abs(t) for s in exact for t in s["delta_us"]])
    step = _shared_step(exact)
    if step:
        run, line, at, original = step
        yield (f'<p><b>Replay</b> · {run} line {line} · The illustrated change at {ms(at)} ms '
               f'originally took {ms(original)} ms to reach the endpoint.</p>')
    yield ('<div class="scroll"><table><thead><tr><th>Proposed change</th><th>Worst (ms)</th>'
           '<th>Same onset (ms)<small>Earlier ← 0 → Later</small></th>')
    if step:
        yield '<th>Replay (ms)</th>'
    yield '<th>Extra ticks/s</th>'
    if deadline is not None:
        yield '<th>Margin (ms)</th>'
    yield '</tr></thead><tbody>'
    for s in study["scenarios"]:
        short = s["name"] in study["shortlist"]
        label = ' class="hit"' if short else ""
        yield (f'<tr{label}><th>{s["name"]}<small>{_change(s["changes"])}</small></th>')
        if s["state"] == "limited":
            yield f'<td colspan="{3 + int(deadline is not None) + int(bool(step))}">Comparison incomplete</td></tr>'
            continue
        yield f'<td>{ms(s["worst_us"])}</td><td>{_bar(s["delta_us"], scale)}</td>'
        if step:
            elapsed = [_elapsed(c["replay"]["after_ticks"], at) for c in s["cases"]]
            yield f'<td>{span([min(elapsed), max(elapsed)])}</td>'
        yield f'<td>{_rate(s["extra_ticks_per_s"])}</td>'
        if deadline is not None:
            css = ' class="bad"' if s["margin_us"] < 0 else ""
            yield f'<td{css}>{ms(s["margin_us"])}</td>'
        yield '</tr>'
    yield '</tbody></table></div>'


def _probe(key, witness):
    start, stop = witness["edge_us"]
    change = ("Hold at 1 from reset" if stop == 0 else
              f'Switch from 0 to 1 at {span([start, stop])} ms and hold')
    before, after = ((1, 0) if key == "later" else (0, 1))
    yield (f'<p><b>{key.capitalize()} response</b> · {change}. Read at {span(witness["read_us"])} ms. '
           f'Expect {before} originally and {after} after the change. The two arrivals are '
           f'{ms(witness["before_us"])} and {ms(witness["after_us"])} ms.</p>')
    for field, label in (("before_skips", "Original"), ("after_skips", "Proposed")):
        for skip in witness[field]:
            yield (f'<small>{label} · For a change at {ms(start)} ms, {skip["stage"]} write '
                   f'{skip["number"]} at {ms(skip["write_us"])} ms is {skip["reason"]}. '
                   f'The receiver uses the write at {ms(skip["used_us"])} ms.</small>')


def _details(scenario):
    cases = scenario["cases"]
    yield (f'<details><summary>{scenario["name"]} · {_change(scenario["changes"])}</summary>'
           '<div class="body">')
    # Show cases attaining the worst bound and the largest paired gain and loss.
    picks = [max(cases, key=lambda c: c["after_us"][1]), max(cases, key=lambda c: c["delta_us"][1]),
             min(cases, key=lambda c: c["delta_us"][0])]
    for i, case in enumerate(picks):
        if case in picks[:i]:
            continue
        delays = ", ".join(f'{t["name"]} {span(t["transfer_us"])} ms' for t in case["stages"][:-1]
                           if t["transfer_us"][1]) or "immediate"
        yield (f'<h3>{case["chain"]} · {case["evidence"]} · proposed transfers {delays}</h3>'
               f'<p>Step range {span(case["before_us"])} → {span(case["after_us"])} ms. '
               f'The slowest proposed step begins at {ms(case["examples"]["worst"]["onset_us"])} ms.</p>')
        if case["absent"]:
            yield f'<p>Tasks absent from this route · {", ".join(case["absent"])}</p>'
        if replay := case.get("replay"):
            at = replay["onset_us"]
            old, new = [_elapsed(replay[k], at) for k in ("before_ticks", "after_ticks")]
            yield (f'<p class="meta"><b>Replay · {replay["run"]} line {replay["line"]}</b> · '
                   f'At the illustrated onset of {ms(at)} ms the reaction changes from '
                   f'{ms(old)} to {ms(new)} ms. The proposed task ticks are '
                   + " → ".join(ms(t) for t in replay["after_ticks"]) + ' ms.</p>')
        for key in ("later", "earlier"):
            if key in case["examples"]:
                yield from _probe(key, case["examples"][key])
    yield '</div></details>'


def section(report):
    study = report["what_if"]
    if "resources" in report:
        yield ('<h2 id="what-if">Timing before CPU and bus scheduling</h2><section>'
               '<p>This comparison ignores resource costs. Use the <a href="#resources">scheduled results</a> '
               'above to check feasibility.</p>')
    else:
        yield '<h2 id="what-if">What changes the reaction time?</h2><section>'
    if study["state"] == "unavailable":
        yield f'<p>{_benefit(study)}</p></section>'
        return
    if "baseline_us" in study:
        deadline = study["deadline_us"]
        label = f' · Deadline <b>{ms(deadline)} ms</b>' if deadline is not None else ""
        yield (f'<p>Baseline worst case <b>{ms(study["baseline_us"])} ms</b>{label}. '
               'Each proposal starts from the original surviving chains. '
               'The bars show how much earlier or later the same input can reach the endpoint.</p>')
    yield f'<p class="meta"><b>{_benefit(study)}</b></p>'
    yield from _table(study)
    yield ('<p class="sub">A shortlisted change improves at least one onset on a supported chain, '
           'never slows any surviving case and meets the deadline if specified. '
           'Extra ticks count scheduled task invocations per second. Processing cost and bus load are unknown.</p>'
           '<p class="sub">These predictions assume the other settings hold. Periodic losses follow write '
           'numbers from zero, so changing a period can shift which messages are lost.</p>'
           '<a href="what-if.csv">Download all cases and test windows</a></section>')
    if any(s["state"] == "exact" for s in study["scenarios"]):
        chain = report["recordings"]["config"]["chain"]
        signal = report["recordings"]["config"]["signals"][chain["input"]]
        yield ('<h3>Replays and tests for individual cases</h3>'
               '<p>Expand a proposal for the cases with the largest delay, gain or regression. '
               'Use separate reset runs before and after the change. Times start at reset. '
               f'For {escape(signal["signal"])}, levels 0 and 1 can use {chain["levels"][0]} and '
               f'{chain["levels"][1]} {escape(signal["unit"])} respectively. '
               'Replays use the same illustrative step as the fitted chain. All proposed times are predictions.</p>')
        for scenario in study["scenarios"]:
            if scenario["state"] == "exact":
                yield from _details(scenario)
