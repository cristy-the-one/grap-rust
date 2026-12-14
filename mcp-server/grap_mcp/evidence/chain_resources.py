"""Evaluate CPU and bus workload assumptions separately from timing-only hypotheses."""

import json
from math import lcm

from . import chain_changes, chain_schedule, chain_timing, recordings
from .state_product import MAX_US


class PriorityConflict(ValueError):
    """An assignment can put two equal priorities on one resource."""


def _name(key):
    if not isinstance(key, str) or not recordings._EVENT.fullmatch(key):
        raise ValueError("use short lowercase resource and workload names")


def _positive(value, field):
    return recordings._integer(value, 1, MAX_US, field)


def _cost(job, buses):
    if "cpu" in job:
        return job["cost_us"]
    rate = buses[job["bus"]]
    return (job["bits"] * 1_000_000 + rate - 1) // rate


def _validate(profile, stages):
    if not isinstance(profile, dict) or set(profile) - {"tasks", "buses", "frames", "background"}:
        raise ValueError("resources needs tasks and optional buses, frames and background")
    if not all(isinstance(v, dict) for v in profile.values()):
        raise ValueError("resource sections must be objects")
    names = {s["name"] for s in stages}
    if set(profile.get("tasks", {})) != names:
        raise ValueError("specify one CPU job for every task including optional tasks")
    if set(profile.get("frames", {})) - (names - {stages[-1]["name"]}):
        raise ValueError("only a sending task can have a frame")
    background = profile.get("background", {})
    buses = profile.get("buses", {})
    if len(background) > 32 or names.intersection(background) or len(buses) > 32:
        raise ValueError("use at most 32 buses and 32 background jobs with distinct names")
    for bus, rate in buses.items():
        _name(bus)
        _positive(rate, "bus bit rate")
    priorities = set()
    for section in ("tasks", "frames", "background"):
        for name, job in profile.get(section, {}).items():
            _name(name)
            if not isinstance(job, dict):
                raise ValueError(f"{name} needs a job definition")
            bus = section == "frames" or section == "background" and "bus" in job
            keys = {"bus", "bits"} if bus else {"cpu", "cost_us"}
            if section == "background":
                keys |= {"period_us", "phase_us"}
            if set(job) - {"deadline_us"} != keys | {"priority"}:
                raise ValueError(f"invalid {section} job {name}, expected {sorted(keys)} and priority")
            resource = job["bus" if bus else "cpu"]
            _name(resource)
            if bus != (resource in buses):
                raise ValueError("declare each bus bit rate and keep CPU and bus names distinct")
            if section == "background":
                p = _positive(job["period_us"], "period_us")
                recordings._integer(job["phase_us"], 0, p - 1, "phase_us")
            if "deadline_us" in job:
                _positive(job["deadline_us"], "deadline_us")
            _positive(job["bits" if bus else "cost_us"], "bits" if bus else "cost_us")
            _positive(_cost(job, buses), "service time")
            priority = recordings._integer(job["priority"], 0, MAX_US, "priority")
            if (resource, priority) in priorities:
                raise PriorityConflict(f"duplicate priority on {resource}")
            priorities.add((resource, priority))


def _streams(stages, profile):
    def stream(name, job, clock, index=None):
        p = clock["period_us"]
        return chain_schedule.Stream(name, job.get("cpu", job.get("bus")), "bus" in job,
                                     job["priority"], _cost(job, profile.get("buses", {})),
                                     job.get("deadline_us", p), p, clock["phase_us"], index)

    for i, stage in enumerate(stages):
        name = stage["name"]
        yield stream(name, profile["tasks"][name], stage, i)
        if name in profile.get("frames", {}):
            yield stream(name + " frame", profile["frames"][name], stage, i)
    for name, job in profile.get("background", {}).items():
        yield stream(name, job, job)


def _signature(stages):
    return tuple((s["name"], s["period_us"], s["phase_us"], s["transfer_us"][1],
                  tuple(sorted(s.get("delivery", {}).items()))) for s in stages)


def _comparison(old, new, budget, replay):
    if not old or not new:
        return None
    result = chain_changes.compare_windows(old.window, new.window, lcm(old.cycle, new.cycle),
                                          max(old.repeat, new.repeat), budget)
    if replay:
        at = replay["onset_us"]
        a, b = old.window(at)[0], new.window(at)[0]
        if max(a, b) <= MAX_US:
            result["replay"] = dict(run=replay["run"], line=replay["line"], onset_us=at,
                                    before_us=a - at, after_us=b - at)
    return result


