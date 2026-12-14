"""Distinguish explanations with one controlled edit to an existing input history."""

from . import context_features, decision_plan
from .recordings import MAX_US


MAX_PREFIX = 64
MAX_WORK = 250_000


def _edits(config, steps, values, active):
    last = {s["event"]: i for i, s in enumerate(steps[:-1])}
    for name in sorted(config["sensors"]):
        variable = f"value.{name}"
        if variable not in active or name not in last:
            continue
        i = last[name]
        for new in values[variable]:
            old = steps[i]["output"]
            if new != old:
                edited = dict(steps[i], output=new)
                yield f"Set {name} to {new} in place of {old}", steps[:i] + [edited] + steps[i+1:]
    if any(v.startswith(("elapsed_us", "age_us.", "gap_us")) for v in active):
        now = steps[-1]["us"]
        times = set()
        for v in active:
            if v == "elapsed_us":
                times.update(values[v])
            elif v == "gap_us":
                previous = next((s["us"] for s in reversed(steps[:-1]) if s["event"] not in config["sensors"]), 0)
                times.update(previous + gap for gap in values[v])
            elif v.startswith("age_us.") and v[7:] in last:
                base = steps[last[v[7:]]]["us"]
                times.update(base + age for age in values[v])
        earliest = steps[-2]["us"] if len(steps) > 1 else 0
        for t in sorted(times):
            if t != now and earliest <= t <= MAX_US:
                yield f"Move the final input from {now} to {t} us", steps[:-1] + [dict(steps[-1], us=t)]
        # Vary reset-to-first-input time while preserving every subsequent interval.
        if "elapsed_us" in active and len(steps) > 1:
            for t in values["elapsed_us"]:
                shift = t - now
                first = steps[0]["us"] + shift
                if shift and first >= 0:
                    yield (f"Start the sequence {first} us after reset, preserving all gaps",
                           [dict(s, us=s["us"] + shift) for s in steps])
    for i, step in enumerate(steps[:-1]):
        name = step["event"]
        if name == config["target"] or name in config["sensors"]:
            continue
        yield f'Omit {name} at {step["us"]} us', steps[:i] + steps[i+1:]
        for names in config["modes"].values():
            if name in names:
                for other in names:
                    if other != name and other in config["events"] and other != config["target"]:
                        edited = dict(step, event=other)
                        yield f'Replace {name} with {other} at {step["us"]} us', steps[:i] + [edited] + steps[i+1:]


def _prefix(config, run, end):
    steps = []
    for s in run["steps"][:end]:
        item = dict(us=s["us"], event=s["event"])
        if s["event"] in config["sensors"]:
            item["output"] = s["output"]
        steps.append(item)
    return steps


def _probes(config, rows, trains, candidates):
    active = {v for c in candidates for v in c["variables"]}
    values = {v: sorted({r["values"][v] for r in rows}) for v in active}
    runs = {run["id"]: run for run in trains}
    best, seen, work = {}, set(), 0
    for i, row in enumerate(rows):
        if row["step"] > MAX_PREFIX or row["history"] in seen:
            continue
        seen.add(row["history"])
        prefix = _prefix(config, runs[row["run"]], row["step"])
        for edit, steps in _edits(config, prefix, values, active):
            work += len(steps) + len(candidates)
            if work > MAX_WORK:
                return None
            inputs = context_features.before_last(config, steps)
            answers = {c["id"]: context_features.predict(c, inputs) for c in candidates}
            if None in answers.values() or len(set(answers.values())) == 1:
                continue
            # One cheapest representative per partition, independent of output label names.
            codes = {}
            partition = tuple(codes.setdefault(value, len(codes)) for value in answers.values())
            if partition not in best or len(steps) < len(best[partition]["steps"]):
                best[partition] = dict(base=i, edit=edit, steps=steps, predictions=answers)
    return list(best.values())


def plan(config, rows, trains, candidates, budget):
    skipped = sum(row["step"] > MAX_PREFIX for row in rows)
    probes = _probes(config, rows, trains, candidates)
    if probes is None or (skipped and not probes):
        return dict(state="limited", probes=[], skipped=skipped)
    if not probes:
        return dict(state="inseparable", probes=[], skipped=0)
    tests = {}
    for i, probe in enumerate(probes, 1):
        key = probe["id"] = f"P{i}"
        tests[key] = len(probe["steps"]), {k: str(v) for k, v in probe["predictions"].items()}
    # Minimize cost until only observationally equivalent explanations remain.
    groups, targets = {}, {}
    for candidate in candidates:
        key = candidate["id"]
        signature = tuple(answers[key] for _, answers in tests.values())
        groups.setdefault(signature, []).append(key)
        targets[key] = [groups[signature][0]]
    result = decision_plan.solve(targets, tests, budget=budget)
    if result["state"] != "optimal":
        return dict(state="limited", probes=[], skipped=skipped)
    used = set()

    def visit(node):
        if "effects" in node:
            del node["effects"]
        else:
            used.add(node["case"])
            for child in node["branches"].values():
                visit(child)

    visit(result["tree"])
    result.update(probes=[p for p in probes if p["id"] in used], groups=list(groups.values()), skipped=skipped)
    if len(groups) < len(candidates):
        result["state"] = "partial"
    return result
