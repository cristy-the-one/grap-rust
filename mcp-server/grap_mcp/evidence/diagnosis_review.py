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
    probes = sorted(comparison["probes"], key=lambda p: (p.get("prefix", 0), p["event"], p["us"]))
    header = "History (µs)" if "rules" in comparison else "After step"
    yield (f'<div class="timeline"><table><thead><tr><th>{header}</th><th>Event</th>'
           '<th>Delay (µs)</th><th>Time (µs)</th>')
    for run in comparison["runs"]:
        yield f'<th>Reset #{run["rank"]}</th>'
    yield '</tr></thead><tbody>'
    for probe in probes:
        css = ' class="mismatch"' if probe["number"] in selected else ""
        start = (_events(probe["history"]) or "Startup") if "history" in probe else probe["prefix"]
        yield (f'<tr{css}><td>{start} · {escape(probe["state"])}</td>'
               f'<td><code>{escape(probe["event"])}</code></td><td>{probe["after_us"]}</td><td>{probe["us"]}</td>')
        for row in probe["responses"]:
            value = row.get("actual", "Unconfirmed")
            logs = " ".join(_link(log, str(i)) for i, log in enumerate(row["logs"], 1))
            yield f'<td>{value} <small> · Logs {logs}</small></td>'
        yield '</tr>'
    yield '</tbody></table></div>'


def _heatmap(probes, delays, ranks):
    histories = {}
    for probe in probes:
        name = _events(probe["history"]) or "Startup"
        histories.setdefault(name, {})[probe["after_us"]] = probe["responses"]
    yield ('<details><summary>Compare histories by delay</summary><div class="history">'
           f'<p>Columns show delays in µs. A single value means all resets agree. '
           f'Split cells show outputs in rank order ({ranks}). A question mark means unconfirmed.</p>'
           '<div class="timeline"><table><thead><tr><th>History (µs)</th>')
    yield "".join(f'<th>+{d}</th>' for d in delays) + '</tr></thead><tbody>'
    for history, columns in histories.items():
        yield f'<tr><td><code>{history}</code></td>'
        for delay in delays:
            values = [str(r.get("actual", "?")) for r in columns.get(delay, [])]
            if len(set(values)) > 1:
                yield f'<td class="mismatch">{" / ".join(values)}</td>'
            else:
                yield f'<td>{values[0] if values else "—"}</td>'
        yield '</tr>'
    yield '</tbody></table></div></div></details>'


def _rule_table(data, trial, rules):
    names = {"none_fit": "No reset fits", "supported": "Fits sampled inputs",
             "inconclusive": "Inconclusive", "conflict": "Conflicts with a law"}
    yield ('<div class="timeline"><table><thead><tr><th>Required output</th><th>Delay (µs)</th>')
    for run in trial["runs"]:
        plan = data["candidates"][run["rank"] - 1]
        yield f'<th>#{run["rank"]} · {escape(plan["event"])}</th>'
    yield '<th>Result</th><th>Hypothesis</th></tr></thead><tbody>'
    for rule in rules:
        label = f'{escape(rule["label"])} ({rule["expect"]})' if rule["label"] else rule["expect"]
        delay = "All sampled" if rule["scope"] == "state" else rule["delays_us"][0]
        yield f'<tr><td>{label}</td><td>{delay}</td>'
        for row in rule["evaluations"]:
            css = ' class="fits"' if row["state"] == "fits" else ""
            note = f' · {row["unknown"]} unknown' if row["unknown"] else ""
            yield f'<td{css}>{row["matched"]} / {rule["total"]}{note}</td>'
        if rule["conflicts"]:
            yield f'<td colspan="{len(trial["runs"])}">Declared output differs</td>'
        link = _link(rule["law"], f'{rule["cases"]} cases') if "law" in rule else "Withheld"
        yield f'<td>{names[rule["verdict"]]}</td><td>{link}</td></tr>'
    yield '</tbody></table></div>'
    for rule in rules:
        if issue := rule.get("export_issue"):
            yield f'<p>Rule {rule["number"]} · {escape(issue)}</p>'
        if rule["conflicts"]:
            yield f'<p>Rule {rule["number"]} conflicts at delays {escape(str(rule["conflicts"]))} µs.</p>'
        if "common_witness" in rule:
            probe = trial["probes"][rule["common_witness"] - 1]
            word = _events([*probe["history"], probe])
            outputs = sorted({row["actual"] for row in probe["responses"]})
            values = ", ".join(map(str, outputs))
            yield (f'<p class="sub">All resets violate the proposed output {rule["expect"]} on '
                   f'<code>{word}</code> · observed {values}</p>')


def _generalization(data, trial):
    yield '<h3>Does each answer hold across histories?</h3>'
    if "reason" in trial:
        yield f'<p>Generalization incomplete · {escape(trial["reason"])}</p>'
        return
    if trial["state"] != "complete":
        yield ('<p>Some inputs were skipped or inconclusive. A repeatable mismatch still rules out '
               'a candidate. Unknown results cannot establish a match.</p>')
    groups = {}
    for rule in trial["rules"]:
        groups.setdefault((rule["state"], rule["event"]), []).append(rule)
    for (state, event), rules in groups.items():
        delays = sorted({d for rule in rules for d in rule["delays_us"]})
        yield (f'<p>For <code>{escape(event)}</code> in state <code>{escape(state)}</code>, '
               f'Grap planned {rules[0]["histories"]} histories at delays of {", ".join(map(str, delays))} µs. '
               'Counts show how often each reset produced the proposed output. Each file tests a separate hypothesis.</p>')
        yield from _rule_table(data, trial, rules)
        probes = [p for p in trial["probes"] if (p["state"], p["event"]) == (state, event)]
        yield from _heatmap(probes, delays, ", ".join(f'#{r["rank"]}' for r in trial["runs"]))
    yield '<details><summary>All repeated observations and logs</summary><div class="history">'
    yield from _probe_table(trial, set())
    links = [_link(trial["source"], "Generated probes")]
    links.extend(_link(r["report"], f'Reset #{r["rank"]} evidence') for r in trial["runs"])
    yield '<p class="logs">' + ' · '.join(links) + '</p></div></details>'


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
    if trial := comparison.get("generalization"):
        yield from _generalization(data, trial)
    elif comparison.get("generalize_limit"):
        yield '<p>No confirmed distinguishing question was available to generalize.</p>'


def diagnosis_review(data):
    if data["state"] == "planned":
        yield f'<p>State diagnosis planned for up to {data["limit"]} resets if this law fails.</p>'
        if comparison := data.get("comparison"):
            yield (f'<p>If multiple resets pass, compare up to {comparison["limit"]} inputs '
                   'outside the model in an executed challenge.</p>')
            if cap := comparison.get("generalize_limit"):
                yield f'<p>Test possible answers on up to {cap} additional history and delay combinations.</p>'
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
