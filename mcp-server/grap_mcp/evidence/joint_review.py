"""Offline review of a joint interview. Ranks name structures in the source round."""

from html import escape

from . import hidden, hidden_review, joint_recovery, timed
from .deadline_review import _links, interval
from .interview_review import _CSS, disagreement, exclusion, gap_cases, guard_review, label, word
from .review import _STYLE


_JOINT = """
.scroll{overflow-x:auto}table{border-collapse:collapse;width:100%;font-size:14px}
th,td{text-align:left;padding:9px 10px;border-bottom:1px solid #e0e8eb;vertical-align:top}
thead{background:#edf4f6}td.keep{color:#106d5c;background:#f1faf6}td.drop{color:#935038}
td small,th small{display:block;color:#546a75;font-weight:400}
.choices>div{border-top:4px solid #14836e}.choices>div:nth-child(even){border-color:#416e91}
.choices code{display:inline-block}p.sub{color:#516573}.choices p{margin:4px 0}
.info{border-left:4px solid #416e91}.info strong{color:#124f70}
"""


def _timing(family, plan):
    if plan and plan["family"] == "hidden":
        return hidden.describe(plan)
    fields = [f"{e} if {timed.describe_guard(op['guard'])}" for e, op in plan["actions"].items()
              if isinstance(op, dict) and "guard" in op] if plan else []
    fields.extend(f"{timed.describe_axis(e, plan)} {interval(pair)} µs" for e, pair in family["ranges"].items())
    return ", ".join(fields)


def description(family, plan=None):
    timing = _timing(family, plan)
    return f'#{family["rank"]}  {timing or "fixed outputs"}'


def outlook(row):
    policy = row.get("policy", {})
    if not policy:
        return ""
    if policy["state"] == "limited":
        return policy["reason"]
    if policy["state"] == "partial":
        return f'The current question tree leaves {policy["unresolved"]} possibilities unresolved.'
    n = policy["worst_case"]
    result = f'The model needs at most {n} more {"answer" if n == 1 else "answers"}.'
    if policy["optimal"]:
        strategy = "first-disagreement strategy" if "timing_bound" in policy else "strategy"
        result += f" No {strategy} can guarantee fewer for this set."
    return result


def _prompt(row):
    q = row["question"]
    yield '<section><h3>From startup</h3><ol class="steps">'
    for step in [*q["history"], q]:
        yield (f'<li>{step["us"]} µs · +{step["after_us"]} µs<code>{escape(step["event"])}</code>'
               f'Output {step.get("expect", "?")}</li>')
    yield '</ol>'
    yield from guard_review(q)
    yield '<div class="choices">'
    for item in q["choices"]:
        count = len(item["structures"])
        yield (f'<div><strong>{escape(label(item))}</strong>'
               f'<p>{item["remaining"]} remaining · {count} {"structure" if count == 1 else "structures"}</p>'
               f'<code>--answer {row["key"]}={item["value"]}</code></div>')
    yield ('</div><p>Enter an output in the terminal to accept this history, including the earlier results. '
           'Any other signed 32-bit value rules out the current set.</p>'
           f'<p class="sub"><code>--answer {row["key"]}=exclude</code> · {escape(exclusion(q))}</p></section>')


def _table(row, recovered):
    choices = row.get("question", {}).get("choices", [])
    plans = {p["structure"]: p for p in row["designs"]}
    yield ('<h2>Which structures survive?</h2><section><div class="scroll"><table><thead>'
           '<tr><th>Structure</th><th>Current cutoffs</th>')
    for item in choices:
        yield f'<th>After {escape(label(item))}</th>'
    yield '</tr></thead><tbody>'
    for f in row["structures"]:
        rank = f["rank"]
        plan = plans[rank]
        if plan["family"] == "hidden":
            actions = "S0 at startup"
        else:
            actions = ", ".join(f"{e} {a}" for e, op in plan["actions"].items()
                                if (a := timed.describe_action(op)) != "keep")
        rules = [f"{e} · {timed.describe_output(out, show_cuts=False)}" for e, out in plan["outputs"].items()
                 if out["kind"] == "regions"]
        details = "".join(f"<small>{escape(rule)}</small>" for rule in rules)
        yield (f'<tr><th>#{rank} · {escape(plan["family"])}'
               f'<small>{escape(actions or "No state changes")}</small>{details}</th>')
        for item in [row, *choices]:
            entry = next((t for t in item["structures"] if t["rank"] == rank), None)
            if entry is None:
                yield '<td class="drop">Eliminated</td>'
            else:
                timing = _timing(entry, plan)
                style = "keep" if item is not row else ""
                n = entry["remaining"]
                yield (f'<td class="{style}">{escape(timing or "Fixed")}'
                       f'<small>{n} {"program" if n == 1 else "programs"}</small></td>')
        yield '</tr>'
    origin = "the recovery search" if recovered else "the source round"
    yield ('</tbody></table></div><p class="sub">Each program combines one structure and one assignment of '
           f'integer cutoffs. Ranks come from {origin}. Only the endpoint programs are built here.</p>'
           '</section>')


