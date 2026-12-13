"""Show unanswered requirement questions separately from the acceptance verdict."""

from html import escape

from .diagnosis_review import _events, _link


def _ranks(numbers):
    return ", ".join(f"#{i}" for i in numbers)


def _matrix(trial):
    yield ('<div class="timeline"><table class="responses"><thead><tr>'
           '<th>Question</th><th>Events from startup (µs)</th><th>Last delay</th><th>Original</th>')
    for rank in trial["ranks"]:
        yield f'<th>#{rank}</th>'
    yield '</tr></thead><tbody>'
    original = trial["original"].get("responses", [])
    for i, p in enumerate(trial["probes"]):
        actual = original[i].get("actual", "—") if original else "—"
        yield (f'<tr><td>Q{p["number"]}</td><td><code>{_events([*p["history"], p])}</code></td>'
               f'<td>{p["after_us"]} µs</td><td><strong>{actual}</strong></td>')
        for row in p["responses"]:
            css = ' class="different"' if actual != "—" and row["actual"] != actual else ""
            yield f'<td{css}>{row["actual"]}</td>'
        yield '</tr>'
    yield '</tbody></table></div>'


def _question(p, q):
    gap = p["gap"]
    if gap["kind"] == "timing":
        times = ", ".join(map(str, gap["declared_us"]))
        issue = (f'Step {gap["step"]} uses a delay of {gap["after_us"]} µs for <code>{escape(gap["event"])}</code>. '
                 f'The laws list {times} µs here.')
    else:
        issue = f'No law defines <code>{escape(gap["event"])}</code> at step {gap["step"]} of this sequence.'
    pairs = len(p["separates"])
    yield (f'<details><summary>Q{p["number"]} · <code>{_events([*p["history"], p])}</code>'
           f' · Separates {pairs} {"pair" if pairs == 1 else "pairs"}</summary><div class="history">'
           f'<p>{issue} Is the sequence allowed? If so, what should <code>{escape(p["event"])}</code> return?</p>')
    if p["history"]:
        prefix = ", ".join(f'{escape(r["event"])} returned {r["expect"]}' for r in p["history"])
        yield f'<p>All designs agreed on the earlier outputs. {prefix}.</p>'
    lo, hi = p["interval_us"]
    if lo == hi:
        interval = f'exactly {lo} µs'
    elif hi == 2**64 - 1 - (p["us"] - p["after_us"]):
        interval = f'{lo} µs up to the clock limit'
    else:
        interval = f'{lo} through {hi} µs'
    yield (f'<p>With the earlier times fixed, the models predict this pattern for a final delay of '
           f'{interval}. Rust ran the {p["after_us"]} µs case twice.</p>')
    for item in q["alternatives"]:
        label = f'{escape(item["label"])} ({item["value"]})' if item["label"] else item["value"]
        yield (f'<p><strong>{label}</strong> · {_ranks(item["ranks"])} · '
               f'{_link(item["law"], "Try this answer")} · {q["cases"]} cases</p>')
    if not q["includes_suite"]:
        yield '<p>The suite reached its size limit. Each file contains just the new case.</p>'
    yield '</div></details>'


def _logs(trial):
    scope = ('The interview selects one question from the current designs.'
             if trial.get("selection") == "adaptive" else
             'The minimum applies to this fixed set of designs and this depth.')
    yield ('<details><summary>Search scope and execution logs</summary><div class="history">'
           f'<p>Explored {trial["cells"]} symbolic regions over all nondecreasing integer µs clocks, including '
           f'simultaneous events. Found {trial["partitions"]} distinct ways to group designs by response. '
           f'Each sequence ends at the first disagreement. {scope} {_link(trial["source"], "Rust observation tests")}</p>')
    original = trial["original"]
    for i, run in enumerate([original, *trial["runs"]]):
        name = f'#{run["rank"]}' if i else "Original"
        if "report" in run:
            yield f'<p>{_link(run["report"], name + " build")}'
            for k, p in enumerate(trial["probes"]):
                if not i and not original.get("responses"):
                    continue
                row = p["responses"][i - 1] if i else original["responses"][k]
                yield f' · Q{k + 1} ' + " / ".join(_link(log, f"Run {j}") for j, log in enumerate(row["logs"], 1))
            yield '</p>'
    yield '</div></details>'


def adequacy_review(trial):
    yield '<h3>Specification adequacy</h3>'
    depth = trial["depth"]
    if trial["state"] != "confirmed":
        messages = {
            "planned": f'With execution enabled, compare certified designs over sequences of up to {depth} events.',
            "insufficient": "At least two certified controllers are needed.",
            "no_difference": f'No first disagreement within {depth} events. Longer sequences remain open.',
        }
        message = messages.get(trial["state"], "Incomplete search. No questions confirmed.")
        if trial["state"] == "incomplete" and "reason" in trial:
            message += " " + escape(trial["reason"])
        yield f'<p>{message}</p>'
        return
    count = len(trial["questions"])
    noun = "question" if count == 1 else "questions"
    unit = "pair" if trial["pairs"] == 1 else "pairs"
    labels = sorted({(opt["value"], opt["label"]) for q in trial["questions"]
                     for opt in q["alternatives"] if opt["label"]})
    if trial.get("selection") == "adaptive":
        scope = (f'This question leaves at most {trial["worst_case"]} of these designs after an output answer. '
                 'A fresh search may discover more designs.')
    else:
        scope = f'No smaller set separates as many pairs within {depth} events.'
    yield (f'<p><strong>{count} open {noun}</strong> · {len(trial["ranks"])} certified designs · '
           f'{trial["separated"]} of {trial["pairs"]} {unit} distinguished</p>'
           f'<p>{scope} Each row starts fresh '
           'and stops at the first disagreement. Both runs agreed on each reported output.</p>')
    if labels:
        yield '<p class="sub">' + " · ".join(f'{v} = {escape(name)}' for v, name in labels) + '</p>'
    yield from _matrix(trial)
    original = trial["original"]
    if original["state"] == "measured":
        matches = _ranks(original["matches"]) or "none of the certified designs"
        yield f'<p>The original matches <strong>{matches}</strong> on these questions alone.</p>'
    else:
        yield f'<p>Original comparison incomplete. {escape(original["reason"])}</p>'
    if trial["unresolved"]:
        pairs = ", ".join(f"#{a} and #{b}" for a, b in trial["unresolved"])
        yield f'<p>Unresolved within this search · {pairs}</p>'
    yield ('<p class="sub">No answer is approved. Each proposed law assumes the earlier outputs shown '
           'in the question and covers one sequence only.</p>')
    for p, q in zip(trial["probes"], trial["questions"]):
        yield from _question(p, q)
    if count > 1:
        if "law" in trial["answers"][0]:
            links = " · ".join(_link(a["law"], _ranks(a["ranks"])) for a in trial["answers"])
            yield f'<p>Try all answers together with the original laws · {links}</p>'
        else:
            yield '<p>A joint file would exceed the suite limits. Try the individual answers above.</p>'
    yield from _logs(trial)
