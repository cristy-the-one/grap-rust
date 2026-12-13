"""Present observed state, source references and counterfactual checks separately."""

from html import escape


def _link(path, label):
    return f'<a href="evidence/{escape(path)}">{label}</a>'


def _events(rows):
    return " → ".join(f'{escape(s["event"])}@{s["us"]}' for s in rows)


def _comparison(data, plan):
    field = plan["field"]
    rows = data["baseline"]["rows"]
    producer = rows[plan["writer"] - 1]
    consumer = rows[-1]
    change = rows[plan["first_difference"] - 1]
    origin, sample = producer["event"], consumer["event"]
    yield (f'<h3>Retained state in <code>self.{escape(field)}</code></h3>'
           f'<p>Step {producer["step"]} changed this field to <code>{escape(plan["retained"])}</code>. '
           f'It kept that value until <code>{escape(sample)}</code> at {consumer["us"]} µs. '
           f'The first difference with candidate 1 occurs at step {change["step"]} '
           f'(<code>{escape(change["event"])}</code>).</p>')
    yield '<div class="timeline"><table><thead><tr><th>Step</th><th>Time (µs)</th><th>Event</th>'
    yield (f'<th>{escape(field)} after</th><th>Field with reset</th><th>Output</th><th>Output with reset</th>'
           '<th>Expected</th></tr></thead><tbody>')
    for row, fixed in zip(rows, plan["correction"]["rows"]):
        highlight = ' class="mismatch"' if row["step"] == change["step"] else ""
        wrong = ' class="mismatch"' if row["actual"] != row["expected"] else ""
        yield (f'<tr><td>{row["step"]}</td><td>{row["us"]}</td><td><code>{escape(row["event"])}</code></td>'
               f'<td{highlight}>{escape(row["after"][field])}</td><td>{escape(fixed["after"][field])}</td>'
               f'<td{wrong}>{row["actual"]}</td><td>{fixed["actual"]}</td><td>{row["expected"]}</td></tr>')
    yield '</tbody></table></div>'
    yield f'<small>Original event arms in {escape(data["path"])}</small><pre>'
    for event in dict.fromkeys((origin, change["event"], sample)):
        line = next(r["line"] for r in rows if r["event"] == event)
        yield f'{line:>4}   "{escape(event)}" =&gt; {escape(data["arms"][event])}'
    yield '</pre>'
    if contrast := data["baseline"].get("contrast"):
        end = contrast[-1]
        yield (f'<p class="sub">Passing control · <code>{_events(contrast)}</code><br>'
               f'Before the final event, <code>{escape(field)} = {escape(end["before"][field])}</code>. '
               f'The controller returned {end["actual"]} as expected.</p>')


def _candidate(plan):
    status = {"verified": "Passed all checks twice", "replay_only": "Replay passed, another check failed",
              "ineffective": "Same failure", "incomplete": "Inconclusive"}[plan["state"]]
    style = ' class="ok"' if "patch" in plan else ""
    yield (f'<article{style}><b>{plan["rank"]} · {status}</b>'
           f'<p>Line {plan["line"]} · <code>{escape(plan["event"])}</code> · '
           f'<code>self.{escape(plan["field"])} = {escape(plan["initial"])}</code></p>')
    for case in plan.get("refutations", []):
        yield f'<p>{escape(case["test"])}'
        if "number" in case:
            yield f' · Case {case["number"]}'
        yield f' · {escape(case["observed"])}'
        if "failure" in case:
            yield f'<br><code>{_events(case["inputs"]["steps"][:case["failure"]["step"]])}</code>'
        yield '</p>'
    if "reason" in plan:
        yield f'<p>{escape(plan["reason"])}</p>'
    links = []
    if "patch" in plan:
        links.append(_link(plan["patch"], "Review patch"))
        links.append(_link(plan["correction"]["report"], f'Trace · first difference at step {plan["first_difference"]}'))
    if "report" in plan.get("suite", {}):
        links.append(_link(plan["suite"]["report"], "Test results"))
    yield '<p class="logs">' + ' · '.join(links) + '</p></article>'


def _resets(data, ranks):
    labels = []
    for rank in ranks:
        plan = data["candidates"][rank - 1]
        labels.append(f'#{rank} · reset <code>{escape(plan["field"])}</code> on <code>{escape(plan["event"])}</code>')
    return ", ".join(labels)