def _recovery(row, previous):
    search = row["recovery"]
    rejected, answer = joint_recovery.rejection(previous)
    prompt = word(rejected["question"])
    title = ("Searching with two clocks, modes and multiple cutoffs" if search.get("expanded")
             else "Searching beyond the original controllers")
    if search.get("guarded"):
        title = "Searching for conditional state updates"
    if search.get("composed"):
        title = "Searching for timed transitions into and out of a mode"
    if search.get("hidden"):
        title = "Learning hidden states from the accepted histories"
    yield (f'<section class="info"><h3>{title}</h3>'
           f'<p>Requiring <strong>{answer["value"]}</strong> on <code>{escape(prompt)}</code> '
           f'eliminated all {search["rejected"]} remaining programs. '
           'Grap kept every accepted history and exclusion.</p>')
    if search["agreement"]["state"] == "consistent":
        if search.get("guarded"):
            yield (f'<p>The tables agree on their shared inputs. Fitting policies can have several guard '
                   f'thresholds. Grap checked {search["tried"]} designs and certified {len(search["sources"])}.</p>')
        else:
            yield (f'<p>The tables agree on their shared inputs. The search found {search["fits"]} initial fits, '
                   f'tried {search["tried"]} and certified {len(search["sources"])}.</p>')
    if search.get("truncated"):
        yield '<p>The timed search reached a limit. Additional structures may fit.</p>'
    if search.get("sampled"):
        yield '<p>The build shortlist covers only a sample of fitting designs.</p>'
    yield ('<div class="links"><a href="check/search/review.html#synthesis">Synthesis and Rust checks</a>'
           '<a href="check/search/challenge.json">Search record</a></div>')
    if search["sources"]:
        yield '<details><summary>New structure numbers and proofs</summary><div class="links">'
        for item in search["sources"]:
            yield (f'<a href="check/search/evidence/{escape(item["certificate"])}">'
                   f'#{item["rank"]} · candidate {item["candidate"]}</a>')
        yield '</div></details>'
    yield '</section>'
    yield disagreement(search["agreement"])
    if "core" in search:
        yield from gap_cases(search["core"])


def _history(rows):
    yield '<h2>Decisions</h2>'
    for before, after in reversed(list(zip(rows, rows[1:]))):
        if "recovery" in after:
            yield (f'<div class="case"><a href="../round-{after["number"]:03d}/index.html">'
                   f'Recovery in round {after["number"]}</a> · {after["remaining"]} programs '
                   'after a new search with the same laws</div>')
            continue
        q, answer = before["question"], after["decision"]
        changed = {f["rank"] for f in before["structures"]} - {f["rank"] for f in after["structures"]}
        dropped = ", ".join(f"#{i}" for i in sorted(changed))
        yield (f'<div class="case"><a href="../{before["folder"]}/index.html">Question {before["number"]}</a>'
               f' · <code>{escape(word(q))}</code> · {answer["value"]}<p>'
               f'{before["remaining"]} → <strong>{after["remaining"]}</strong>'
               f'{" · Eliminated " + dropped if dropped else ""}</p>')
        if answer["why"]:
            yield f'<p>{escape(answer["why"])}</p>'
        yield '</div>'


