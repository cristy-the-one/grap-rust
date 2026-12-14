"""Show hypothetical rule changes separately from the original decision and its evidence."""

from html import escape
import json


_STOP = {
    "no_models": "Supply a model to revise. The readings alone give no baseline for an exception.",
    "unneeded": "At least one original model fits the discovery readings. No new rule was fitted.",
    "inconsistent": "Even arbitrary fixed answers cannot fit these readings. Check the sources and case definitions.",
    "no_match": "No single replacement with up to two conditions fits. Check for missing inputs or multiple changes.",
}


def _value(value):
    return json.dumps(value, ensure_ascii=False)


def _rule(rule):
    conditions = " and ".join(f'{term["field"]} {term["op"]} {_value(term["value"])}'
                              for term in rule["conditions"])
    scope = f" when {conditions}" if conditions else " everywhere"
    return f'{rule["model"]} · {_value(rule["before"])} → {_value(rule["after"])}{scope}'


def summary(d):
    yield f'  Explanation search  {d["state"]}'
    if "candidates" not in d:
        yield '  ' + (d.get("reason") or _STOP[d["state"]])
        return
    total = len(d["candidates"])
    yield f'  {total} distinct prediction{"s" if total != 1 else ""}, {len(d["survivors"])} remaining'
    for candidate in d["candidates"][:8]:
        status = "possible" if candidate["survives"] else "refuted"
        yield f'    {candidate["id"]}  {status}  {_rule(candidate["rules"][0])}'
    if plan := d.get("plan"):
        if plan["state"] == "optimal":
            yield f'  Distinguish proposals  {plan["steps"][0]["case"]} first  worst cost {plan["worst_cost"]}'
        else:
            yield f'  Measurement plan  {plan["state"]}'
    if test := d.get("challenge"):
        yield f'  Challenge prediction  {test["case"]}  expected {test["answer"]}  cost {test["cost"]}'
    if edit := d.get("contrast"):
        yield f'  Proposed input  change {edit["field"]} on {edit["base"]} to {_value(edit["inputs"][edit["field"]])}'


def _trial(test, cases):
    inputs = cases[test["case"]]["inputs"]
    if "control" in test:
        field = test["field"]
        old = cases[test["control"]]["inputs"][field]
        return (f'Use <b>{test["control"]}</b> as the measured control. Change only <b>{field}</b> '
                f'from {escape(_value(old))} to {escape(_value(inputs[field]))}.')
    return " · ".join(f'{key} = {escape(_value(value))}' for key, value in inputs.items())


def _experiment(d, cases):
    if plan := d.get("plan"):
        if plan["state"] == "limited":
            yield '<p>Planning reached its limit. No optimal experiment is claimed.</p>'
        elif plan["state"] == "inseparable":
            yield (f'<p>Available tests cannot distinguish {" and ".join(plan["hypotheses"])}. '
                   f'They differ on {", ".join(plan["missing"])}.</p>')
        else:
            root = plan["steps"][0]
            yield (f'<h2>Which test tells them apart?</h2><p>Measure <b>{root["case"]}</b> first. '
                   f'Cost <b>{root["cost"]}</b>. The smallest worst-case total cost is '
                   f'<b>{plan["worst_cost"]}</b>.</p><p>{_trial(dict(plan, case=root["case"]), cases)}</p><ul>')
            for label, index in root["branches"].items():
                node = plan["steps"][index]
                action = (f'only {node["hypothesis"]} remains' if "hypothesis" in node
                          else f'measure <b>{node["case"]}</b> next, at most {node["worst_cost"]} more')
                yield f'<li>If <b>{escape(label)}</b>, {action}.</li>'
            yield ('</ul><p class="sub">Use a fresh source returning one label each time. '
                   'An unexpected answer can rule out every proposal.</p>')
    if test := d.get("challenge"):
        yield (f'<h2>Challenge the prediction</h2><p>Measure <b>{test["case"]}</b>. Cost {test["cost"]}. '
               f'The proposed answer is <b>{escape(test["answer"])}</b>. {_trial(test, cases)}</p>'
               f'<p class="sub">Fresh sources that must exclude this answer to refute the proposal '
               f'under the fault allowance · {test["faults_to_refute"]}</p>')
    if edit := d.get("contrast"):
        field = edit["field"]
        choices = " · ".join(f'Rule {i} predicts {escape(v)}' for i, v in edit["predictions"].items())
        yield (f'<h2>Separate two rules that agree on all listed cases</h2>'
               f'<p>Try a new version of <b>{edit["base"]}</b> with only <b>{field}</b> set to '
               f'{escape(_value(edit["inputs"][field]))}. Confirm this input is feasible and '
               f'{edit["model"]} predicts <b>{escape(edit["requires"])}</b> before using it.</p><p>{choices}</p>')


