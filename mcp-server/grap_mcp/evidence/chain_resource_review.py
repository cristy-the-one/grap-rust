"""Show scheduling predictions, deadline evidence and concrete blocking intervals."""

import csv
from io import StringIO

from .chain_format import ms, span


_STATUS = {"late": "End-to-end miss", "overload": "Overload", "miss": "Job deadline miss",
           "feasible": "Meets limits", "limited": "Unresolved"}


def _groups(study):
    if "baseline" in study:
        yield "Original", study["baseline"]
        yield from study["scenarios"].items()


def _issues(row, study):
    reasons = []
    for case in row["cases"]:
        schedule = study["schedules"][case["schedule"]]
        for name in schedule["overloaded"]:
            reasons.append(f'{name} at {100 * schedule["loads"][name]:.4g}%')
        for name in schedule.get("misses", []):
            reasons.append(f'{name} late by {ms(-schedule["jobs"][name]["margin_us"])} ms')
    return ", ".join(dict.fromkeys(reasons))


def _verdict(study):
    if study["state"] == "unavailable":
        return "No baseline survived the recordings."
    if study["state"] == "limited":
        return "Scheduling or comparison limit reached. The shortlist is withheld."
    if not study["scenarios"]:
        return _STATUS[study["baseline"]["state"]]
    if study["shortlist"]:
        return "Shortlist under load · " + ", ".join(study["shortlist"])
    return "No proposal qualifies under this workload."


def summary(study, *, search=False):
    label = "Original job deadlines" if search and not study["scenarios"] else "Resource scheduling"
    yield f"  {label}  " + _verdict(study)
    for name, row in _groups(study):
        bound = f'  worst {ms(row["worst_us"])} ms' if "worst_us" in row else ""
        yield f'    {name}  {_STATUS[row["state"]]}{bound}  {_issues(row, study)}'.rstrip()
        if "test" in row:
            yield "      " + _test(row["test"])


def export(report):
    if "resources" not in report:
        return None
    study = report["resources"]
    stream = StringIO()
    writer = csv.writer(stream, lineterminator="\n")
    fields = ("resource", "kind", "priority", "period_us", "cost_us", "deadline_us",
              "release_us", "start_us", "finish_us", "response_us", "margin_us")
    writer.writerow(["design", "case", "chain", "schedule", "design_state", "shortlisted", "schedule_state",
                     "delivery_min_us", "delivery_max_us", "target_us", "delta_min_us", "delta_max_us",
                     "load_percent", "job", *fields, "interference_us", "replay_onset_us",
                     "replay_before_us", "replay_after_us", "change_from_us", "change_through_us",
                     "read_from_us", "read_through_us"])
    for name, row in _groups(study):
        test = row.get("test", {})
        for index, case in enumerate(row["cases"], 1):
            s = study["schedules"][case["schedule"]]
            comparison = case.get("comparison") or {}
            delta = comparison.get("delta_us", ["", ""])
            replay = comparison.get("replay", {})
            for job_name, job in s["jobs"].items():
                work = " ".join(f"{n}={v}" for n, v in job.get("interference_us", {}).items())
                writer.writerow([name, index, case["chain"], case["schedule"], row["state"],
                                 int(name in study["shortlist"]), s["state"], *s.get("range_us", ["", ""]),
                                 study["deadline_us"], *delta, 100 * s["loads"][job["resource"]], job_name,
                                 *(job.get(k) for k in fields), work, replay.get("onset_us"),
                                 replay.get("before_us"), replay.get("after_us"), *test.get("edge_us", ["", ""]),
                                 *test.get("read_us", ["", ""])])
    return stream.getvalue()


def _table(study):
    devices = {}
    for s in study["schedules"].values():
        for job in s["jobs"].values():
            devices[job["resource"]] = job["kind"]
    yield ('<div class="scroll"><table><thead><tr><th>Design</th><th>Worst (ms)</th>'
           '<th>Same onset (ms)<small>New minus original</small></th>')
    for resource, kind in devices.items():
        kind_label = "Bus" if kind == "bus" else "CPU"
        yield f'<th>{resource}<small>{kind_label} load</small></th>'
    yield '<th>Outcome</th></tr></thead><tbody>'
    for name, row in _groups(study):
        highlight = ' class="hit"' if name in study["shortlist"] else ""
        bound = ms(row["worst_us"]) if "worst_us" in row else "—"
        margin = f'<small>Margin {ms(row["margin_us"])}</small>' if "margin_us" in row else ""
        delta = " to ".join(ms(n) for n in dict.fromkeys(row.get("delta_us", [])))
        yield f'<tr{highlight}><th style="white-space:nowrap">{name}</th><td>{bound}{margin}</td><td>{delta or "—"}</td>'
        rows = [study["schedules"][c["schedule"]] for c in row["cases"]]
        for resource in devices:
            load = max(s["loads"].get(resource, 0) for s in rows)
            label = ' class="bad"' if load > 1 else ""
            yield f'<td{label}>{100 * load:.4g}%</td>'
        style = "" if row["state"] == "feasible" else ' class="bad"'
        yield f'<td><b{style}>{_STATUS[row["state"]]}</b><small>{_issues(row, study)}</small></td></tr>'
    yield '</tbody></table></div>'


