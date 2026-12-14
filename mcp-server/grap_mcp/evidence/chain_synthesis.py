"""Bounded search over deployed clocks, assignment, priorities and communication choices."""

from collections import Counter, OrderedDict
from fractions import Fraction
from itertools import product
import json

from . import chain_design, chain_resources, chain_schedule, chain_timing, recordings


MAX_EVENTS = 2_000_000
MAX_CASES = 65_536


class _Limit(Exception):
    """Some candidates remain unresolved. Never present a provisional optimum."""


class _Schedules:
    """Reuse only executions with identical clocks, links and resource bindings."""

    def __init__(self):
        self.budget = [MAX_EVENTS]
        self.cache = OrderedDict()
        self.runs = self.hits = self.cases = 0

    def execute(self, stages, streams):
        key = chain_resources._signature(stages), tuple(streams)
        if key in self.cache:
            self.cache.move_to_end(key)
            self.hits += 1
            return self.cache[key]
        row, trace = chain_schedule.run(stages, streams, self.budget)
        self.runs += 1
        if row["state"] == "limited":
            raise _Limit("schedule did not repeat within the timing limits")
        if len(self.cache) >= 128:
            self.cache.popitem(last=False)
        self.cache[key] = row, trace
        return row, trace

    def compare(self, baseline, trace):
        self.cases += 1
        if self.cases > MAX_CASES:
            raise _Limit("too many combinations of designs, routes and delays")
        paired = chain_resources._comparison(baseline, trace, self.budget, None)
        if paired and paired["state"] == "limited":
            raise _Limit("paired timing limit reached")
        return paired


def _reject(design, reason, detail, **witness):
    design.update(state=reason, detail=detail, **witness)
    return None


def _score(design, axes, request, profile, config, rules, originals, pool):
    """Stop at a counterexample. An accepted design must cover every survivor."""
    values = design["values"]
    clocks, jobs = chain_design.apply(profile, axes, values)
    for name, job in jobs.get("background", {}).items():
        if job["phase_us"] >= job["period_us"]:
            return _reject(design, "phase", f"{name} phase outside period")
    try:
        chain_resources._validate(jobs, config)
    except chain_resources.PriorityConflict as exc:
        return _reject(design, "priority", str(exc))
    static_edits = sum(profile[a.section][a.name][a.field] != v
                       for a, v in zip(axes, values) if not a.clock)
    max_delay = request.get("max_regression_us", 0)
    caps = request.get("max_load_pct", {})
    peaks = dict(cpu_us_per_s=0, bus_us_per_s=0, edits=0, worst_us=0)
    proof = []
    for rule in rules:
        key, stages = rule["id"], rule["stages"]
        route = [{**s, **clocks.get(s["name"], {})} for s in stages]
        for stage in route:
            if stage["phase_us"] >= stage["period_us"]:
                return _reject(design, "phase", f'{stage["name"]} phase outside period', chain=key)
        edits = sum(a[field] != b[field] for a, b in zip(stages, route) for field in ("period_us", "phase_us"))
        peaks["edits"] = max(peaks["edits"], static_edits + edits)
        streams = list(chain_resources._streams(route, jobs))
        loads = chain_schedule.utilization(streams)
        for device, load in loads.items():
            cap = Fraction(str(caps.get(device, 100)))
            if 100 * load > cap:
                return _reject(design, "load", f"{device} needs {float(100 * load):.6g}% above {float(cap):g}%",
                               chain=key, resource=device, load_pct=float(100 * load))
        for bus, metric in ((False, "cpu_us_per_s"), (True, "bus_us_per_s")):
            demand = sum(Fraction(s.cost * 1_000_000, s.period) for s in streams if s.bus == bus)
            peaks[metric] = max(peaks[metric], demand)
        for path in chain_timing.delay_classes(route, chain_timing.MAX_CANDIDATES - len(proof)):
            schedule, trace = pool.execute(path, streams)
            if schedule["misses"]:
                name = schedule["misses"][0]
                job = schedule["jobs"][name]
                return _reject(design, "job", f'{name} late by {-job["margin_us"]} us',
                               chain=key, job=name, release_us=job["release_us"], margin_us=job["margin_us"])
            worst = schedule["range_us"][1]
            if worst > request["deadline_us"]:
                return _reject(design, "deadline", f"response takes {worst} us", chain=key,
                               onset_us=schedule["worst_onset_us"], response_us=worst)
            paired = pool.compare(originals[key], trace)
            if paired and max_delay is not None and paired["delta_us"][1] > max_delay:
                later = paired["examples"]["later"]
                return _reject(design, "regression", f'same input delayed by {paired["delta_us"][1]} us',
                               chain=key, onset_us=later["edge_us"][0], delay_increase_us=paired["delta_us"][1])
            peaks["worst_us"] = max(peaks["worst_us"], worst)
            proof.append((dict(chain=key, stages=path, schedule=schedule, comparison=paired), trace))
    design.update(state="feasible", cases=len(proof), **{k: float(v) if isinstance(v, Fraction) else v
                                                        for k, v in peaks.items()})
    if all(row["comparison"] for row, _ in proof):
        design["delta_us"] = [min(row["comparison"]["delta_us"][0] for row, _ in proof),
                              max(row["comparison"]["delta_us"][1] for row, _ in proof)]
    return peaks, proof


