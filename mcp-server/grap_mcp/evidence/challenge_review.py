"""Offline review of generated laws, concrete counterexamples and measured detections."""

from html import escape
import json

from .review import _STYLE


_CSS = """
main{overflow-wrap:anywhere}nav{display:flex;flex-wrap:wrap;gap:12px;margin:17px 0 24px}
nav a{padding:9px 14px;border:1px solid #c9d6db;border-radius:6px;background:white;text-decoration:none}
nav a:first-child{background:#125948;color:white}nav a:hover{text-decoration:underline}
h2{font-size:20px;margin:23px 0 8px}h3{font-size:16px;margin:8px 0}
pre{background:#112e40;color:#eff8ff;padding:16px;border-radius:8px;white-space:pre-wrap;overflow-wrap:anywhere}
article{background:white;padding:11px 18px;border-radius:4px}article.ok{margin:8px 0}
section p{margin:4px 0 10px}section article{padding:2px 14px;margin-bottom:8px}
.logs{font-size:14px;color:#49616d}.logs a{margin-left:14px;white-space:nowrap}footer{margin-top:24px}
"""


def _logs(label, links):
    runs = "".join(f'<a href="evidence/{escape(log)}">Run {i}</a>' for i, log in enumerate(links, 1))
    return f'<p class="logs">{escape(label)}{runs}</p>'


def _law(key, law, claim):
    state = law["state"]
    status = "Passed twice" if state == "passed" else state.capitalize()
    example = law.get("witness")
    yield (f'<details class="{"done" if state == "passed" else ""}"{" open" if example else ""}>'
           f'<summary><span>{status}</span>{escape(key)} · {len(law["cases"])} cases</summary><section>'
           f'<small>{escape(law["requirement"])} · {escape(law["kind"])}</small>'
           f'<h3>{escape(law["description"])}</h3><p>{escape(claim)}</p>'
           f'<p class="sub"><code>{escape(law["function"])}</code></p>')
    if example:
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
    stats = [(len(laws), "Generated tests"), (sum(len(l["cases"]) for l in laws.values()), "Planned cases")]
    if "existing" in data:
        prior = data["existing"]
        stats.append((f'{sum(s == "passed" for s in prior.values())} / {len(prior)}', "Earlier tests passed"))
        stats.append((sum("witness" in l for l in laws.values()), "Counterexamples"))
    if rows:
        stats.append((sum(r["state"] in ("first", "additional") for r in rows), "New detections"))
    body = [f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>{escape(data["project"])} / {title}</title><style>{_STYLE}{_CSS}</style><main><header>
<div class="kicker">Grap · Executable laws · {escape(data["project"])}</div>
<h1>{title}</h1><p>{summary}</p></header><div class="stats">"""]
    body.extend(f'<div><strong>{count}</strong>{label}</div>' for count, label in stats)
    body.append(f'</div><nav><a href="{escape(data["source"])}">Generated Rust</a>'
                '<a href="profile.json">Updated profile</a><a href="challenge.json">Full report</a>')
    if "impact" in data:
        body.append('<a href="evidence/review.html">Mutation evidence</a>')
    elif "evidence_sha256" in data:
        body.append('<a href="evidence/report.json">Execution logs and hashes</a>')
    body.append('</nav>')
    for issue in data.get("issues", []):
        body.append(f'<article><b>Incomplete evidence</b><p>{escape(issue)}</p></article>')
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
