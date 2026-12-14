"""Explain the fault allowance, opposing answers and cost of repeat observations."""

from html import escape

from .chain_format import ms


def summary(report):
    if data := report.get("uncertainty"):
        yield (f'  Source faults allowed  {data["max_faults"]}  Minimum needed  {data["minimum_faults"]}  '
               f'Compatible assignments  {data["remaining"]} of {data["completions"]}')
        for i, row in enumerate(report["checks"][:12], 1):
            thresholds = [f'{key} needs {item["faults"]}' for key, item in row["witnesses"].items()]
            yield f'    #{i}  Minimum faulty sources  ' + ", ".join(thresholds)
    if study := report.get("workloads"):
        yield f'  Feasible under every profile  {study["counts"]["always"]} of {len(study["designs"])}'
        if best := study.get("choice"):
            yield (f'  Common design  D{best["id"]}  worst {ms(best["worst_us"])} ms  '
                   f'margin {ms(best["margin_us"])} ms')
        else:
            yield '  No design meets all supplied workloads.'


def _sources(item):
    reason = ", ".join(escape(s) for s in item["sources"])
    more = item["faults"] - len(item["sources"])
    return reason + (f" and {more} more" if more else "")


def _witness(item, limit):
    if item is None:
        return "Absent from the supplied alternatives"
    model = item["model"] or "Unspecified"
    reason = _sources(item)
    noun = "fault" if item["faults"] == 1 else "faults"
    css = "good" if item["faults"] <= limit else "gap"
    return (f'<b class="{css}">{item["faults"]} {noun}</b> · {model}'
            f'<small>{escape(item["before"])} → {escape(item["after"])}</small><small>{reason}</small>')


def answers(plan):
    root = plan["steps"][0]
    yield ('<div class="scroll"><table><thead><tr><th>If the next answer is</th><th>Possibilities left</th>'
           '<th>Then</th><th>Further cost at most</th></tr></thead><tbody>')
    for label, index in root["branches"].items():
        node = plan["steps"][index]
        if "verdict" in node:
            action = "Check " + node["verdict"]
        elif "effects" in node:
            action = " · ".join(f"#{i} {effect}" for i, effect in zip(plan["checks"], node["effects"]))
        else:
            action = ("Repeat " if node["case"] == root["case"] else "Measure ") + node["case"]
        yield (f'<tr><th>{escape(label)}</th><td>{node["remaining"]}</td>'
               f'<td>{action}</td><td>{node["worst_cost"]}</td></tr>')
    yield ('</tbody></table></div><p class="sub">Use a fresh source for each step. '
           'The plan assumes each new reading provides a single label. Recompute after an interval or a missing '
           'reading. The JSON includes every branch.</p>')


def verify(plan):
    scope = f'check #{plan["check"]}' if "check" in plan else plan["cases"][0]
    if plan["state"] == "inseparable":
        yield f'<p>Cannot verify {scope} directly without access to {", ".join(plan["missing"])}.</p>'
    elif plan["state"] == "limited":
        yield f'<p>Direct planning for {scope} reached a limit. No optimum reported.</p>'
    else:
        root = plan["steps"][0]
        yield (f'<p><b>To verify {scope} directly, measure {root["case"]} first.</b> Cost {root["cost"]}. '
               f'The smallest worst-case total cost to decide pass or fail is <b>{plan["worst_cost"]}</b>. '
               'This plan uses only readings of the cases under test and assumes no model.</p>')
        yield from answers(plan)


def bounds(report):
    data = report["uncertainty"]
    limit = data["max_faults"]
    yield ('<section class="panel"><h2>How much evidence would have to be wrong?</h2>'
           f'<p>Maximum faulty sources <b>{limit}</b> · Sources with readings <b>{len(data["sources"])}</b>. '
           f'{data["remaining"]} of {data["completions"]} answer assignments remain possible. '
           'A source counts once across all its readings.</p>')
    if conflict := report.get("conflict"):
        sample = _sources(conflict)
        yield (f'<p class="fail">Minimum faulty sources for any assignment to fit · {conflict["faults"]}. '
               f'One smallest set is {sample}. Check the readings and the assumed alternatives.</p>')
    yield ('<div class="scroll"><table><thead><tr><th>Edit</th><th>To change the answer</th>'
           '<th>To keep the answer</th></tr></thead><tbody>')
    for i, row in enumerate(report["checks"], 1):
        possible = row["witnesses"]
        yield (f'<tr><th>#{i} · {row["base"]} → {row["edit"]}</th>'
               f'<td>{_witness(possible.get("change"), limit)}</td>'
               f'<td>{_witness(possible.get("hold"), limit)}</td></tr>')
    yield ('</tbody></table></div><p class="sub">Each column gives the minimum number of faulty sources '
           'and one example within the stated alternatives. These counts give no probabilities. '
           'Direct checks use only the readings for the tested cases.</p></section>')


def workloads(study):
    counts, best = study["counts"], study.get("choice")
    yield ('<section class="panel"><h2>Across all workloads</h2>'
           f'<p>Of {len(study["designs"])} designs, <b>{counts["always"]} meet every profile</b>, '
           f'{counts["sometimes"]} meet some, and {counts["never"]} meet none.</p>')
    if best:
        yield (f'<p class="good"><b>D{best["id"]}</b> · worst response {ms(best["worst_us"])} ms · '
               f'margin {ms(best["margin_us"])} ms. <a href="robust-design.json">Replay these settings</a></p>')
        nominal = study["profiles"]["nominal"]["selected"]
        original = study["designs"][nominal - 1]["values"]
        changes = [f'{escape(field)} · {escape(str(old))} → {escape(str(new))}'
                   for field, old, new in zip(study["axes"], original, best["values"], strict=True) if old != new]
        if changes:
            yield f'<p>Changes from D{nominal}</p><ul>' + "".join(f"<li>{item}</li>" for item in changes) + "</ul>"
    else:
        yield '<p class="fail">No common feasible design in the supplied grid.</p>'
    yield ('<div class="scroll"><table><thead><tr><th>Design</th>'
           + "".join(f'<th>{k}<small>{v["feasible"]} feasible</small></th>' for k, v in study["profiles"].items())
           + '</tr></thead><tbody>')
    ids = list(dict.fromkeys(p["selected"] for p in study["profiles"].values() if p["selected"]))
    if best and best["id"] not in ids:
        ids.append(best["id"])
    for i in ids:
        row = study["designs"][i - 1]
        yield f'<tr><th>D{i}<small>{row["state"]}</small></th>'
        for name in study["profiles"]:
            if name in row["responses"]:
                yield f'<td class="good">{ms(row["responses"][name])} ms</td>'
            else:
                yield f'<td class="gap">{escape(row["failures"][name])}</td>'
        yield '</tr>'
    yield ('</tbody></table></div><p class="sub">Selections from each profile and the common choice. '
           'Ranking uses the worst reported value per objective across these profiles. '
           '<a href="workloads.csv">All settings and failures</a></p></section>')
