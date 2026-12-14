"""What would changing a fitted periodic chain do to the same persistent input?

Compare arrival maps after evidence screening. A proposed schedule is never
scored against the old outputs. Unchanged links inherit the surviving delay
interval and are partitioned again against the new clocks.
"""

from fractions import Fraction
import json
from math import lcm

from . import chain_delivery, chain_timing, recordings
from .state_product import MAX_US


MAX_SCENARIOS = 32


def _validate(request, config):
    if not isinstance(request, dict) or set(request) - {"deadline_us"} != {"scenarios"}:
        raise ValueError("what-if needs scenarios and an optional deadline_us")
    if "deadline_us" in request:
        recordings._integer(request["deadline_us"], 0, MAX_US, "deadline_us")
    scenarios = request["scenarios"]
    if not isinstance(scenarios, dict) or not 1 <= len(scenarios) <= MAX_SCENARIOS:
        raise ValueError(f"what-if needs 1 to {MAX_SCENARIOS} named scenarios")
    stages = {s["name"]: s for s in config["stages"]}
    last = config["stages"][-1]["name"]
    for name, changes in scenarios.items():
        if not recordings._EVENT.fullmatch(name) or not isinstance(changes, dict) or not changes:
            raise ValueError("use lowercase scenario names and a nonempty object of changes")
        for task, edit in changes.items():
            if task not in stages:
                raise ValueError(f"{name} refers to unknown task {task}")
            if not isinstance(edit, dict) or not edit:
                raise ValueError(f"{name} needs a nonempty change for {task}")
            if "bypass" in edit:
                if set(edit) != {"bypass"} or edit["bypass"] is not True or not stages[task]["optional"]:
                    raise ValueError("bypass requires an optional task and only bypass set to true")
                continue
            if set(edit) - {"period_us", "phase_us", "transfer_us", "delivery"}:
                raise ValueError(f"unknown what-if setting for {task}")
            if task == last and {"transfer_us", "delivery"}.intersection(edit):
                raise ValueError("the final task has no outgoing link")
            for key, low in (("period_us", 1), ("phase_us", 0)):
                if key in edit:
                    recordings._integer(edit[key], low, MAX_US, key)
            if "transfer_us" in edit:
                chain_timing.transfer_range(edit["transfer_us"])
            if "delivery" in edit:
                if not isinstance(edit["delivery"], dict):
                    raise ValueError("use one delivery policy per scenario")
                chain_delivery.alternatives(edit["delivery"], 1)


def _redesign(stages, changes):
    route = []
    for stage in stages:
        edit = changes.get(stage["name"], {})
        if edit.get("bypass"):
            continue
        revised = {**stage, **edit}
        if revised["phase_us"] >= revised["period_us"]:
            raise ValueError(f'{stage["name"]} needs phase_us below the new period_us')
        route.append(revised)
    return route


def _periodic_onset(stages):
    """First onset guaranteed to be in the repeating part of the arrival map."""
    ready = chain_delivery.steady_from(stages)
    if ready is None:
        return 0
    # Later input changes must first arrive strictly after this steady poll.
    return chain_timing.ancestry(stages, len(stages) - 1, ready)[0] + 1


def _window(stages, onset):
    ticks = chain_timing.propagate(stages, onset)
    # The first poll reacting to onset uses input sample s. All changes
    # in [onset, s] arrive on that same poll. Intermediate ticks can differ.
    through = chain_timing.ancestry(stages, len(stages) - 1, ticks[-1])[0]
    return ticks[-1], through


def _skips(stages, onset):
    """Explain overflow or loss on the first step of a distinguishing interval."""
    ticks = chain_timing.propagate(stages, onset)
    path = chain_timing.path(stages, ticks, onset=onset)
    return [dict(stage=s["name"], write_us=at, number=(at - s["phase_us"]) // s["period_us"],
                 reason=hop["skipped"], used_us=hop["inbox"]["write_us"])
            for s, at, hop in zip(stages, ticks, path[1:])
            if hop.get("skipped") in ("lost", "evicted", "rejected")]


def compare_windows(before, after, cycle, repeat, budget):
    """Exact response extrema and signed differences for identical onsets.

    Walk the union of response boundaries, including FIFO startup and
    one joint cycle. Within an interval the arrival difference is fixed
    and each latency decreases by one microsecond per microsecond.
    """
    stop = repeat + cycle
    if stop > MAX_US:
        return dict(state="limited")
    start = count = 0
    old, new, delta = [MAX_US, -1], [MAX_US, -1], [MAX_US, -MAX_US]
    examples = {}
    while start < stop:
        if not budget[0]:
            return dict(state="limited")
        budget[0] -= 1
        count += 1
        a, a_end = before(start)
        b, b_end = after(start)
        if max(a, b) > MAX_US:
            return dict(state="limited")
        end = min(a_end, b_end, stop - 1)
        if end < start:
            raise ValueError("reaction and selected input disagree")
        diff = b - a
        if b - start > new[1]:
            examples["worst"] = dict(onset_us=start)
        if diff < min(0, delta[0]) or diff > max(0, delta[1]):
            examples["earlier" if diff < 0 else "later"] = dict(
                edge_us=[start, end], read_us=[min(a, b), max(a, b) - 1], before_us=a, after_us=b)
        for arrival, bounds in ((a, old), (b, new)):
            bounds[0] = min(bounds[0], arrival - end)
            bounds[1] = max(bounds[1], arrival - start)
        delta[0], delta[1] = min(delta[0], diff), max(delta[1], diff)
        start = end + 1
    return dict(state="exact", cycle_us=cycle, repeat_from_us=repeat, intervals=count,
                before_us=old, after_us=new, delta_us=delta, examples=examples)