def _summarize(cases, schedules, deadline):
    rows = [schedules[c["schedule"]] for c in cases]
    state = next((flag for flag in ("overload", "miss", "limited") if any(r["state"] == flag for r in rows)),
                 "feasible")
    summary = dict(state=state, cases=cases)
    if all("range_us" in r for r in rows):
        worst = max(r["range_us"][1] for r in rows)
        summary["worst_us"] = worst
        if deadline is not None:
            summary["margin_us"] = deadline - worst
            if worst > deadline and state == "feasible":
                summary["state"] = "late"
    paired = [c.get("comparison") for c in cases]
    if all(p and p["state"] == "exact" for p in paired):
        summary["delta_us"] = [min(p["delta_us"][0] for p in paired), max(p["delta_us"][1] for p in paired)]
    return summary


def _common_test(before, after, budget):
    """Find a read where every proposed schedule has reacted and every original is still low."""
    traces = before + after
    stop = max(t.repeat for t in traces) + lcm(*(t.cycle for t in traces))
    start, best = 0, None
    if stop > MAX_US:
        return dict(state="limited")
    while start < stop:
        if budget[0] < len(traces):
            return dict(state="limited")
        budget[0] -= len(traces)
        old = [t.window(start) for t in before]
        new = [t.window(start) for t in after]
        end = min(stop - 1, min(source for _, source in old + new))
        lo, hi = max(at for at, _ in new), min(at for at, _ in old) - 1
        if lo <= hi <= MAX_US:
            rank = (hi - lo, end - start)
            if best is None or rank > best[0]:
                best = rank, dict(state="found", edge_us=[start, end], read_us=[lo, hi])
        start = end + 1
    return best[1] if best else dict(state="none")


def assess(report, profile):
    """Check all surviving routes, caching schedules shared by timing alternatives."""
    _validate(profile, report["recordings"]["config"]["chain"]["stages"])
    result = report.get("holdout", report["fit"])
    study = report.get("what_if", {})
    deadline = study.get("deadline_us")
    schedules, cache, traces = {}, {}, {}
    budget = [chain_timing.MAX_CYCLE_EVENTS]
    data = dict(profile=profile, deadline_us=deadline, schedules=schedules, scenarios={}, shortlist=[],
                state="unavailable")
    if not result["possible"]:
        return data

    def execute(stages):
        key = _signature(stages)
        if key not in cache:
            label = f"S{len(cache) + 1}"
            cache[key] = label
            streams = list(_streams(stages, profile))
            schedules[label], traces[label] = chain_schedule.run(stages, streams, budget)
        return cache[key]

    base = {r["id"]: execute(r["stages"]) for r in report["rules"] if r["id"] in result["possible"]}
    baseline = [dict(chain=k, schedule=v) for k, v in base.items()]
    data["baseline"] = _summarize(baseline, schedules, deadline)
    limited = False
    for scenario in study.get("scenarios", []):
        cases = []
        for c in scenario["cases"]:
            key, label = c["chain"], execute(c["stages"])
            comparison = _comparison(traces[base[key]], traces[label], budget, c.get("replay"))
            if comparison and comparison["state"] == "limited":
                limited = True
            cases.append(dict(chain=key, schedule=label, comparison=comparison))
        data["scenarios"][scenario["name"]] = _summarize(cases, schedules, deadline)
    if limited or any(s["state"] == "limited" for s in schedules.values()):
        data["state"] = "limited"
        return data
    data["state"] = "complete"
    test_budget = [chain_timing.MAX_CYCLE_EVENTS]
    for name, row in data["scenarios"].items():
        if row["state"] != "feasible" or "delta_us" not in row or row["delta_us"][1] > 0:
            continue
        if any(c["chain"] in result["supported"] and c["comparison"]["delta_us"][0] < 0 for c in row["cases"]):
            data["shortlist"].append(name)
            original = [traces[k] for k in dict.fromkeys(base.values())]
            changed = [traces[k] for k in dict.fromkeys(c["schedule"] for c in row["cases"])]
            row["test"] = _common_test(original, changed, test_budget)
    return data


def read(report, path):
    raw, meta = recordings.CaptureFiles().load(path, "resources")
    profile = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=recordings._unique)
    return dict(source=meta, **assess(report, profile))
