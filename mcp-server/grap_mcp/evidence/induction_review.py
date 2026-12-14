"""Offline review of candidate rules, discarded hypotheses and timing alternatives."""

from html import escape

from .diagnosis_review import _events, _link
from .induction_probes import boundaries
from .review import _STYLE


_CSS = """
main{width:min(980px,94%);overflow-wrap:anywhere}
header h1{font-size:clamp(23px,3vw,32px)}
h2{font-size:20px;margin:26px 0 8px}h3{font-size:16px;margin:6px 0}
section,.card{background:white;border:1px solid #dbe3e7;border-radius:10px;padding:14px 20px;margin:10px 0}
section p,.card p{margin:6px 0}.card{border-left:4px solid #416e91}
.card.review{border-left-color:#14836e}.card.open{border-left-color:#cb762a}
.links{display:flex;gap:14px;flex-wrap:wrap;margin:8px 0;font-size:14px}
small{font-size:12px;letter-spacing:1px;text-transform:uppercase;font-weight:650}
details>div{padding:10px 18px}code{color:#20445a}
details:target{outline:2px solid #416e91;scroll-margin-top:12px}
.stats div{flex-basis:130px}summary{font-size:15px}
@media(max-width:600px){section,.card{padding:12px}.stats div{flex-basis:105px}}
"""


def _numbers(values):
    return ", ".join(map(str, values))


def _value(result, value):
    name = result["labels"].get(str(value))
    return f"{name} ({value})" if name else str(value)


def describe(result, rule):
    guard = rule["scope"]
    if guard["kind"] == "any":
        text = "From any nonterminal state"
    elif guard["kind"] == "state":
        text = f'In state {guard["state"]}'
    elif guard["entry"] is None:
        text = "At startup"
    else:
        source, event, delay = guard["entry"]
        text = f'Upon entering {guard["state"]} from {source} via {event} after {delay} µs'
    parts = [f"{event} after {delay} µs returns {_value(result, value)}"
             for event, delay, value in rule["lead"]]
    lo = rule.get("lo", 0)
    if "hi" not in rule or rule["hi"] == rule["horizon"]:
        timing = "at any delay" if lo == 0 else f"after at least {lo} µs"
    elif lo == rule["hi"]:
        timing = f"after exactly {lo} µs"
    else:
        timing = f'after {lo}–{rule["hi"]} µs'
    parts.append(f'{rule["event"]} {timing} returns {_value(result, rule["expect"])}')
    return text + ", " + ", then ".join(parts) + "."


def _probe(result, number):
    p = result["probes"][number - 1]
    return f'<a href="#p{number}">P{number}</a> <code>{_events([*p["history"], p])}</code>'


def _ambiguities(result):
    seen = set()
    for c in result["comparisons"]:
        if c["state"] == "incomplete":
            yield '<p>Timing comparison incomplete. The symbolic search reached its budget.</p>'
        numbers = list(boundaries(c))
        if not numbers or all(n in seen for n in numbers):
            continue
        heading = "Open timing decision" if c["state"] == "confirmed" else "Predicted timing difference"
        yield f'<div class="card open"><small>{heading}</small>'
        if len(numbers) > 1:
            lo, hi = c["interval_us"]
            a, b = c["ranks"]
            yield (f'<p>Designs {a} and {b} disagree at every delay from <strong>{lo} to {hi} µs</strong> '
                   'on this history. Each proposed answer covers one delay.</p>')
        for n in numbers:
            if n in seen:
                yield f'<p>See <a href="#p{n}">P{n}</a> for the shared boundary.</p>'
                continue
            seen.add(n)
            probe = result["probes"][n - 1]
            yield (f'<h3>{_probe(result, n)}</h3><p>What should {escape(probe["event"])} return '
                   f'after {probe["after_us"]} µs?</p>')
            if "question" in probe:
                q = probe["question"]
                for item in q["alternatives"]:
                    ranks = _numbers(item["ranks"])
                    label = "Design" if len(item["ranks"]) == 1 else "Designs"
                    yield (f'<p><strong>{escape(_value(result, item["value"]))}</strong> · {label} {ranks} · '
                           f'{_link(item["law"], "Try this answer")}</p>')
                if not q["includes_suite"]:
                    yield '<p>These files contain only the additional example because of suite limits.</p>'
            else:
                yield f'<p>Designs {_numbers(c["ranks"])} predict {_numbers(c["predicted"])}, respectively.</p>'
        yield '</div>'


