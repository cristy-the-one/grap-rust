"""Offline review of a Cargo change, graph routes and repeated test outcomes."""

from html import escape

from .review import _STYLE


_CSS = """
main{width:min(1160px,94%)}header,article,td,th,summary,footer{overflow-wrap:anywhere}
h2{font-size:21px;margin:26px 0 10px}h3{font-size:16px;margin:0 0 6px}
.note{background:#fff1d9;padding:14px 20px;margin:14px 0;border-radius:7px}
.edits{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(345px,100%),1fr));gap:10px}
.edits section,.route{padding:16px 21px;background:white;border-radius:10px}
.edits code{display:block;padding:7px;background:#eff3f6;margin-top:8px;white-space:pre-wrap}
.edits code:last-child{background:#ffede7}.route{margin:12px 0}
.route h3 strong{float:right;color:#116855}.route h3 strong.open{color:#ab4e1b}
.route p{margin:4px 0 10px}.route .path{color:#28546a;background:#edf5fa;padding:10px;border-radius:6px}
.scroll{overflow:auto}table{width:100%;border-collapse:collapse;font-size:14px}
th,td{text-align:left;padding:9px 10px;border-bottom:1px solid #dfe6ea;vertical-align:top}
th{background:#edf1f3;color:#405665}th:first-child{min-width:190px}
td code{font-size:13px}.cell{text-align:center;min-width:115px;border-left:2px solid white}
.cell b{display:block;font-size:13px}.cell a{font-size:12px;color:inherit}
.detected,.passed{background:#dff4eb;color:#125b4b}
.survived{background:#ffedcf;color:#8f4b0d}.unreached{background:#eef1f4;color:#53626f}
.incomplete{background:#ffe1de;color:#9e252c}small{color:#536472}.route table{table-layout:auto}
.history summary{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
.history summary:before{content:"+";color:#536472}.history[open] summary:before{content:"−"}
.history summary span{float:none;margin-left:auto;color:#435b6b;font-weight:500}
.history b{font-size:12px;letter-spacing:1px;text-transform:uppercase}
.history.lost{border-left:4px solid #b93329}.lost b{color:#a12723}
.history.review{border-left:4px solid #ca7735}.history.review b{color:#994314}
.history.retained b,.history.gained b{color:#116855}
.history p{margin:6px 0}.history article{margin:8px 0}.history article p{margin:3px 0}
.history section>code{display:block;padding:9px 12px;background:#edf5fa;border-radius:6px}
.history .proof{border-color:#5595aa}.proof a{white-space:nowrap}
.source-diff{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(345px,100%),1fr));gap:8px}
.source-diff div{border-radius:5px;padding:8px 12px;background:#fff0eb}
.source-diff div:last-child{background:#e8f3fa}.source-diff code{display:block;white-space:pre-wrap}
@media(max-width:680px){.route{padding:12px}.route h3 strong{float:none;display:block}}
"""


def _links(record):
    return " · ".join(f'<a href="{escape(t["log"])}">Run {n}</a>' if "log" in t else "No log"
                      for n, t in enumerate(record["trials"], 1))


def _cell(record):
    if not record:
        return '<td class="cell unreached">Planned</td>'
    state = record["state"]
    label = {"survived": "Survived", "unreached": "Not reached", "detected": "Detected",
             "passed": "Passed", "incomplete": "Incomplete"}[state]
    location = ""
    if state == "detected":
        location = f' · L{record["trials"][0]["line"]}'
    return f'<td class="cell {state}"><b>{label}{location}</b>{_links(record)}</td>'


def _case(case):
    return (f'<td><code>{escape(case["id"])}</code><br>'
            f'<small>{escape(case["path"])} · Line {case["line"]}</small></td>')


