"""An offline decision record. Only the terminal accepts an engineer's answer."""

from html import escape

from . import timed
from .review import _STYLE


_CSS = """
main{width:min(940px,94%);overflow-wrap:anywhere}
header{background:#102e3d}header h1{font-size:clamp(23px,3vw,32px)}
header .mono{color:#b4d7da}h2{font-size:18px;margin:24px 0 10px}
h3{font-size:16px;margin:0}nav,section,.case{background:white;border:1px solid #dbe3e7;
border-radius:10px;padding:18px 22px;margin-top:12px}
nav,.choices,.steps,.links{display:flex;flex-wrap:wrap;gap:12px}
nav{padding:10px 20px;gap:18px}nav a,.links a{font-size:14px}
section>p{margin:8px 0}section>p:last-child{margin-bottom:0}
.steps{padding:0;list-style:none;gap:0;margin:6px 0 16px}
.steps li{flex:1 1 124px;padding:10px 12px;border-top:3px solid #63a797;background:#eef7f5}
.steps li:last-child{border-color:#ce8230;background:#fff3e3;color:#76380a}
.steps code{display:block;font-weight:650;font-size:17px}
.choices>div{flex:1 1 170px;border:1px solid #d8e6e9;border-radius:8px;padding:12px 16px}
.choices strong{font-size:18px;color:#114d50}
.choices code,.case code{background:#eef3f6;padding:3px 6px;border-radius:4px}
.choices code{display:block;margin-top:8px}
.case{padding:12px 16px}.case p{margin:4px 0}.case a{font-weight:600}
details>div{padding:12px 18px}.links{padding:6px 0}
summary{font-size:15px}.tag{color:#116855;font-weight:650}
@media(max-width:600px){section{padding:12px}.steps li{flex-basis:100%}}
"""


def word(q):
    return " -> ".join(f'{r["event"]}@{r["us"]}' for r in [*q["history"], q])


def exclusion(q):
    cut = q["exclude"]
    terms = [f"{event} after {delay} us" if delay is not None else f"{event} at any delay"
             for event, delay in zip(cut["events"], cut["delays"])]
    return "From startup, exclude " + ", then ".join(terms) + " and all extensions."


def label(choice):
    return f'{choice["value"]} · {choice["label"]}' if choice["label"] else str(choice["value"])


def ranks(numbers):
    return ", ".join(f"#{n}" for n in numbers) or "none"


def guard_line(item):
    guard, state = item["guard"], item["before"]
    if guard["kind"] == "mode":
        observed = f"mode {int(state[0])}"
    elif guard["kind"] == "age":
        stamp = state[guard["clock"] + 1]
        observed = "empty" if stamp is None else f'age {item["us"] - stamp} µs'
    else:
        observed = ", ".join(f'clock {i} {"empty" if t is None else str(t) + " µs"}'
                             for i, t in enumerate(state[1:], 1))
    result = "update enabled" if item["taken"] else "update skipped"
    return (f'#{item["rank"]} · {item["event"]}@{item["us"]} · {observed} · '
            f'{timed.describe_guard(guard)} · {result}')


def guard_lines(entries):
    """Group identical state changes at each step. Preserve the full trace in JSON."""
    if len({item["event"] for item in entries}) < 2:
        yield from map(guard_line, entries)
        return
    groups = {}
    for item in sorted(entries, key=lambda x: x["step"]):
        guard = item["guard"]
        key = (item["step"], item["taken"], tuple(item["before"]), tuple(item["after"]),
               guard["kind"], guard.get("clock"), guard.get("op"))
        groups.setdefault(key, []).append(item)
    for group in groups.values():
        item = group[0]
        before, after = item["before"], item["after"]
        condition = timed.describe_guard(item["guard"])
        if item["guard"]["kind"] == "age":
            slot = item["guard"]["clock"] + 1
            stamp = before[slot]
            age = "empty" if stamp is None else f'age {item["us"] - stamp} µs'
            condition = f"clock {slot} {age}"
        changes = ["update enabled" if item["taken"] else "update skipped"]
        if before[0] != after[0]:
            changes.append(f"mode {int(before[0])} → {int(after[0])}")
        for i in (1, 2):
            if before[i] != after[i]:
                change = "cleared" if after[i] is None else f"stamped at {after[i]} µs"
                changes.append(f"clock {i} {change}")
        yield " · ".join([f'{item["event"]}@{item["us"]}', condition, *changes, ranks(g["rank"] for g in group)])


def state_path(row):
    return " → ".join(f"S{s}" for s in row["path"])