def _blocking(name, job, designs):
    response = job["response_us"]
    marker = 100 * job["deadline_us"] / response
    yield (f'<p><b>{name} on {job["resource"]}</b> · {ms(response)} ms response with a '
           f'{ms(job["deadline_us"])} ms deadline. Affects {", ".join(designs)}.</p>'
           '<div style="position:relative;background:#edf2f5;height:26px">')
    parts = []
    for interval in job["timeline"]:
        owner, start, end = interval["job"], interval["start_us"], interval["end_us"]
        offset = 100 * (start - job["release_us"]) / response
        width = 100 * (end - start) / response
        color = "#136b78" if owner == name else "#b65620"
        label = f"{owner} {ms(start)}–{ms(end)} ms"
        parts.append(label)
        yield (f'<span title="{label}" style="position:absolute;background:{color};height:100%;'
               f'left:{offset:.5f}%;width:{width:.5f}%"></span>')
    if job["timeline"][0]["start_us"] > job["release_us"]:
        parts.insert(0, "Earlier work omitted")
    deadline = ms(job["release_us"] + job["deadline_us"])
    yield (f'<span style="position:absolute;left:{marker:.5f}%;top:-3px;height:32px;'
           'border-left:3px solid #142738;box-shadow:1px 0 white"></span></div>'
           f'<p class="sub">{" · ".join(parts)} · Deadline at {deadline} ms</p>')


def _misses(study):
    groups = {}
    for design, row in _groups(study):
        for case in row["cases"]:
            s = study["schedules"][case["schedule"]]
            for name in s.get("misses", []):
                job = s["jobs"][name]
                key = (name, job["deadline_us"], job["release_us"], job["response_us"],
                       tuple((t["job"], t["start_us"], t["end_us"]) for t in job["timeline"]))
                groups.setdefault(key, (job, {}))[1][design] = None
    if groups:
        yield ('<h3>Where deadlines slip</h3><p>Blue shows the job, orange shows competing work '
               'and the vertical line marks its deadline. Times start at reset.</p>')
        for key, (job, designs) in list(groups.items())[:8]:
            yield from _blocking(key[0], job, designs)
        if len(groups) > 8:
            yield '<p>Showing eight examples. The CSV covers all jobs.</p>'


def _test(test):
    if test["state"] == "none":
        return "No common step and reading separate all surviving schedules."
    if test["state"] == "limited":
        return "The common test search exceeded its budget."
    if test["edge_us"] == [0, 0]:
        action = "Hold at 1 from reset"
    else:
        action = f'Switch input from 0 to 1 at {span(test["edge_us"])} ms and hold'
    return (f'{action}. Read at {span(test["read_us"])} ms. '
            'Expect 0 on the original and 1 on the proposed design.')


def section(report):
    study = report["resources"]
    title = "Can the tasks and messages meet their deadlines?"
    if "synthesis" in report and not study["scenarios"]:
        title = "Original job deadlines before the search"
    yield (f'<h2 id="resources">{title}</h2>'
           f'<section><p class="meta"><b>{_verdict(study)}</b></p>')
    if "baseline" not in study:
        yield '</section>'
        return
    target = study["deadline_us"]
    if target is not None:
        yield f'<p>The end-to-end target is <b>{ms(target)} ms</b>, including the final CPU job.</p>'
    yield ('<p>These are scheduling predictions. Each column covers the worst case across surviving '
           'chains and delay classes. Loads include background traffic and work.</p>')
    yield from _table(study)
    if study["scenarios"]:
        yield ('<p class="sub">A change must meet all deadlines, help a supported chain and never '
               'delay the same input on any surviving chain to qualify.</p>')
    if study["shortlist"]:
        yield ('<h3>Check the change on the bench</h3><p>Use a separate reset run for each design. '
               'The windows cover every surviving chain and delay class. Times are relative to reset.</p>')
        for name in study["shortlist"]:
            row = study["scenarios"][name]
            yield f'<p class="meta"><b>{name}</b> · {_test(row["test"])}</p>'
            replay = row["cases"][0]["comparison"].get("replay")
            if replay and all(c["comparison"].get("replay") == replay for c in row["cases"]):
                yield (f'<p>Replaying the illustrated input at {ms(replay["onset_us"])} ms '
                       f'({replay["run"]} line {replay["line"]}) under load predicts '
                       f'{ms(replay["before_us"])} ms originally and {ms(replay["after_us"])} ms '
                       'with this change.</p>')
    yield from _misses(study)
    yield ('<p class="sub">Inputs latch at release. CPUs can preempt tasks. An active frame holds the bus '
           'until it finishes. Receivers wait for both the planned delivery time and completed service.</p>'
           '<a href="resources.csv">All scheduled jobs and blocking times</a></section>')