def render_joint(previous, row):
    ctx = row["context"]
    titles = dict(asking="What should the final event return?", resolved="One program remains",
                  unresolved="Several programs still agree", conflict="No program fits the answer",
                  capacity="Suite limit reached", contradiction="Two requirements disagree",
                  model_gap="The controller grammar is too limited", no_design="No certified design found")
    parts = ['<!doctype html><html lang="en"><meta charset="utf-8">',
             '<meta name="viewport" content="width=device-width,initial-scale=1">',
             '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'">',
             f'<title>Grap · Joint interview</title><style>{_STYLE}{_CSS}{_JOINT}</style><main><header>',
             f'<div class="kicker">Grap · Structure and timing · Round {row["number"]}</div>',
             f'<h1>{titles[row["state"]]}</h1><div class="mono">{escape(row["function"])} · '
             f'Source round {ctx["origin"]} · {row["remaining"]} remaining</div></header>']
    recovered = any("recovery" in r for r in [*previous, row])
    if "recovery" in row:
        parts.extend(_recovery(row, previous))
    if "question" in row:
        parts.extend(_prompt(row))
        parts.append(f'<section class="info"><strong>{escape(outlook(row))}</strong>')
        if bound := row["policy"].get("timing_bound"):
            parts.append(f'<p>For structure #{bound["rank"]}, each answer can narrow only one cutoff. '
                         f'Its intervals require at least {bound["intervals"]} answers in the worst case.')
            if bound["rival"] is not None:
                parts.append(f' Structure #{bound["rival"]} can match every informative timing answer. '
                             'Distinguishing it requires a separate question.')
            parts.append('</p>')
        if row["policy"]["state"] != "limited":
            parts.append('<p>This assumes one of the predicted answers each time and successful verification. '
                         'Exclusions trigger a new search. '
                         '<a href="check/policy.json">Explore the modeled decision tree</a></p>')
        parts.append('</section>')
    else:
        parts.append(f'<section>{escape(row["reason"])}</section>')
        if row["state"] == "conflict":
            parts.append('<section>Use <code>--recover --run</code> on this joint interview to search for '
                         'new controllers that satisfy the full set of answers.</section>')
        if row["state"] == "model_gap":
            parts.append('<section>Use <code>--expand --run</code> to search with two clocks, multiple '
                         'timing regions and mode-dependent responses.</section>')
        elif joint_recovery.expansion(row) == "composed":
            parts.append('<section>Use <code>--expand --run</code> to search for paired timed transitions '
                         'with a shared mode and conditional timer resets.</section>')
        elif joint_recovery.expansion(row) == "guarded":
            parts.append('<section>Use <code>--expand --run</code> to search for conditional updates '
                         'based on mode, elapsed time or clock order.</section>')
    if row["structures"]:
        parts.extend(_table(row, recovered))
    if row["state"] == "resolved" and row["designs"][0]["family"] == "hidden":
        parts.append('<h2>Selected controller</h2><section><p>Start in S0. Each cell gives the output '
                     'and the next state. Delays run from the previous input or startup.</p><div class="scroll">')
        parts.extend(hidden_review.state_table(row["designs"][0]))
        parts.append('</div><p class="sub">The proof covers histories required by the laws and accepted '
                     'answers. Other inputs show predictions of this program.</p></section>')
    if "basis" in row:
        numbers = ", ".join(map(str, row["basis"]["answers"]))
        scope = ("The compact suite retains all laws through the last recovery. These additional answers "
                 "isolate one program among the recovered candidates." if recovered else
                 "These answers isolate the same program among the starting candidates.")
        parts.append(f'<section><h3>Smallest sufficient answer set · {numbers}</h3>'
                     f'<p>{scope} '
                     'Keep the full history for other implementations.</p><div class="links">'
                     '<a href="check/basis/laws.json">Compact laws</a>'
                     '<a href="check/basis/evidence/design-1/certificate.json">Certificate</a>'
                     '<a href="check/basis/evidence/design-1/verification/report.json">Suite</a></div></section>')
    if previous:
        parts.extend(_history([*previous, row]))
    parts.extend(_links(row))
    parts.append('<footer>Each time is in microseconds. The source interview is unchanged.</footer></main></html>')
    return "".join(parts)