def guard_review(q):
    if traces := q.get("state_trace"):
        yield '<details open><summary>Predicted hidden states</summary><div>'
        yield '<p>Each path starts at S0 and follows the earlier events. State numbers belong to each design.</p>'
        for trace in traces:
            yield (f'<p><b>#{trace["rank"]} · {escape(trace["timing"])}</b><br>'
                   f'<code>{state_path(trace)}</code> · {escape(q["event"])} returns '
                   f'<b>{trace["result"]}</b> and moves to S{trace["target"]}</p>')
        yield '</div></details>'
    if entries := q.get("guard_trace"):
        yield '<details open><summary>Conditional updates predicted by the models</summary><div>'
        for line in guard_lines(entries):
            yield f'<p>{escape(line)}</p>'
        yield '</div></details>'


def _prompt(row):
    q = row["question"]
    yield '<section><h3>Start with a fresh controller</h3><ol class="steps">'
    for r in [*q["history"], q]:
        value = r.get("expect", "?")
        yield (f'<li>{r["us"]} µs · +{r["after_us"]} µs<code>{escape(r["event"])}</code>'
               f'Output {value}</li>')
    yield '</ol>'
    yield from guard_review(q)
    gap = q["gap"]
    if gap["kind"] == "timing":
        listed = ", ".join(map(str, gap["declared_us"]))
        issue = f'The laws list {listed} µs for this event. The delay of {gap["after_us"]} µs is missing.'
    else:
        issue = f'The laws leave <code>{escape(gap["event"])}</code> unspecified here.'
    yield (f'<p><strong>First gap at step {gap["step"]}.</strong> {issue}</p>'
           '<p>Enter a value in the terminal. A value accepts the whole sequence and the earlier outputs shown '
           'above. You can also specify a different signed 32-bit result.</p><div class="choices">')
    for choice in q["choices"]:
        yield (f'<div><strong>{escape(label(choice))}</strong>'
               f'<code>--answer {row["key"]}={choice["value"]}</code></div>')
    yield (f'<div><strong>Exclude</strong><code>--answer {row["key"]}=exclude</code></div></div>'
           f'<p class="sub">If you choose Exclude, the interview skips this input. '
           f'{escape(exclusion(q))} The laws stay unchanged.</p></section>')
    yield ('<details><summary>Why this question was selected</summary><div>'
           f'Grap compared {q["partitions"]} possible groupings within {row["context"]["depth"]} events. '
           f'No output answer keeps more than {q["worst_case"]} of the current designs. '
           'The next search may discover more.')
    for choice in q["choices"]:
        yield f'<p>{escape(label(choice))} · {ranks(choice["ranks"])}</p>'
    actual = q["original"]
    yield ('<p>The original observation was inconclusive.</p>' if actual is None else
           f'<p>The original returned {actual} twice. Only your answer sets the requirement.</p>')
    yield '</div></details>'


def _audit(audit):
    yield ('<h2>Which decisions still matter?</h2><section>'
           f'<p>Designs that satisfy all numeric answers · <strong>{len(audit["compatible"])} of '
           f'{audit["total"]}</strong> encountered in this interview. '
           'Each row shows which earlier designs would qualify if you removed just that answer.</p>')
    for effect in audit["effects"]:
        links = []
        for w in effect["unique"]:
            proof = f'../round-{w["round"]:03d}/check/review.html#synthesis'
            links.append(f'<a href="{proof}">Round {w["round"]} #{w["rank"]}</a> '
                         f'({escape(w["event"])}@{w["us"]} returned {w["actual"]}, expected {w["expected"]})')
        outcome = " · ".join(links) or "No additional design qualifies."
        yield f'<p><strong>Without answer {effect["round"]}</strong> · {outcome}</p>'
    if audit["sufficient"] and audit["necessary"]:
        numbers = ", ".join(map(str, audit["necessary"]))
        yield (f'<p class="tag">Smallest set of answers with the same effect on these designs · {numbers}</p>')
    yield ('<p class="sub">This replays the certified controller models. A fresh search could find other designs. '
           'No answers were removed.</p></section>')


