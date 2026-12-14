"""Infer periodic task chains by tracing measured outputs back to the input sample they use."""

from typing import NamedTuple

from . import chain_probes, chain_timing
from .signal_capture import RESPONSE, source_at


MAX_READINGS = 2_000_000


class _Reading(NamedTuple):
    us: int
    line: int
    channel: str
    level: int


def _observations(run, channels):
    """Use actual tap and response measurements only, with deterministic ties."""
    return sorted(_Reading(row["us"], row["line"], channel, row["level"])
                  for channel in channels for row in run["samples"][channel] if row["level"] is not None)


def _reference(run, row, stages, ticks, source):
    at, line, channel, value = row
    live = ticks[0] >= 0
    return dict(run=run["id"], channel=channel, line=line, us=at, observed=value,
                predicted=source["level"] if live else 0, input_lines=source["lines"] if live else [],
                source_us=ticks[0] if live else None, age_us=at - ticks[0] if live else None,
                readout_us=at - ticks[-1] if live else None,
                path=chain_timing.path(stages, ticks) if live else [])


def _rises(samples, gap):
    """Index each uninterrupted high stretch by its preceding measured low/high pair."""
    rises = {}
    edge = None
    for before, after in zip(samples, samples[1:]):
        if after["level"] != 1 or before["level"] is None or after["us"] - before["us"] > gap:
            edge = None
        elif before["level"] == 0:
            edge = before, after
        if edge:
            rises[after["line"]] = edge
    return rises


def _reaction(run, stages, edges, assigned, config):
    """Illustrate a single rising edge only if compatible with the entire run.

    Unknown input ticks may vary independently when screening a chain. A step
    illustration additionally requires all forced lows to precede every high
    in that bracket. Keep the two readings that tighten its bounds.
    """
    if not edges:
        return None
    bounds = {}
    for when, (row, _, source) in assigned.items():
        lines = tuple(source["lines"])
        if lines not in edges:
            continue
        bit = row.level
        limits = bounds.setdefault(lines, {})
        tighter = min if bit else max
        if bit not in limits or tighter(when, limits[bit]["source_us"]) == when:
            limits[bit] = dict(line=row.line, channel=row.channel, observed=bit, source_us=when)
    for lines, (edge, row, ticks, source) in edges.items():
        limits = bounds.get(lines, {})
        low = limits[0]["source_us"] + 1 if 0 in limits else edge[0]["us"] + 1
        high = limits[1]["source_us"] if 1 in limits else edge[1]["us"]
        if low > high:
            continue
        ref = _reference(run, row, stages, ticks, source)
        early = chain_timing.propagate(stages, low)
        first = chain_timing.propagate(stages, high)
        if first[-1] > ref["us"]:
            raise ValueError("forward propagation disagrees with the sampled path")
        # A short low pulse can be completely missed. The first delivery of
        # a new high sample need not actually change the endpoint level.
        prior = chain_timing.ancestry(stages, len(stages) - 1, first[-1] - 1)[0]
        if prior < 0 or prior >= edge[0]["us"]:
            previous = 0  # reset or inside the low part of this step
        elif prior in assigned:
            previous = assigned[prior][0].level
        else:
            previous = source_at(run, config["chain"]["input"], prior, config)["level"]
        ref["reaction"] = dict(lines=list(lines), constraints=[limits[b] for b in sorted(limits)],
                               previous_level=previous, previous_source_us=prior if prior >= 0 else None,
                               onset_us=[low, high], arrival_us=[early[-1], first[-1]], example_us=high,
                               first_wait_us=first[0] - high, latency_us=first[-1] - high,
                               readout_us=ref["us"] - first[-1], path=chain_timing.path(stages, first, onset=high))
        return ref
    return None


def _score(rule, prepared, config, prior=None):
    stages = rule["stages"]
    indices = {stage["observe"]: i for i, stage in enumerate(stages) if stage["observe"]}
    trigger = config["chain"]["input"]
    examples, hits = {}, [0, 0]
    unknown = resets = 0

    def result(state, **extra):
        return dict(state=state, matched=hits, unknown=unknown, reset_readings=resets,
                    examples=list(examples.values()), **extra)

    for run, rows, rises in prepared:
        # All paths to the same sampled instant must agree, even inside a gap.
        assigned, edges = {}, {}
        for row in rows:
            at, _, channel, value = row
            ticks = chain_timing.ancestry(stages, indices[channel], at)
            when = ticks[0]
            if when < 0:
                resets += 1
                if value:
                    return result("refuted", reason="reset", failure=_reference(run, row, stages, ticks, None))
                continue
            source = source_at(run, trigger, when, config)
            if source["level"] is None:
                unknown += 1
                if when in assigned:
                    other, path, _ = assigned[when]
                    if other.level != value:
                        return result("refuted", reason="shared_input",
                                      failure=_reference(run, row, stages, ticks, source),
                                      conflict=_reference(run, other, stages, path, source))
                else:
                    assigned[when] = row, ticks, source
                continue
            if value != source["level"]:
                return result("refuted", reason="mismatch", failure=_reference(run, row, stages, ticks, source))
            if channel == RESPONSE:
                hits[value] += 1
                if value and (edge := rises.get(source["lines"][0])):
                    edges.setdefault((edge[0]["line"], edge[1]["line"]), (edge, row, ticks, source))
            if (channel, value) not in examples:
                examples[channel, value] = _reference(run, row, stages, ticks, source)
        if ref := _reaction(run, stages, edges, assigned, config):
            examples[RESPONSE, 1] = ref
    supported = all(hits) and (prior is None or prior["state"] == "supported")
    return result("supported" if supported else "unresolved")


def _evaluate(rules, runs, config, prior=None):
    channels = [*config["chain"]["taps"], RESPONSE]
    trigger = config["chain"]["input"]
    gap = config["signals"][trigger]["max_gap_us"]
    prepared = [(run, _observations(run, channels), _rises(run["samples"][trigger], gap)) for run in runs]
    if len(rules) * sum(1 + len(rows) + len(run["samples"][trigger]) for run, rows, _ in prepared) > MAX_READINGS:
        raise ValueError("too many task chain comparisons, narrow the alternatives or shorten the recordings")
    scores = {r["id"]: _score(r, prepared, config, prior[r["id"]] if prior else None) for r in rules}
    possible = [key for key, s in scores.items() if s["state"] != "refuted"]
    supported = [key for key in possible if scores[key]["state"] == "supported"]
    state = ("refuted" if not possible else "insufficient" if not supported else
             "single" if len(possible) == 1 else "ambiguous")
    return dict(state=state, possible=possible, supported=supported, scores=scores)


def analyze(recordings):
    """Freeze the task models and step experiments before inspecting held-out evidence."""
    config = recordings["config"]
    training = [r for r in recordings["runs"] if r["split"] == "train"]
    rules = chain_timing.candidates(config["chain"])
    fit = _evaluate(rules, training, config)
    remaining = [r for r in rules if r["id"] in fit["possible"]]
    budget = [chain_timing.MAX_CYCLE_EVENTS]
    for rule in remaining:
        rule["latency"] = chain_timing.latency(rule["stages"], budget)
    plan = chain_probes.plan(remaining, config)
    report = dict(format="grap-signal-chain-v1", recordings=recordings, rules=rules,
                  fit=fit, plan=plan, state=fit["state"])
    test = [r for r in recordings["runs"] if r["split"] == "holdout"]
    if test and remaining:
        result = _evaluate(remaining, test, config, fit["scores"])
        result["observations"] = chain_probes.observe(plan, test, config)
        report.update(holdout=result, state=result["state"])
    return report
