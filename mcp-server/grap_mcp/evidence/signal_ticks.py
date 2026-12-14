"""Project asynchronous DBC measurements onto explicitly scheduled controller evaluations."""

from decimal import Decimal
from itertools import product

from . import recordings
from .signal_capture import RESPONSE, _COMPARE, bracket
from .state_product import MAX_US


MAX_TICKS = 100_000
MAX_PERIODS = 64
MAX_RELEASES = 4


def _band(spec, value, releases):
    """Band zero triggers. Higher bands cross successively more release thresholds."""
    if _COMPARE[spec["op"]](value, Decimal(spec["value"])):
        return 0
    return 1 + sum(value >= cut if spec["op"] == "le" else value <= cut for cut in releases)


def _examples(spec, messages, releases):
    """Pick a DBC-representable example in every band, independent of all recordings."""
    message, _ = messages[spec["identifier"]]
    signal = message.get_signal_by_name(spec["field"])
    scale, offset = Decimal(spec["scale"]), Decimal(spec["offset"])
    if not scale or not 1 <= signal.length <= 64:
        raise ValueError("experiment inputs need a nonzero scale and 1 to 64 bits")
    first = -(1 << (signal.length - 1)) if signal.is_signed else 0
    last = first + (1 << signal.length) - 1
    minimum = Decimal(str(signal.minimum)) if signal.minimum is not None else None
    maximum = Decimal(str(signal.maximum)) if signal.maximum is not None else None
    # Many databases use [0|0] for unspecified physical limits.
    if minimum == maximum == 0:
        minimum = maximum = None
    trigger = Decimal(spec["value"])
    values = {}
    # Test the raw codes immediately around each boundary, even with negative scaling.
    midpoints = [(a + b) / 2 for a, b in zip([trigger, *releases], releases)]
    for cut in [*midpoints, trigger, *releases, minimum, maximum, offset + first * scale, offset + last * scale]:
        if cut is None:
            continue
        approx = (cut - offset) / scale
        if not first - 2 <= approx <= last + 2:
            continue
        for raw in (int(approx), int(approx) - 1, int(approx) + 1):
            value = offset + scale * raw
            if (not first <= raw <= last or (minimum is not None and value < minimum)
                    or (maximum is not None and value > maximum)):
                continue
            band = _band(spec, value, releases)
            values.setdefault(band, str(value))
    if len(values) != len(releases) + 2:
        raise ValueError(f'{spec["signal"]} has a band with no representable DBC value')
    return values


def predicate_levels(spec, messages):
    """Physical examples indexed by predicate level. Band zero is the active band."""
    bands = _examples(spec, messages, [])
    return [bands[1], bands[0]]