def _routes(report):
    records = {(r["route"], r["test"], r["edit"]): r for r in report.get("comparisons", [])}
    for path in report["routes"]:
        key, chain = path["requirement"], path["chain"]
        edits = [e["id"] for e in report["edits"] if e["function"] == chain[-1]]
        cells = {(t, i): records.get((path["id"], t, i)) for t in path["tests"] for i in edits}
        status = "Planned"
        if any(cells.values()):
            found = {i for (_, i), c in cells.items() if c and c["state"] == "detected"}
            status = f"{len(found)} / {len(edits)} detected"
        elif "exit_code" in report:
            status = "Unmeasured"
        tone = "" if edits and status == f"{len(edits)} / {len(edits)} detected" else "open"
        yield (f'<section class="route" id="route-{path["id"]}"><h3><strong class="{tone}">{status}</strong>{escape(key)}'
               f' · Route {path["id"]}</h3><p>{escape(report["requirements"][key]["claim"])}</p>')
        steps = [f'{escape(name)} <small>at line {line}</small>' for name, line in zip(chain, path["lines"])]
        yield '<p class="path"><code>' + ' → '.join([*steps, escape(chain[-1])]) + '</code></p>'
        yield '<div class="scroll"><table><thead><tr><th>Selected test</th>'
        for i in edits:
            yield f'<th class="cell"><a href="#edit-{i}">M{i}</a></th>'
        yield '</tr></thead><tbody>'
        for test in path["tests"]:
            yield '<tr>' + _case(report["tests"][test]) + "".join(_cell(cells[test, i]) for i in edits) + '</tr>'
        yield '</tbody></table></div></section>'


def _history(report):
    history = report["regression"]
    prior, now = history["baseline"], history["current"]
    changed = history["changed_files"]
    profile = "same profile" if prior["profile_sha256"] == now["profile_sha256"] else "profile changed"
    lock = "" if prior["lock_sha256"] == now["lock_sha256"] else " · lockfile differs or unavailable"
    files = ", ".join(escape(p) for p in changed[:5]) or "No build inputs changed"
    if len(changed) > 5:
        files += f" and {len(changed) - 5} more"
    yield f'<p class="sub">{"Changed " if changed else ""}<code>{files}</code> · {profile}{lock}</p>'
    if report["impact_exit_code"] == 1 and not history["summary"]["lost"]:
        yield '<p class="note">The current run has detection gaps outside the protected checks.</p>'
    counts = history["summary"]
    if counts["fewer_detectors"]:
        yield (f'<p class="note">Fewer tests caught the edit in {counts["fewer_detectors"]} '
               'retained checks. Expand a check to inspect the earlier and current assertions.</p>')
    if differences := history.get("assertion_changes"):
        yield '<details open><summary>Changed assertion lines</summary>'
        for diff in differences:
            yield f'<section><h3><code>{escape(diff["test"])}</code></h3><div class="source-diff">'
            for label, path, sites in (("Previous", diff["previous_path"], diff["removed"]),
                                        ("Current", diff["current_path"], diff["added"])):
                yield f'<div><small>{label} · {escape(path)}</small>'
                for site in sites:
                    yield f'<code>{site["line"]}  {escape(site["text"])}</code>'
                if not sites:
                    yield '<code>—</code>'
                yield '</div>'
            yield '</div></section>'
        yield '</details>'
    records = {(r["route"], r["edit"], r["test"]): r for r in report["comparisons"]}
    order = ["lost", "review", "gained", "retained"]
    for check in sorted(history["checks"], key=lambda c: order.index(c["state"])):
        state = check["state"]
        old, new = check["previous"], check["current"]
        show = " open" if state in ("lost", "review") else ""
        count = len(new["detectors"]) if new else "?"
        yield (f'<details class="history {state}"{show}><summary><b>{state}</b>'
               f'{escape(check["requirement"])} · Previous M{old["edit"]}'
               f'<span>Detecting tests &nbsp; {len(old["detectors"])} → {count}</span></summary><section>')
        if "current_claim" in check:
            yield (f'<p><strong>Previous claim</strong> · {escape(check["claim"])}</p>'
                   f'<p><strong>Current claim</strong> · {escape(check["current_claim"])}</p>')
        else:
            yield f'<p>{escape(check["claim"])}</p>'
        yield f'<code>{escape(check["before"])} &nbsp; → &nbsp; {escape(check["after"])}</code>'
        path = " → ".join(escape(name) for name in check["chain"])
        if new:
            path = f'<a href="#route-{new["route"]}">{path}</a> · <a href="#edit-{new["edit"]}">M{new["edit"]}</a>'
        yield f'<p><code>{path}</code></p>'
        if check.get("reason"):
            yield f'<p><strong>{escape(check["reason"])}</strong></p>'
        names = old["detectors"].keys() | (new["detectors"].keys() if new else set())
        for test in sorted(names):
            yield f'<article class="proof"><code>{escape(test)}</code>'
            if site := old["detectors"].get(test):
                yield (f'<p>Previously caught at <code>{escape(site["path"])}:{site["line"]}</code>'
                       f' · <code>{escape(site["message"])}</code></p>')
            if new:
                row = records.get((new["route"], new["edit"], test))
                if row is None:
                    yield '<p>No longer selected for this path.</p>'
                elif row["state"] == "unreached":
                    yield '<p>Path absent in both probe runs. ' + _links(report["probed"][test]) + '</p>'
                else:
                    site = new["detectors"].get(test)
                    result = (f'Caught at <code>{escape(site["path"])}:{site["line"]}</code>'
                              if site else "Passed with the edit active")
                    yield f'<p>{result} · {_links(row)}</p>'
            yield '</article>'
        yield '</section></details>'