def _holdout(d, rows):
    yield ('<section class="panel"><h2>How did the forecasts fare?</h2><div class="scroll"><table>'
           '<thead><tr><th>Case and source</th><th>Reading</th><th>Matched</th>'
           '<th>Disagreed</th><th>Inconclusive</th></tr></thead><tbody>')
    for i, row in enumerate(rows[:24], 1):
        yield (f'<tr><th>{row["case"]}<small>{escape(row["source"])}</small></th>'
               f'<td>{escape(_value(row["answer"]))}</td>')
        for outcome, style in (("matched", "good"), ("contradicted", "fail"), ("inconclusive", "gap")):
            ids = [c["id"] for c in d["candidates"] if i in c["holdout"][outcome]]
            yield f'<td class="{style}">{", ".join(ids) or "—"}</td>'
        yield '</tr>'
    yield '</tbody></table></div>'
    if len(rows) > 24:
        yield '<p>Showing the first 24 readings. The full report includes every test.</p>'
    if d["state"] == "refuted":
        yield '<p class="fail">All proposed tables failed. No rule was changed to fit the held-out results.</p>'
    yield '</section>'


def render(report):
    d = report["discovery"]
    yield '<section class="panel"><h2>What could explain the exception?</h2>'
    if "candidates" not in d:
        yield f'<p>{escape(d.get("reason") or _STOP[d["state"]])}</p></section>'
        return
    candidates = d["candidates"]
    yield ('<p class="sub">These proposals leave the original decision unchanged. They minimize faulty '
           'sources first, then conditions. Rules with identical predictions share a row.</p>'
           '<div class="scroll"><table><thead><tr><th>Proposal</th><th>Change to the model</th>'
           '<th>Cases affected</th><th>Faulty sources needed</th></tr></thead><tbody>')
    for candidate in candidates:
        rules = candidate["rules"]
        status = '<small class="good">Possible</small>' if candidate["survives"] else '<small class="fail">Refuted</small>'
        descriptions = [(f"{i}. " if len(rules) > 1 else "") + escape(_rule(rule))
                        for i, rule in enumerate(rules[:4], 1)]
        if len(rules) > 4:
            descriptions.append(f'Plus {len(rules) - 4} more in the report')
        changed = sorted({key for rule in rules for key in rule["changed"]})
        yield (f'<tr><th>{candidate["id"]}{status}</th><td>{"<br>".join(descriptions)}</td>'
               f'<td>{", ".join(changed)}</td><td>{candidate["faults"]}</td></tr>')
    yield ('</tbody></table></div><p class="sub"><a href="hypotheses.json">Download the original proposals</a> · '
           'Use a fresh source with <code>--holdout</code> to test these forecasts without fitting again.</p></section>')
    if d["holdout_count"]:
        yield from _holdout(d, report["observations"][d["fit_count"]:])
    if any(key in d for key in ("plan", "challenge", "contrast")):
        yield '<section class="panel">'
        yield from _experiment(d, report["spec"]["cases"])
        yield '</section>'