def _frontier(scores):
    """The lexicographic first point wins. Keep every nondominated objective tuple."""
    points = []
    for score in sorted(scores):
        if not any(all(a <= b for a, b in zip(prev, score)) for prev in points):
            points.append(score)
    return [scores[point] for point in points]


def _reversions(data, axes, values, profile, rules):
    """Reference actual search rows with one selected field restored to its original value."""
    lookup = {tuple(d["values"]): d["id"] for d in data["designs"]}
    for i, (axis, value) in enumerate(zip(axes, values)):
        if axis.clock:
            old = sorted({s[axis.field] for r in rules for s in r["stages"] if s["name"] == axis.name})
        else:
            old = [profile[axis.section][axis.name][axis.field]]
        if not old or old == [value]:
            continue
        edit = dict(key=axis.key, before=old, after=value)
        if len(old) == 1 and old[0] in axis.choices:
            original = values.copy()
            original[i] = old[0]
            edit["undo"] = lookup[tuple(original)]
        yield edit


def _pick(data, axes, originals, proof, profile, rules):
    selected = data["frontier"][0][0]
    row = data["designs"][selected - 1]
    choice = dict(id=selected, settings=chain_design.pinned(data["request"], axes, row["values"], profile),
                  changes=list(_reversions(data, axes, row["values"], profile, rules)),
                  cases=[case for case, _ in proof])
    if all(originals.values()):
        choice["test"] = chain_resources._common_test(list(originals.values()), [t for _, t in proof],
                                                     [chain_timing.MAX_CYCLE_EVENTS])
    data["choice"] = choice


def search(report, request):
    profile = report["resources"]["profile"]
    axes, count, objectives = chain_design.space(request, profile)
    data = dict(state="unavailable", request=request, axes=[a.key for a in axes], objectives=objectives,
                count=count, designs=[], frontier=[])
    evidence = report.get("holdout", report["fit"])
    if not evidence["supported"]:
        data["reason"] = "At least one supported baseline is needed."
        return data
    rules = [r for r in report["rules"] if r["id"] in evidence["possible"]]
    config = report["recordings"]["config"]["chain"]["stages"]
    pool, originals, scores = _Schedules(), {}, {}
    best = proof = None
    try:
        for rule in rules:
            streams = list(chain_resources._streams(rule["stages"], profile))
            _, trace = pool.execute(rule["stages"], streams)
            if trace is None and request.get("max_regression_us", 0) is not None:
                data["reason"] = f'{rule["id"]} is overloaded. A same-onset comparison has no finite baseline.'
                return data
            originals[rule["id"]] = trace
        for i, values in enumerate(product(*(a.choices for a in axes)), 1):
            design = dict(id=i, values=list(values))
            result = _score(design, axes, request, profile, config, rules, originals, pool)
            data["designs"].append(design)
            if result is None:
                continue
            peaks, cases = result
            score = tuple(peaks[k] for k in objectives)
            scores.setdefault(score, []).append(i)
            if best is None or score < best:
                best, proof = score, cases
    except (_Limit, chain_timing.DelayClassLimit) as exc:
        data.update(state="limited", reason=str(exc))
    else:
        data["state"] = "complete" if scores else "infeasible"
        if scores:
            data["frontier"] = _frontier(scores)
            _pick(data, axes, originals, proof, profile, rules)
    data.update(counts=dict(Counter(d["state"] for d in data["designs"])),
                schedules=pool.runs, cache_hits=pool.hits, intervals_used=MAX_EVENTS - pool.budget[0])
    return data


def read(report, path):
    raw, meta = recordings.CaptureFiles().load(path, "synthesis")
    request = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=recordings._unique)
    return dict(source=meta, **search(report, request))