def paired(before, after, budget):
    cycle = lcm(chain_timing.cycle_us(before), chain_timing.cycle_us(after))
    repeat = max(_periodic_onset(before), _periodic_onset(after))
    result = compare_windows(lambda t: _window(before, t), lambda t: _window(after, t), cycle, repeat, budget)
    if result["state"] == "limited":
        return result
    examples = result["examples"]
    worst = examples["worst"]
    at = worst["onset_us"]
    worst.update(before_ticks=chain_timing.propagate(before, at), after_ticks=chain_timing.propagate(after, at))
    for key in ("earlier", "later"):
        if example := examples.get(key):
            onset = example["edge_us"][0]
            example.update(before_skips=_skips(before, onset), after_skips=_skips(after, onset))
    return result


def _replay(ref, after):
    """Reuse the fitted step illustration without treating it as a new observation."""
    step = ref["reaction"]
    ticks = chain_timing.propagate(after, step["example_us"])
    if ticks[-1] > MAX_US:
        return None
    return dict(run=ref["run"], line=ref["line"], input_lines=step["lines"],
                onset_us=step["example_us"], bracket_us=step["onset_us"],
                before_ticks=[hop["us"] for hop in step["path"]], after_ticks=ticks)


def _rate(stages):
    return sum(Fraction(1_000_000, s["period_us"]) for s in stages)


def _effect(lo, hi):
    if lo == hi == 0:
        return "unchanged"
    if hi <= 0:
        return "earlier"
    if lo >= 0:
        return "later"
    return "mixed"


def _scenario(name, changes, rules, scores, budget, deadline):
    scenario = dict(name=name, changes=changes, state="limited", cases=[])
    cases = scenario["cases"]
    for rule in rules:
        key, stages = rule["id"], rule["stages"]
        route = _redesign(stages, changes)
        absent = sorted(set(changes) - {s["name"] for s in stages})
        ref = next((r for r in scores[key]["examples"]
                    if r.get("reaction", {}).get("previous_level") == 0), None)
        rate = _rate(route) - _rate(stages)
        for variant in chain_timing.delay_classes(route, chain_timing.MAX_CANDIDATES - len(cases)):
            timing = paired(stages, variant, budget)
            case = dict(chain=key, evidence=scores[key]["state"], stages=variant,
                        absent=absent, extra_ticks_per_s=float(rate), **timing)
            cases.append(case)
            if ref and timing["state"] == "exact":
                case["replay"] = _replay(ref, variant)
    if any(c["state"] == "limited" for c in cases):
        return scenario
    delta = [min(c["delta_us"][0] for c in cases), max(c["delta_us"][1] for c in cases)]
    worst = max(c["after_us"][1] for c in cases)
    rates = [c["extra_ticks_per_s"] for c in cases]
    scenario.update(state="exact", effect=_effect(*delta), delta_us=delta, worst_us=worst,
                    extra_ticks_per_s=[min(rates), max(rates)])
    if deadline is not None:
        scenario["margin_us"] = deadline - worst
    return scenario


def compare(report, request):
    """Bound each intervention across every non-refuted chain, including uncertain ones."""
    _validate(request, report["recordings"]["config"]["chain"])
    result = report.get("holdout", report["fit"])
    rules = [r for r in report["rules"] if r["id"] in result["possible"]]
    deadline = request.get("deadline_us")
    study = dict(state="unavailable", deadline_us=deadline, scenarios=[], shortlist=[])
    if not rules:
        return study
    budget = [chain_timing.MAX_CYCLE_EVENTS]
    for name, changes in request["scenarios"].items():
        study["scenarios"].append(_scenario(name, changes, rules, result["scores"], budget, deadline))
    complete = [s for s in study["scenarios"] if s["state"] == "exact"]
    study["state"] = "exact" if len(complete) == len(study["scenarios"]) else "limited"
    if complete:
        study["baseline_us"] = max(c["before_us"][1] for c in complete[0]["cases"])
    # A reduced maximum alone can hide a regression on another input phase.
    # Require at least one supported baseline and a complete comparison.
    if study["state"] == "exact" and result["supported"]:
        study["shortlist"] = [s["name"] for s in complete
                              if s["effect"] == "earlier" and s.get("margin_us", 0) >= 0
                              and any(c["evidence"] == "supported" and c["delta_us"][0] < 0 for c in s["cases"])]
    return study


def read(report, path):
    raw, meta = recordings.CaptureFiles().load(path, "what_if")
    request = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=recordings._unique)
    return dict(source=meta, **compare(report, request))
