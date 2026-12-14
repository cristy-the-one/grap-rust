"""Offline review of a deadline interview and its executable evidence."""

from html import escape

from . import timed
from .interview_review import _CSS, exclusion, label, word
from .review import _STYLE


_STYLE_DEADLINE = """
.bar{height:12px;background:#416e91;border-radius:4px;overflow:hidden;margin:16px 0}
.bar i{display:block;height:100%;background:#14836e}
.choices>div{border-top:4px solid #14836e}.choices>div+div{border-color:#416e91}
.choices code{display:inline-block}p.sub{color:#516573}
"""


def interval(pair):
    lo, hi = pair
    return str(lo) if lo == hi else f"{lo}–{hi}"


def overview(row):
    return ", ".join(f"{e} {interval(pair)} µs" for e, pair in row["ranges"].items())


def outlook(row):
    if "worst_case_questions" in row:
        n = row["worst_case_questions"]
        return (f'At most {n} more {"answer" if n == 1 else "answers"} needed '
                'if you choose between the predicted outputs and all checks pass.')
    if row.get("indistinguishable"):
        event, (a, b) = next(iter(row["indistinguishable"].items()))
        return (f'Only {row["response_classes"]} groups can be distinguished. For example, '
                f'{event} cutoffs of {a} and {b} µs give the same responses on all permitted questions '
                'within this depth.')
    if row.get("answer_slots", 0) > 0:
        return (f'The suite has room for {row["answer_slots"]} more answers. '
                f'The worst case needs at least {row["minimum_questions"]}.')
    return ""


def _question(row):
    q = row["question"]
    yield '<section><h3>From startup</h3><ol class="steps">'
    for r in [*q["history"], q]:
        yield (f'<li>{r["us"]} µs · +{r["after_us"]} µs<code>{escape(r["event"])}</code>'
               f'Output {r.get("expect", "?")}</li>')
    first, second = q["choices"]
    ratio = first["remaining"] * 100 / row["remaining"]
    yield (f'</ol><p>The clock reference is {q["stored_us"]} µs. At this step the elapsed time is '
           f'<strong>{q["age_us"]} µs</strong>.</p><div class="bar"><i style="width:{ratio:.3f}%"></i></div>'
           '<div class="choices">')
    for item in (first, second):
        yield (f'<div><strong>{escape(label(item))}</strong><p>{escape(q["event"])} cutoff '
               f'{interval(item["range_us"])} µs · {item["remaining"]} remaining</p>'
               f'<code>--answer {row["key"]}={item["value"]}</code></div>')
    yield (f'</div><p>Enter an output in the terminal to accept this history and its earlier outputs. '
           'A different signed 32-bit value rules out this controller structure.</p>'
           f'<p><code>--answer {row["key"]}=exclude</code> · {escape(exclusion(q))}</p></section>')
    yield ('<details><summary>Why this question?</summary><div>Grap minimizes the larger surviving group over '
           f'permitted delays of declared events within {row["context"]["depth"]} steps. '
           f'At most {q["worst_case"]} assignments survive either output. '
           f'From the current ranges, at least {row["minimum_questions"]} binary answers are necessary '
           'in the worst case. Exclusions and suite limits can prevent resolution.</div></details>')


def _history(rows):
    yield '<h2>Answers and remaining choices</h2>'
    for before, after in reversed(list(zip(rows, rows[1:]))):
        q, answer = before["question"], after["decision"]
        value = answer["value"]
        suffix = f' · {escape(answer["law"])}' if "law" in answer else ""
        yield (f'<div class="case"><a href="../{before["folder"]}/index.html">Question {before["number"]}</a>'
               f' · <code>{escape(word(q))}</code> · {value}{suffix}<p>'
               f'{before["remaining"]} → <strong>{after["remaining"]}</strong> · {escape(overview(after))}</p>')
        if answer["why"]:
            yield f'<p>{escape(answer["why"])}</p>'
        yield '</div>'