def settings(data, inputs, specs, messages, *, infer=False):
    required = {"period_us", "trigger"} | ({"max_jitter_us", "max_qualify_periods"} if infer
                                          else {"phase_us", "max_qualify_us"})
    if not isinstance(data, dict) or set(data) - {"release_values"} != required:
        if infer:
            raise ValueError("clock needs period_us, max_jitter_us, trigger, max_qualify_periods and optional release_values")
        raise ValueError("memory needs period_us, phase_us, trigger, max_qualify_us and optional release_values")
    trigger = data["trigger"]
    if len(inputs) > 2 or trigger not in inputs:
        raise ValueError("memory needs a trigger alias and at most one other input for cancellation")
    cancel = next((name for name in inputs if name != trigger), None)
    if infer:
        window = data["period_us"]
        if not isinstance(window, list) or len(window) != 2:
            raise ValueError("clock period_us needs [minimum, maximum]")
        minimum = recordings._integer(window[0], 1, MAX_US, "minimum period_us")
        maximum = recordings._integer(window[1], minimum, MAX_US, "maximum period_us")
        # Disjoint windows preserve evaluation order even at the largest permitted deviation.
        jitter = recordings._integer(data["max_jitter_us"], 0, (minimum - 1) // 2, "max_jitter_us")
        limit = recordings._integer(data["max_qualify_periods"], 0, min(MAX_PERIODS, MAX_US // maximum),
                                    "max_qualify_periods")
        timing = dict(period_us=window, max_jitter_us=jitter, trigger=trigger, cancel=cancel, max_qualify_periods=limit)
    else:
        period = recordings._integer(data["period_us"], 1, MAX_US, "period_us")
        phase = recordings._integer(data["phase_us"], 0, period - 1, "phase_us")
        limit = recordings._integer(data["max_qualify_us"], 0, min(MAX_US - phase, period * MAX_PERIODS),
                                    "max_qualify_us")
        if limit % period:
            raise ValueError("max_qualify_us must be a whole number of periods")
        # Fixed-clock v1 reports are checked byte for byte, including the field order.
        timing = dict(period_us=period, phase_us=phase, trigger=trigger, cancel=cancel, max_qualify_us=limit)
    levels = data.get("release_values", [])
    if (not isinstance(levels, list) or len(levels) > MAX_RELEASES
            or any(type(v) not in (int, Decimal) or not Decimal(v).is_finite() for v in levels)):
        raise ValueError(f"release_values needs up to {MAX_RELEASES} finite numbers")
    spec = specs[trigger]
    releases = sorted(map(Decimal, levels), reverse=spec["op"] == "ge")
    if (len(set(releases)) != len(releases) or
            releases and (spec["op"] == "eq" or _band(spec, releases[0], []) == 0)):
        raise ValueError("distinct release thresholds must lie strictly outside a le or ge trigger")
    bands = _examples(spec, messages, releases)
    gate = predicate_levels(specs[cancel], messages) if cancel else None
    events = {}
    for band, active in product(range(len(bands)), range(2 if cancel else 1)):
        values = {trigger: bands[band]}
        if gate:
            values[cancel] = gate[active]
        name = f"b{band}" + ("_cancel" if active else "")
        events[name] = dict(band=band, cancel=bool(active), values=values)
    timing.update(release_values=list(map(str, releases)), events=events)
    return timing


def _range(rows, at, spec, releases):
    endpoints = bracket(rows, at)
    lines = [r["line"] for r in endpoints]
    if (not endpoints or endpoints[-1]["us"] - endpoints[0]["us"] > spec["max_gap_us"]
            or any(row["level"] is None for row in endpoints)):
        return range(len(releases) + 2), lines
    bands = [_band(spec, Decimal(row["value"]), releases) for row in endpoints]
    # Each threshold with equal endpoint truth is stable. Every crossing in between
    # can occur on either side of this tick.
    return range(min(bands), max(bands) + 1), lines


def _tick(run, config, at, releases):
    clock = config.get("memory") or config["clock"]
    name, cancel = clock["trigger"], clock["cancel"]
    bands, lines = _range(run["samples"][name], at, config["signals"][name], releases)
    sources = {name: lines}
    gates = [False]
    if cancel:
        possibilities, sources[cancel] = _range(run["samples"][cancel], at, config["signals"][cancel], [])
        gates = [i == 0 for i in possibilities]
    possible = [key for key, event in clock["events"].items()
                if event["band"] in bands and event["cancel"] in gates]
    return dict(us=at, events=possible, inputs=sources, responses=[])


def project(recordings):
    """A response measures the last tick, including one at exactly its timestamp."""
    config = recordings["config"]
    clock = config["memory"]
    phase, period = clock["phase_us"], clock["period_us"]
    releases = list(map(Decimal, clock["release_values"]))
    remaining = MAX_TICKS
    for run in recordings["runs"]:
        outputs = run["samples"][RESPONSE]
        count = max(((r["us"] - phase) // period + 1 for r in outputs if r["level"] is not None), default=0)
        remaining -= count
        if remaining < 0:
            raise ValueError(f"more than {MAX_TICKS} controller ticks, shorten the capture or check the clock")
        ticks = [_tick(run, config, phase + i * period, releases) for i in range(count)]
        skipped = []
        for row in outputs:
            if row["level"] is None or row["us"] < phase:
                skipped.append(row["line"])
            else:
                index = (row["us"] - phase) // period
                ticks[index]["responses"].append(dict(line=row["line"], us=row["us"], observed=row["level"]))
        yield dict(id=run["id"], split=run["split"], ticks=ticks, skipped=skipped)


def release_bounds(data, schedules, rules):
    """Necessary physical bounds from adjacent measured ON -> ON and ON -> OFF ticks.

    Compare against both bracketing values. An observed clear with a possible
    override does not constrain the threshold of a cancellable controller.
    """
    config = data["config"]
    clock = config["memory"]
    trigger = clock["trigger"]
    spec = config["signals"][trigger]
    samples = {run["id"]: run["samples"][trigger] for run in data["runs"]}
    rising = spec["op"] == "le"
    for cancel in (False, True):
        keys = [r["id"] for r in rules if r["release_band"] not in (1, None) and r["cancel"] == cancel]
        if not keys:
            continue
        # A rising release must exceed the trigger. A falling release must be below it.
        strict, inclusive = Decimal(spec["value"]), None
        refs = {"strict": dict(value=spec["value"]), "inclusive": None}
        for run in schedules:
            ticks = run["ticks"]
            for i, (before, tick) in enumerate(zip(ticks, ticks[1:]), 2):
                if not before["responses"] or not before["responses"][0]["observed"] or not tick["responses"]:
                    continue
                row = tick["responses"][0]
                if not row["observed"] and cancel and any(clock["events"][e]["cancel"] for e in tick["events"]):
                    continue
                pair = bracket(samples[run["id"]], tick["us"])
                if (not pair or pair[-1]["us"] - pair[0]["us"] > spec["max_gap_us"]
                        or any(r["value"] is None for r in pair)):
                    continue
                values = [Decimal(r["value"]) for r in pair]
                ref = dict(run=run["id"], tick=i, lines=[r["line"] for r in pair],
                           before=before["responses"][0]["line"], after=row["line"])
                if row["observed"]:
                    bound = min(values) if rising else max(values)
                    if (bound > strict if rising else bound < strict):
                        strict = bound
                        refs["strict"] = dict(ref, value=str(bound))
                else:
                    bound = max(values) if rising else min(values)
                    if inclusive is None or (bound <= inclusive if rising else bound >= inclusive):
                        inclusive = bound
                        refs["inclusive"] = dict(ref, value=str(bound))
        yield dict(rules=keys, rising=rising, **refs)