def _probe_table(comparison, selected):
    probes = sorted(comparison["probes"], key=lambda p: (p["prefix"], p["event"], p["us"]))
    yield ('<div class="timeline"><table><thead><tr><th>After step</th><th>Event</th>'
           '<th>Delay (µs)</th><th>Time (µs)</th>')
    for run in comparison["runs"]:
        yield f'<th>Reset #{run["rank"]}</th>'
    yield '</tr></thead><tbody>'
    for probe in probes:
        css = ' class="mismatch"' if probe["number"] in selected else ""
        yield (f'<tr{css}><td>{probe["prefix"]} · {escape(probe["state"])}</td>'
               f'<td><code>{escape(probe["event"])}</code></td><td>{probe["after_us"]}</td><td>{probe["us"]}</td>')
        for row in probe["responses"]:
            value = row.get("actual", "Unconfirmed")
            logs = " ".join(_link(log, str(i)) for i, log in enumerate(row["logs"], 1))
            yield f'<td>{value} <small> · Logs {logs}</small></td>'
        yield '</tr>'
    yield '</tbody></table></div>'


def _questions(data):
    comparison = data["comparison"]
    if "reason" in comparison:
        yield f'<p>Comparison {escape(comparison["state"])} · {escape(comparison["reason"])}</p>'
        return
    selected = {q["probe"] for q in comparison["questions"]}
    yield '<h3>Which behavior does the requirement allow?</h3>'
    yield (f'<p>Grap tried {len(comparison["probes"])} of {comparison["available"]} proposed inputs '
           'outside the model. These observations do not change the original verdict.</p>')
    if comparison["inconclusive"]:
        yield f'<p>Inconclusive probes · {comparison["inconclusive"]}</p>'
    for question in comparison["questions"]:
        probe = comparison["probes"][question["probe"] - 1]
        prefix = data["baseline"]["rows"][:probe["prefix"]]
        yield (f'<article><b>Open question · Probe {probe["number"]}</b>'
               f'<p><code>{_events(prefix)}</code> → <strong>{escape(probe["event"])}@{probe["us"]} µs</strong></p>'
               f'<p>May <code>{escape(probe["event"])}</code> occur {probe["after_us"]} µs later in state '
               f'<code>{escape(probe["state"])}</code>? If permitted, what must it return?</p>')
        for group in question["alternatives"]:
            value = str(group["value"])
            if group["label"]:
                value = f'{escape(group["label"])} ({value})'
            link = _link(group["law"], f'Try this expectation · {question["cases"]} cases'
                         if question["includes_suite"] else 'Try this single case')
            yield f'<p><strong>{value}</strong> · {_resets(data, group["ranks"])} · {link}</p>'
        if not question["includes_suite"]:
            yield '<p>The suite is at its size limit. Run the original laws separately.</p>'
        yield ('<p class="sub">Each file tests one possible answer. The input may be forbidden, '
               'or the required output may differ from every candidate.</p></article>')
    if comparison.get("unseparated"):
        yield (f'<p>Unresolved candidate pairs · {len(comparison["unseparated"])}. '
               f'{escape(comparison["clarification"])}</p>')
    if comparison["probes"]:
        yield '<details><summary>Observed outputs and paired logs</summary><div class="history">'
        yield from _probe_table(comparison, selected)
        links = [_link(comparison["source"], "Generated probes")]
        links.extend(_link(r["report"], f'Reset #{r["rank"]} evidence') for r in comparison["runs"])
        yield '<p class="logs">' + ' · '.join(links) + '</p></div></details>'


def diagnosis_review(data):
    if data["state"] == "planned":
        yield f'<p>State diagnosis planned for up to {data["limit"]} resets if this law fails.</p>'
        if comparison := data.get("comparison"):
            yield (f'<p>If multiple resets pass, compare up to {comparison["limit"]} inputs '
                   'outside the model in an executed challenge.</p>')
        return
    if "reason" in data:
        yield f'<p>State diagnosis {escape(data["state"])} · {escape(data["reason"])}</p>'
        return
    plans = data["candidates"]
    if "comparison" in data:
        yield from _questions(data)
    if data["verified"]:
        yield from _comparison(data, plans[0])
    else:
        yield '<p>No tested reset explained the failure and passed every check.</p>'
    yield (f'<h3>Reset experiments · {len(plans)} of {data["available"]} tested</h3>'
           f'<p>Each edit was tested in a separate copy against the focused replay, '
           f'{data["cases"]} generated cases and any linked controls. The original source is unchanged.</p>')
    if data["verified"] > 1:
        yield (f'<p>{data["verified"]} resets passed the original checks. '
               'The ranking favors empty arms, then earlier changes.</p>')
    for plan in plans:
        yield from _candidate(plan)
    links = [_link(data["focus"], "Replay test"), _link(data["source"], "Full suite"),
             _link(data["baseline"]["report"], "Original trace report")]
    links.extend(_link(log, f'Trace {n}') for n, log in enumerate(data["baseline"]["logs"], 1))
    yield '<p class="logs">' + ' · '.join(links) + '</p>'