def _links(row):
    base = "check/evidence/"
    yield ('<h2>Evidence</h2><section><div class="links"><a href="laws.json">All laws</a>'
           '<a href="round.json">Round record</a></div>')
    if "experiment" in row:
        original = row["experiment"]["original"]
        value = original.get("values", [None])[0]
        if value is not None:
            yield f'<p>The original returned {value} twice. Its response does not set the requirement.</p>'
        else:
            yield '<p>The original observation was inconclusive.</p>'
    for plan in row["designs"]:
        values = {e: o["cutoff"] for e, o in plan["outputs"].items() if "cutoff" in o}
        values.update({k: v for k, _, _, v in timed.cutoffs(plan)})
        summary = ", ".join(f"{timed.describe_axis(e, plan)} {v} µs" for e, v in values.items())
        if row["context"]["mode"] == "joint":
            summary = f'#{plan["structure"]} · {summary or plan["family"]}'
        yield (f'<div class="links"><strong>{escape(summary)}</strong>'
               f'<a href="{base}{plan["certificate"]}">Certificate</a>'
               f'<a href="{base}{plan["suite"]["report"]}">Suite</a>'
               f'<a href="{base}design-{plan["rank"]}/verified.patch">Patch</a>')
        if "experiment" in row:
            response = row["experiment"]["probes"][0]["responses"][plan["rank"] - 1]
            for i, log in enumerate(response["logs"], 1):
                yield f'<a href="{base}{escape(log)}">Observation {i}</a>'
        yield '</div>'
    yield '</section>'


def render_deadlines(previous, row):
    ctx = row["context"]
    titles = dict(asking="What should the final event return?", resolved="Deadline search complete",
                  unresolved="Timing remains open", conflict="Answer outside this controller",
                  capacity="Suite limit reached")
    parts = ['<!doctype html><html lang="en"><meta charset="utf-8">',
             '<meta name="viewport" content="width=device-width,initial-scale=1">',
             '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'">',
             f'<title>Grap · Deadline interview</title><style>{_STYLE}{_CSS}{_STYLE_DEADLINE}</style><main><header>',
             f'<div class="kicker">Grap · Deadline interview · Round {row["number"]}</div>',
             f'<h1>{titles[row["state"]]}</h1><div class="mono">{escape(row["function"])} · '
             f'Source round {ctx["origin"]} · Design #{ctx["design"]}</div></header>',
             f'<h2>{row["remaining"]} compatible cutoff {"assignment" if row["remaining"] == 1 else "assignments"}',
             f' · {escape(overview(row))}</h2>' if row["ranges"] else '</h2>']
    if outlook(row):
        parts.append(f'<p><strong>{escape(outlook(row))}</strong></p>')
    parts.append('<p>Counts apply to the selected controller with fixed updates and outputs. '
                 'Grap checks the endpoint programs in Rust. Intermediate counts come from the model.</p>')
    if "question" in row:
        parts.extend(_question(row))
    else:
        parts.append(f'<section>{escape(row["reason"])}</section>')
    if "boundaries" in row:
        summary = row["boundaries"]
        numbers = ", ".join(map(str, summary["answers"]))
        parts.append(f'<section><h3>Boundary answers · {numbers}</h3>'
                     '<p>These answers pin the cutoffs for the selected controller. Keep the full history '
                     'when checking other structures.</p><div class="links">'
                     '<a href="check/boundaries/laws.json">Starting laws and boundary answers</a>'
                     '<a href="check/boundaries/evidence/design-1/certificate.json">Certificate</a>'
                     '<a href="check/boundaries/evidence/design-1/verification/report.json">Suite</a>'
                     '</div></section>')
    if previous:
        parts.extend(_history([*previous, row]))
    parts.extend(_links(row))
    parts.append('<footer>Each time is in microseconds. The source interview is unchanged.</footer></main></html>')
    return "".join(parts)