def _rule(result, rule):
    text = {"review": "For engineering review", "modeled": "Model only",
            "no_fresh_case": "No fresh case"}[rule["state"]]
    origin = "answer" if len(rule["rounds"]) == 1 else "answers"
    yield (f'<div class="card {rule["state"]}"><small>R{rule["number"]} · {text}</small>'
           f'<h3>{escape(describe(result, rule))}</h3>'
           f'<p>Based on {origin} {_numbers(rule["rounds"])} · Hypothesis H{rule["claim"]}</p>')
    if rule["state"] == "review":
        n = len(rule["probes"])
        yield (f'<p>Every design returned the expected result twice on '
               f'{n} fresh {"example" if n == 1 else "examples"}.</p>')
        if rule["original_disagrees"]:
            yield f'<p>Original disagreed on probes {_numbers(rule["original_disagrees"])}.</p>'
        if rule["original_unknown"]:
            yield f'<p>Original inconclusive on probes {_numbers(rule["original_unknown"])}.</p>'
    yield '<div class="links">'
    for n in rule["probes"]:
        yield f'<a href="#p{n}">P{n}</a>'
    if "examples" in rule:
        yield _link(rule["examples"], f'Try the finite examples · {rule["cases"]} cases')
    if "export_issue" in rule:
        yield escape(rule["export_issue"])
    yield '</div></div>'


def _claims(result):
    for claim in result["claims"]:
        if claim["state"] == "holds":
            continue
        yield (f'<section><small>H{claim["number"]} · {claim["state"]}</small>'
               f'<h3>{escape(describe(result, claim))}</h3>')
        if w := claim.get("witness"):
            action = "returned" if result["state"] == "measured" else "predicts"
            yield (f'<p>{_probe(result, w["probe"])}</p><p>Design #{w["rank"]} {action} '
                   f'{escape(_value(result, w["actual"]))} where the hypothesis requires '
                   f'{escape(_value(result, w["expected"]))}.</p>')
        else:
            yield '<p>This scope overlaps an input excluded in the interview.</p>'
        yield '</section>'
    for skip in result["skipped"]:
        yield f'<p>Answer {skip["round"]} · {escape(skip["reason"])}</p>'


def _evidence(result):
    yield '<h2>Designs and proof files</h2><section>'
    for plan in result["designs"]:
        label = f'Earlier thresholds for #{plan["variant_of"]}' if "variant_of" in plan else "Interview design"
        cutoffs = ", ".join(f'{name} at {out["cutoff"]} µs' for name, out in plan["outputs"].items()
                            if "cutoff" in out)
        yield (f'<div class="links"><strong>#{plan["rank"]} · {label}</strong> {escape(cutoffs)}'
               f'{_link(plan["certificate"], "Certificate")}')
        if "report" in plan.get("suite", {}):
            yield _link(plan["suite"]["report"], "Suite results")
        yield '</div>'
    yield '</section><h2>Probe history</h2>'
    base = result.get("original", {}).get("responses", [])
    for i, p in enumerate(result["probes"]):
        yield (f'<details id="p{i + 1}"><summary>P{i + 1} · <code>{_events([*p["history"], p])}</code>'
               '</summary><div>')
        if "history" in p and p["history"]:
            prefix = ", ".join(f'{r["event"]}={r["expect"]}' for r in p["history"])
            yield f'<p>Earlier outputs · {escape(prefix)}</p>'
        if not p.get("responses"):
            yield '<p>No observations recorded.</p>'
        for r in [*p.get("responses", []), *base[i:i + 1]]:
            name = f'#{r["rank"]}' if "rank" in r else "Original"
            value = _value(result, r["actual"]) if "actual" in r else "inconclusive"
            yield (f'<p>{name} · {escape(value)} · {_link(r["logs"][0], "Run 1")} · '
                   f'{_link(r["logs"][1], "Run 2")}</p>')
        yield '</div></details>'


def render_induction(result):
    header = ('<!doctype html><html lang="en"><meta charset="utf-8">'
              '<meta name="viewport" content="width=device-width,initial-scale=1">'
              '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'">'
              f'<title>Grap · Rule review</title><style>{_STYLE}{_CSS}</style><main><header>'
              f'<div class="kicker">Grap · Requirement induction · Round {result["round"]}</div>'
              f'<h1>What can the answers support?</h1><p>{escape(result["method"])} · '
              f'{escape(result["law"])} · {result["state"]}</p></header>')
    parts = [header, '<div class="stats">']
    for value, name in [(len(result["answers"]), "Answers"), (len(result["designs"]), "Designs"),
                        (sum(c["state"] == "refuted" for c in result["claims"]), "Refuted hypotheses"),
                        (len(result["rules"]), "Candidate rules")]:
        parts.append(f'<div><strong>{value}</strong>{name}</div>')
    parts.append('</div>')
    if "reason" in result:
        parts.append(f'<article>Incomplete evidence · {escape(result["reason"])}</article>')
    parts.extend(_ambiguities(result))
    parts.append('<h2>Candidate rules</h2><p>Each delay starts at the preceding event or startup. '
                 'The model check covers every legal prefix including loops and every integer delay '
                 'that fits the remaining clock. Rust runs cover only the listed probes. '
                 'Other controller strategies can behave differently.</p>')
    for rule in result["rules"]:
        parts.extend(_rule(result, rule))
    parts.append('<h2>Rejected or excluded generalizations</h2>')
    parts.extend(_claims(result))
    parts.extend(_evidence(result))
    parts.append('<footer><a href="laws.json">Round laws</a> · <a href="induction.json">Full report</a>'
                 ' · No proposal has been adopted.</footer></main></html>')
    return "".join(parts)
