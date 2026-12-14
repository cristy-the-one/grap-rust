"""Produce a reloadable impact campaign for either a checkout or an in-memory candidate."""

import json

from .cargo_impact import plan, record_assessments, selected_profile
from .cargo_runner import execute
from .impact_history import compare, record_history
from .impact_review import render_impact


def save(path, data):
    with path.open("x", encoding="utf-8") as file:
        json.dump(data, file, indent=2)
        file.write("\n")


def campaign(project, profile, changes, folder, *, limit, timeout, template=None, previous=None, select=True):
    folder.mkdir(parents=True, exist_ok=False)
    report = plan(project, profile, changes, folder / "graph", limit)
    save(folder / "plan.json", report)
    if template is not None:
        report.update(execute(project, report, template, folder, timeout))
        if not report.get("blocked"):
            record_assessments(report, folder / "graph")
        if previous:
            report["regression"] = compare(previous, report)
            report["impact_exit_code"] = report["exit_code"]
            report["exit_code"] = report["regression"]["exit_code"]
            record_history(report, folder / "graph")
        if select and (selected := selected_profile(report)):
            save(folder / "selected-profile.json", selected)
            report["selected"] = sorted({t for req in selected["requirements"] for t in req["tests"]})
        save(folder / "report.json", report)
    with (folder / "review.html").open("x", encoding="utf-8") as file:
        file.write(render_impact(report))
    return report
