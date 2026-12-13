"""Offline review of generated laws, concrete counterexamples and measured detections."""

from html import escape
import json

from .diagnosis_review import diagnosis_review
from .review import _STYLE
from .synthesis_review import synthesis_review


_CSS = """
main{overflow-wrap:anywhere}nav{display:flex;flex-wrap:wrap;gap:12px;margin:17px 0 24px}
nav a{padding:9px 14px;border:1px solid #c9d6db;border-radius:6px;background:white;text-decoration:none}
nav a:first-child{background:#125948;color:white}nav a:hover{text-decoration:underline}
h2{font-size:20px;margin:23px 0 8px}h3{font-size:16px;margin:8px 0}
pre{background:#112e40;color:#eff8ff;padding:16px;border-radius:8px;white-space:pre-wrap;overflow-wrap:anywhere}
article{background:white;padding:11px 18px;border-radius:4px}article.ok{margin:8px 0}
section p{margin:4px 0 10px}section article{padding:2px 14px;margin-bottom:8px}
.logs{font-size:14px;color:#49616d}.logs a{margin-left:14px;white-space:nowrap}footer{margin-top:24px}
.timeline{overflow-x:auto;margin:10px 0 15px}
.timeline table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}
.timeline td,.timeline th{padding:9px 12px;text-align:left;border-bottom:1px solid #e1eaef;white-space:nowrap}
.timeline th{background:#e8f1f5;color:#244a5e;font-size:13px}
.timeline .policies td:not(:first-child){white-space:normal;min-width:190px;vertical-align:top}
.timeline .policies td:first-child{width:9%}
.responses td:nth-child(4),.responses th:nth-child(4){background:#e8f1f5;color:#244a5e}
.responses td:first-child{font-weight:650;color:#9c4a0b}
.responses td:nth-child(n+3),.responses th:nth-child(n+3){text-align:center}
.responses .different{background:#f1edfc;color:#543986;font-weight:650}
.mismatch{background:#fff1df;color:#8f390a;font-weight:650}
.fits{background:#dff5ee;color:#125948;font-weight:650}
.history{padding:14px 18px}.history p:last-child{margin-bottom:0}
.history code{color:#244a5e}
"""


def _logs(label, links):
    runs = "".join(f'<a href="evidence/{escape(log)}">Run {i}</a>' for i, log in enumerate(links, 1))
    return f'<p class="logs">{escape(label)}{runs}</p>'


def _timeline(steps, labels, failure=None, passed=False):
    def value(number):
        label = labels.get(str(number))
        return f"{escape(label)} ({number})" if label else str(number)

    yield ('<div class="timeline"><table><thead><tr><th>Step</th><th>Time (µs)</th><th>State</th>'
           '<th>Event</th><th>Expected next state</th><th>Expected</th><th>Observed</th></tr></thead><tbody>')
    for i, step in enumerate(steps, 1):
        wrong = failure and i == failure["step"]
        observed = "—"
        if wrong:
            observed = failure["actual"]
        elif passed or (failure and i < failure["step"]):
            observed = step["expect"]
        yield (f'<tr class="{"mismatch" if wrong else ""}"><td>{i}</td><td>{step["us"]}</td>'
               f'<td>{escape(step["from"])}</td><td><code>{escape(step["event"])}</code></td>'
               f'<td>{escape(step["to"])}</td><td>{value(step["expect"])}</td><td>{value(observed)}</td></tr>')
    yield '</tbody></table></div>'


def _machine(law, example):
    model = law["model"]
    labels = model.get("observations", {})
    if "path" in law["driver"]:
        yield f'<p><a href="{escape(law["driver"]["path"])}">Rust event driver</a></p>'
    if "replay" in model:
        yield '<h3>Focused replay</h3>'
        yield from _timeline(law["cases"][0]["steps"], labels, example and example["failure"], law["state"] == "passed")
    else:
        yield (f'<p class="sub">{len(model["transitions"])} transitions · Depth {model["depth"]} · '
               f'{law["prefixes"]} legal nonempty prefixes</p>')
    if reduced := law.get("reduction"):
        label = {"shortest": "Shortest reproducer in this model", "bounded": "Confirmed, minimality unresolved",
                 "unconfirmed": "Replay unconfirmed"}[reduced["status"]]
        size = len(reduced["steps"])
        yield (f'<h3>{label} · {reduced["original"]} → {size} events</h3>'
               f'<p>Ruled out {reduced["ruled_out"]} of {reduced["shorter"]} shorter histories '
               'ending at the same transition.</p>')
        failure = dict(example["failure"], step=size) if reduced["confirmed"] else None
        yield from _timeline(reduced["steps"], labels, failure)
        yield _logs("Focused replay", ["reduction/confirmation/" + log for log in reduced["confirmation"]["logs"]])
        yield (f'<details><summary>Reduction trials · {len(reduced["attempts"])} of {reduced["available"]}'
               '</summary><div class="history">')
        for attempt in reduced["attempts"]:
            events = " → ".join(f'{escape(s["event"])}@{s["us"]}' for s in attempt["inputs"]["steps"])
            yield f'<p><code>{events}</code></p>'
            yield _logs(attempt["state"].capitalize(), ["reduction/trials/" + log for log in attempt["logs"]])
        yield '</div></details>'
    if example and "replay" not in model:
        yield f'<details><summary>Original history · Case {example["number"]}</summary>'
        yield from _timeline(example["inputs"]["steps"], labels, example["failure"])
        yield '</details>'
    elif not example and "replay" not in model:
        yield '<details><summary>Example history</summary>'
        yield from _timeline(law["cases"][0]["steps"], labels, passed=law["state"] == "passed")
        yield '</details>'