def _history(rounds):
    yield '<h2>Decision history</h2>'
    for before, after in reversed(list(zip(rounds, rounds[1:]))):
        q, answer = before["question"], after["decision"]
        value = answer["value"]
        desc = exclusion(q) if value == "exclude" else f'Require {value} · {answer["law"]}'
        yield (f'<div class="case"><a href="../{before["folder"]}/index.html">Round {before["number"]}</a>'
               f' · <code>{escape(word(q))}</code><p><strong>{escape(desc)}</strong></p>')
        if answer["why"]:
            yield f'<p>{escape(answer["why"])}</p>'
        change = after["changes"]
        yield (f'<p class="sub">Rejected from round {before["number"]} · {ranks(change["eliminated"])}'
               f' &nbsp; New in round {after["number"]} · {ranks(change["new"])}</p>')
        if change["retained"]:
            pairs = ", ".join(f'#{p["before"]} → #{p["after"]}' for p in change["retained"])
            yield f'<p class="sub">Same implementation, previous → current rank · {pairs}</p>'
        if change["unconfirmed"]:
            yield f'<p>Compatible but unconfirmed this round · {ranks(change["unconfirmed"])}</p>'
        yield '</div>'


def disagreement(agreement):
    if "witness" not in agreement:
        return ""
    witness = agreement["witness"]
    path = " → ".join(f'{r["event"]}@{r["us"]}' for r in witness["history"])
    claims = "".join(f'<li><code>{escape(c["law"])}</code> in state <code>{escape(c["state"])}</code>'
                     f' requires <strong>{c["expect"]}</strong></li>' for c in witness["claims"])
    return ('<section><h3>Same timed input, different requirements</h3>'
            f'<p>From startup in µs · <code>{escape(path)}</code></p><ul>{claims}</ul></section>')


def gap_cases(core):
    histories = core["histories"]
    yield (f'<section><h3>Why the model falls short</h3><p>These {len(histories)} of {core["total"]} histories '
           'are enough to rule out every supported controller. Times are in microseconds.</p>')
    for history in histories[:12]:
        path = " → ".join(f'{r["event"]}@{r["us"]} = {r["expect"]}' for r in history["steps"])
        yield (f'<p><strong>{escape(history["law"])} · case {history["case"]}</strong> '
               f'<code>{escape(path)}</code></p>')
    if len(histories) > 12:
        yield '<p>See the round record for all histories.</p>'
    if core["irreducible"]:
        yield '<p>Removing any one of these histories lets a supported controller fit the rest.</p>'
    else:
        yield '<p>Reduction reached its limit. A smaller set may suffice.</p>'
    yield '</section>'


def render_interview(previous, row):
    title = {"asking": "What should the final event return?", "single": "One certified design remains",
             "unresolved": "Designs still overlap", "no_design": "No certified design found",
             "capacity": "Suite limit reached", "incomplete": "Evidence incomplete"}[row["state"]]
    designs = row["designs"]
    head = (f'<!doctype html><html lang="en"><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'">'
            f'<title>Grap · Interview {row["number"]}</title><style>{_STYLE}{_CSS}</style><main><header>'
            f'<div class="kicker">Grap · Requirements interview · Round {row["number"]:02d}</div>'
            f'<h1>{title}</h1><div class="mono">{escape(row["function"])} · {row["laws"]} '
            f'{"law" if row["laws"] == 1 else "laws"} · {len(designs)} certified '
            f'{"design" if len(designs) == 1 else "designs"}</div></header>')
    parts = [head]
    if "question" in row:
        parts.extend(_prompt(row))
    else:
        parts.append(f'<section>{escape(row["reason"])}</section>')
        parts.append(disagreement(row.get("agreement", {})))
        if "core" in row:
            parts.extend(gap_cases(row["core"]))
    if row.get("audit") and len(row["audit"]["effects"]) > 1:
        parts.extend(_audit(row["audit"]))
    if previous:
        parts.extend(_history([*previous, row]))
    parts.append(f'<h2>Evidence</h2><section><p>Original build · <strong>{escape(row["original"])}</strong></p>')
    if row["failures"]:
        parts.append(f'<p>Failed laws · {escape(", ".join(row["failures"]))}</p>')
    parts.append('<div class="links"><a href="check/review.html">Build review and logs</a>'
                 '<a href="laws.json">Current laws</a><a href="round.json">Round record</a></div>')
    for d in designs:
        parts.append(f'<div class="links"><span>#{d["rank"]} · {escape(d["family"])}</span>'
                     f'<code>{d["sha256"][:12]}</code><a href="check/evidence/{escape(d["certificate"])}">Proof</a>'
                     f'<a href="check/evidence/{escape(d["patch"])}">Patch</a></div>')
    parts.append('</section><footer>Ranks belong to this round. The hash identifies the generated source. '
                 'The original project and requirements are unchanged.</footer></main></html>')
    return "".join(parts)
