"""Offline review of a candidate test and its repeatable mutation evidence."""

from html import escape

from .review import _STYLE


_CSS = """
main{width:min(1110px,94%)}header,summary,section,footer{overflow-wrap:anywhere}
header p{white-space:pre-wrap}h2{font-size:19px;margin:22px 0 7px}
h3{font-size:16px;margin:0 0 8px}section{border-radius:10px;background:white;padding:18px 22px;margin:12px 0}
nav,.controls{display:flex;flex-wrap:wrap;gap:12px;margin:15px 0}
nav a{padding:10px 15px;border-radius:6px;border:1px solid #c9d6db;text-decoration:none;background:white}
nav a:first-child{background:#125948;color:white}nav a:hover{text-decoration:underline}
.controls div{background:#e3f5ec;color:#104b40;flex:1 1 270px;padding:12px 16px;border-radius:6px}
.controls a,article a{white-space:nowrap;margin-left:10px}
article{padding:5px 16px}article code{font-size:14px}
article .path{color:#315971;font-size:13px;margin:6px 0}
pre{background:#112e40;color:#eff8ff;padding:18px;border-radius:8px;white-space:pre-wrap;overflow-wrap:anywhere}
.stats{margin:12px 0}.stats strong{font-variant-numeric:tabular-nums}summary{font-size:15px}
details pre{margin:0;border-radius:0 0 8px 8px}footer{margin-top:22px}
"""


def _links(logs):
    return "".join(f'<a href="verification/{escape(log)}">Run {i}</a>' for i, log in enumerate(logs, 1))


def _candidate(data, candidate):
    title = "Generated test" if candidate["kind"] == "generate" else "Restored test link"
    yield f'<h2>{title}</h2><section><h3><code>{escape(candidate["test"])}</code></h3>'
    yield f'<small>{escape(candidate["path"])}</small>'
    if controls := candidate.get("controls"):
        yield ('<div class="controls"><div><strong>Original passed twice</strong>'
               f'{_links(controls["original"])}</div><div><strong>Inactive probes passed twice</strong>'
               f'{_links(controls["probed"])}</div></div>')
    for target in candidate.get("targets", []):
        loss = data["losses"][target["loss"]]
        previous = loss["previous"]["detectors"][candidate["source_test"]]
        status = target.get("state", "unverified")
        detected = status == "detected"
        label = "Caught twice" if detected else status.replace("_", " ")
        yield (f'<article class="{"ok" if detected else ""}"><b>{label} · {escape(loss["requirement"])}'
               f' · M{loss["current"]["edit"]} · Route {loss["current"]["route"]}</b>'
               f'<p><code>{escape(loss["before"])} → {escape(loss["after"])}</code></p>'
               f'<p class="path"><code>{" → ".join(map(escape, loss["chain"]))}</code></p>'
               f'<p>Previous line {previous["line"]} · Candidate line {target["line"]}'
               f'{_links(target.get("logs", []))}</p></article>')
    if "code" in candidate:
        yield (f'<p class="sub">Source test &nbsp;<code>{escape(candidate["source_test"])}</code></p>'
               f'<details open><summary>Proposed Rust code</summary><pre><code>{escape(candidate["code"])}</code>'
               '</pre></details>')
    yield '</section>'


def render_repair(data):
    title = {"verified": "Verified regression repair", "preview": "Candidate preview", "no_loss": "No loss found",
             "conflict": "The original build fails the recovered test",
             "review": "Review required", "unavailable": "Missing test source or coverage",
             "incomplete": "Verification incomplete", "unrecovered": "Repair unconfirmed"}[data["state"]]
    stats = [(len(data["losses"]), "Lost detections"), (len(data["candidates"]), "Candidates"),
             (len(data["recovered"]), "Recovered"), (data["summary"]["retained"], "Previously retained")]
    body = [f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>{escape(data["project"])} / {title}</title><style>{_STYLE}{_CSS}</style><main><header>
<div class="kicker">Grap · Verification repair · {escape(data["project"])}</div>
<h1>{title}</h1><p>{escape(data["message"])}</p>
<p class="mono">Current {data["revision"][:12]} · Baseline report {data["baseline_sha256"][:12]}</p></header>"""]
    body.append('<div class="stats">' + "".join(f"<div><strong>{n}</strong>{label}</div>"
                                                for n, label in stats) + "</div><nav>")
    if data["state"] == "verified":
        if "patch_sha256" in data:
            body.append('<a href="verified.patch">Verified test patch</a>')
        body.append('<a href="verified-profile.json">Updated profile</a>')
    if "verification" in data:
        body.append('<a href="verification/review.html">Full verification</a>')
    body.append('<a href="repair.json">Repair report</a></nav>')
    for failure in data.get("control_failures", []):
        body.append(f'<section><article><b>Original build · no mutation active</b>'
                    f'<p><code>{escape(failure["message"])}</code></p>'
                    f'<p>{escape(failure["path"])}:{failure["line"]} {_links(failure["logs"])}</p>'
                    '</article></section>')
    for index in data.get("missing", []):
        loss = data["losses"][index]
        body.append(f'<article>{escape(loss["requirement"])} · No candidate for '
                    f'<code>{escape(loss["before"])} → {escape(loss["after"])}</code></article>')
    for skipped in data["skipped"]:
        body.append(f'<article><code>{escape(skipped["test"])}</code> · {escape(skipped["reason"])}</article>')
    for candidate in data["candidates"]:
        body.extend(_candidate(data, candidate))
    body.append('<footer>Tests and profile links are proposed separately from the checkout. '
                'Results cover the selected edits and call paths.</footer></main></html>')
    return "".join(body)