def _law(key, law, claim):
    state = law["state"]
    status = "Passed twice" if state == "passed" else state.capitalize()
    example = law.get("witness")
    expanded = example or "model" in law
    yield (f'<details class="{"done" if state == "passed" else ""}"{" open" if expanded else ""}>'
           f'<summary><span>{status}</span>{escape(key)} · {len(law["cases"])} '
           f'{"case" if len(law["cases"]) == 1 else "cases"}</summary><section>'
           f'<small>{escape(law["requirement"])} · {escape(law["kind"])}</small>'
           f'<h3>{escape(law["description"])}</h3><p>{escape(claim)}</p>'
           f'<p class="sub"><code>{escape(law["function"])}</code></p>')
    if law["kind"] == "state_machine":
        if diagnosis := law.get("diagnosis"):
            yield from diagnosis_review(diagnosis)
        yield from _machine(law, example)
    elif example:
        inputs = json.dumps(example["inputs"], sort_keys=True)
        yield (f'<article><b>Case {example["number"]} · Reproduced twice</b>'
               f'<pre>{escape(inputs)}</pre><p><code>{escape(example["observed"])}</code></p>'
               f'<small>Generated assertion at line {example["line"]}, column {example["column"]}</small></article>')
    yield _logs(law["test"], law.get("logs", []))
    yield '</section></details>'


def _measurement(row):
    title = {"additional": "Caught only by generated tests", "first": "First linked detection",
             "missed": "No linked test caught this edit"}[row["state"]]
    chain = " → ".join(map(escape, row["chain"]))
    yield (f'<article class="{"ok" if row["detections"] else ""}"><b>{title} · {escape(row["requirement"])}</b>'
           f'<p><code>{chain}</code></p><p><code>{escape(row["before"])} → {escape(row["after"])}</code></p>'
           f'<small>Route {row["route"]} · Edit {row["edit"]} · {row["earlier_tests"]} earlier linked tests</small>')
    for detection in row["detections"]:
        yield _logs(detection["law"], detection["logs"])
    yield '</article>'


def render_challenge(data):
    title, summary = {
        "preview": ("Generated tests ready for review", "No Rust code was executed."),
        "passed": ("All laws passed twice", "The selected tests passed on the original build."),
        "counterexample": ("Counterexample on the original build", "The same generated assertion failed twice."
                           " Each failing law stops at its first counterexample."),
        "incomplete": ("Verification incomplete", "Review the evidence before drawing a conclusion."),
        "gaps": ("Some edits went undetected", "All laws passed twice on the original build."),
    }[data["state"]]
    laws, rows = data["laws"], data["measurements"]
    cases = sum(len(law["cases"]) for law in laws.values())
    stats = [(len(laws), "Generated test" if len(laws) == 1 else "Generated tests"),
             (cases, "Planned case" if cases == 1 else "Planned cases")]
    if "existing" in data:
        prior = data["existing"]
        if prior:
            stats.append((f'{sum(s == "passed" for s in prior.values())} / {len(prior)}', "Earlier tests passed"))
        else:
            stats.append((0, "Earlier linked tests"))
        failures = sum("witness" in law for law in laws.values())
        if any("proof_limit" in d for d in data.get("synthesis", [])):
            proofs = [p.get("proof", {}).get("state") for d in data["synthesis"] for p in d["candidates"]]
            stats.extend([(failures, "Original failures"), (proofs.count("counterexample"), "Refuted by replay"),
                          (proofs.count("proved"), "Certified designs")])
        else:
            stats.append((failures, "Counterexample" if failures == 1 else "Counterexamples"))
    if rows:
        stats.append((sum(r["state"] in ("first", "additional") for r in rows), "New detections"))
    body = [f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>{escape(data["project"])} / {title}</title><style>{_STYLE}{_CSS}</style><main><header>
<div class="kicker">Grap · Executable laws · {escape(data["project"])}</div>
<h1>{title}</h1><p>{summary}</p></header><div class="stats">"""]
    body.extend(f'<div><strong>{count}</strong>{label}</div>' for count, label in stats)
    body.append('</div><nav>')
    if "synthesis" in data:
        body.append('<a href="#synthesis">State synthesis</a>')
    if regression := data.get("regression"):
        body.append(f'<a href="{escape(regression["rules"])}">Replay laws</a>'
                    f'<a href="{escape(regression["source"])}">Focused Rust test</a>')
    body.append(f'<a href="{escape(data["source"])}">Generated Rust</a>'
                '<a href="profile.json">Updated profile</a><a href="challenge.json">Full report</a>')
    if "impact" in data:
        body.append('<a href="evidence/review.html">Mutation evidence</a>')
    elif "evidence_sha256" in data:
        body.append('<a href="evidence/report.json">Execution logs and hashes</a>')
    body.append('</nav>')
    for issue in data.get("issues", []):
        body.append(f'<article><b>Incomplete evidence</b><p>{escape(issue)}</p></article>')
    if "synthesis" in data:
        body.extend(synthesis_review(data["synthesis"], laws))
    body.append('<h2>Requirements and observations</h2>')
    for key, law in sorted(laws.items(), key=lambda item: "witness" not in item[1]):
        body.extend(_law(key, law, data["claims"][law["requirement"]]))
    if rows:
        caught = sum(r["state"] != "missed" for r in rows)
        body.append(f'<h2>Detected {caught} of {len(rows)} route and edit pairs</h2>'
                    '<p>Each route counts separately. New detections and remaining gaps appear below. '
                    'The mutation evidence includes every comparison.</p>')
        for row in rows:
            if row["state"] in ("additional", "first", "missed"):
                body.extend(_measurement(row))
    body.append(f'<footer><small>Original snapshot · {escape(data["revision"])}<br>'
                f'Generated test SHA-256 · {escape(data["source_sha256"])}</small></footer></main></html>')
    return "\n".join(body)