def render_impact(report):
    title = {None: "Impact plan", 0: "All tested edits detected", 1: "Detection gaps",
             2: "Incomplete evidence"}[report.get("exit_code")]
    changes = report["changes"]
    focus = ", ".join(changes.get("locations", [])) or "Git comparison against " + changes.get("base", "")
    stats = [(len(changes["functions"]), "Functions in scope"), (len(report["requirements"]), "Requirements"),
             (len(report["tests"]), "Selected tests"), (len(report["edits"]), "Source edits")]
    revision = report["revision"]
    if "baseline" in changes:
        revision = f'Baseline {changes["baseline"]["revision"][:12]} → Current {revision[:12]}'
        focus = "Recheck the functions from a saved impact run."
    if history := report.get("regression"):
        title = {0: "Previous detections retained", 1: "Verification regression",
                 2: "Verification needs review"}[history["exit_code"]]
        counts = history["summary"]
        stats = [(counts[k], label) for k, label in (("lost", "Lost detections"), ("retained", "Retained"),
                                                    ("review", "Need review"), ("gained", "Newly detected"))]
        focus = "Check the current run against each previously detected edit and call path."
        if report["impact_exit_code"] != 2:
            focus = f'All {len(report["tests"])} selected tests passed twice on the original and inactive probe builds.'
    body = [f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>{escape(report["project"])} / {title}</title><style>{_STYLE}{_CSS}</style><main><header>
<div class="kicker">Grap · Cargo change impact · {escape(report["project"])}</div>
<h1>{title}</h1><p>{escape(focus)}</p><p class="mono">{escape(revision)}</p></header>"""]
    body.append('<div class="stats">' + "".join(f"<div><strong>{n}</strong>{label}</div>"
                                                for n, label in stats) + "</div>")
    if "exit_code" not in report:
        body.append("<p>Static candidates only. No Cargo build or test has run.</p>")
    for gap in [*report["gaps"], report.get("blocked")]:
        if gap:
            body.append(f'<div class="note">{escape(gap)}</div>')
    if history:
        body.extend(_history(report))
    if report.get("selected"):
        body.append(f'<details><summary><span>{len(report["selected"])} tests</span>'
                    f'Selected tests covering all {len(report["results"])} requirement and edit pairs</summary>'
                    '<section><a href="selected-profile.json">Selected profile</a> · Rerun on the same change scope.')
        body.extend(f'<p><code>{escape(case)}</code></p>' for case in report["selected"])
        body.append('</section></details>')
    body.append('<h2>Changes under test</h2><div class="edits">')
    for edit in report["edits"]:
        body.append(f'<section id="edit-{edit["id"]}"><h3>M{edit["id"]} · {escape(edit["function"])}</h3>'
                    f'<small>Line {edit["line"]} · {edit["operator"].replace("_", " ")} · Original and replacement</small>'
                    f'<code>{escape(edit["before"])}</code><code>{escape(edit["after"])}</code></section>')
    body.append('</div><h2>Requirement paths</h2>')
    if report.get("comparisons"):
        body.append('<p>Each edit is active on one call path at a time. Detection requires a repeated assertion '
                    'failure at the same line in the selected test. Open either run to inspect its output.</p>')
    body.extend(_routes(report))
    if report.get("original"):
        body.append('<details><summary>Original tests and inactive probes</summary><section><div class="scroll">'
                    '<table><thead><tr><th>Test</th><th>Original</th><th>Inactive probes</th></tr></thead><tbody>')
        for name, case in report["tests"].items():
            body.append('<tr>' + _case(case) + _cell(report["original"].get(name)) +
                        _cell(report["probed"].get(name)) + '</tr>')
        body.append("</tbody></table></div></section></details>")
    link = ' · <a href="report.json">Results</a>' if "exit_code" in report else ""
    body.append(f'<footer><a href="plan.json">Plan</a>{link} · Based on explicit profile links, direct Rust calls '
                'and the selected tests. Other callers and requirements may exist.</footer></main></html>')
    return "".join(body)
