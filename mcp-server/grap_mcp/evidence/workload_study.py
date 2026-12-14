"""Compare the same design grid across complete workload scenarios."""

from collections import Counter
import csv
from io import StringIO
from itertools import product
from math import isfinite

from . import chain_design, chain_resources, decision_designs


def _fixed(profile):
    """Only service demand, bus rates and the timing of background releases may vary."""
    fixed = {"buses": sorted(profile.get("buses", {}))}
    for section in ("tasks", "frames", "background"):
        ignored = {"cost_us", "bits"}
        if section == "background":
            ignored.add("phase_us")
        fixed[section] = {key: {k: v for k, v in job.items() if k not in ignored}
                          for key, job in profile.get(section, {}).items()}
    return fixed


def _validate(report, reference):
    if not isinstance(report, dict):
        raise ValueError("expected an architecture report")
    study = report.get("synthesis")
    chosen = decision_designs._selected(study, allow_empty=True)
    evidence = {k: v for k, v in report.items() if k not in ("resources", "synthesis")}
    baseline = {k: v for k, v in reference.items() if k not in ("resources", "synthesis")}
    if evidence != baseline or study.get("request") != reference["synthesis"].get("request"):
        raise ValueError("scenarios need the same fitted evidence and search request")
    try:
        profile = report["resources"]["profile"]
        chain_resources._validate(profile, report["recordings"]["config"]["chain"]["stages"])
        axes, count, objectives = chain_design.space(study["request"], profile)
        if _fixed(profile) != _fixed(reference["resources"]["profile"]):
            raise ValueError("keep workload structure, priorities and job deadlines fixed")
    except (KeyError, AttributeError, TypeError, IndexError) as exc:
        raise ValueError("invalid workload or design profile") from exc
    if (study["count"] != count or study["axes"] != [a.key for a in axes]
            or study.get("objectives") != objectives):
        raise ValueError("inconsistent design axes or objectives")
    grid = product(*(a.choices for a in axes))
    for row, values in zip(study["designs"], grid, strict=True):
        if tuple(row["values"]) != values:
            raise ValueError("design settings differ from the search grid")
        if row["state"] == "feasible":
            for metric in chain_design.OBJECTIVES:
                value = row.get(metric)
                if (type(value) not in (int, float) or not 0 <= value <= 2**64 - 1
                        or not isfinite(value) or metric in ("worst_us", "edits") and type(value) is not int):
                    raise ValueError(f"invalid design metric {metric}")
            if row["worst_us"] > study["request"]["deadline_us"]:
                raise ValueError("feasible design exceeds deadline")
    if study.get("counts") != dict(Counter(r["state"] for r in study["designs"])):
        raise ValueError("inconsistent design counts")
    if chosen:
        pinned = chain_design.pinned(study["request"], axes, chosen["values"], profile)
        if study["choice"].get("settings") != pinned:
            raise ValueError("selected settings do not match the design")
    return chosen, axes


def combine(reports):
    reference = reports["nominal"]
    spec, neighborhood = decision_designs.question(reference)
    profiles = {}
    for name, report in reports.items():
        chosen, axes = _validate(report, reference)
        rows = report["synthesis"]["designs"]
        profiles[name] = dict(selected=chosen["id"] if chosen else None,
                              feasible=sum(r["state"] == "feasible" for r in rows))
    study = reference["synthesis"]
    goals = study["objectives"]
    # Aggregate every design, including alternatives outside the two-edit neighborhood.
    results, eligible = [], []
    for i, original in enumerate(study["designs"]):
        cases = {name: report["synthesis"]["designs"][i] for name, report in reports.items()}
        failures = {name: r.get("detail", r["state"]) for name, r in cases.items() if r["state"] != "feasible"}
        status = "never" if len(failures) == len(reports) else "sometimes" if failures else "always"
        row = dict(id=i + 1, values=original["values"], state=status, failures=failures,
                   responses={name: r["worst_us"] for name, r in cases.items() if name not in failures})
        if not failures:
            row.update({metric: max(r[metric] for r in cases.values()) for metric in chain_design.OBJECTIVES})
            eligible.append(row)
        results.append(row)
        key = f"D{i + 1}"
        if key in spec["cases"]:
            spec["models"]["schedule"][key] = "rejected" if failures else "meets limits"
            neighborhood["reasons"][key] = (next((f"{name} · {reason}" for name, reason in failures.items()),
                                                 "meets every profile"))
    spec["question"] = f'Which changes around {neighborhood["selected"]} meet every workload?'
    totals = Counter(r["state"] for r in results)
    result = dict(state="infeasible", profiles=profiles, designs=results, objectives=goals, axes=study["axes"],
                  counts={k: totals[k] for k in ("always", "sometimes", "never")})
    if eligible:
        best = min(eligible, key=lambda row: tuple(row[k] for k in goals))
        settings = chain_design.pinned(study["request"], axes, best["values"], reference["resources"]["profile"])
        choice = dict(best, settings=settings, margin_us=study["request"]["deadline_us"] - best["worst_us"])
        result.update(state="complete", choice=choice)
    return spec, neighborhood, result


def export(study):
    out = StringIO()
    writer = csv.writer(out, lineterminator="\n")
    selected = study.get("choice", {}).get("id")
    fields = [f"{name}.{field}" for name in study["profiles"] for field in ("worst_us", "failure")]
    writer.writerow(["design", "state", "selected", *study["axes"], *chain_design.OBJECTIVES, *fields])
    for row in study["designs"]:
        metrics = [row.get(k) for k in chain_design.OBJECTIVES]
        values = []
        for name in study["profiles"]:
            reason = row["failures"].get(name, "")
            if reason.lstrip().startswith(("=", "+", "-", "@")):
                reason = "'" + reason
            values.extend((row["responses"].get(name), reason))
        writer.writerow([f'D{row["id"]}', row["state"], int(selected == row["id"]), *row["values"], *metrics, *values])
    return out.getvalue()
