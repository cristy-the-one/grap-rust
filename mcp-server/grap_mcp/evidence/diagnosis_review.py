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


def diagnosis_review(data):
    if data["state"] == "planned":
        yield f'<p>State diagnosis planned for up to {data["limit"]} resets if this law fails.</p>'
        return
    if "reason" in data:
        yield f'<p>State diagnosis {escape(data["state"])} · {escape(data["reason"])}</p>'
        return
    plans = data["candidates"]
    if data["verified"]:
        yield from _comparison(data, plans[0])
    else:
        yield '<p>No tested reset explained the failure and passed every check.</p>'
    yield (f'<h3>Reset experiments · {len(plans)} of {data["available"]} tested</h3>'
           f'<p>Each edit was tested in a separate copy against the focused replay, '
           f'{data["cases"]} generated cases and any linked controls. The original source is unchanged.</p>')
    if data["verified"] > 1:
        yield (f'<p>{data["verified"]} resets passed. These checks cannot distinguish them. '
               'The ranking favors empty arms, then earlier changes.</p>')
    for plan in plans:
        yield from _candidate(plan)
    links = [_link(data["focus"], "Replay test"), _link(data["source"], "Full suite"),
             _link(data["baseline"]["report"], "Original trace report")]
    links.extend(_link(log, f'Trace {n}') for n, log in enumerate(data["baseline"]["logs"], 1))
    yield '<p class="logs">' + ' · '.join(links) + '</p>'
