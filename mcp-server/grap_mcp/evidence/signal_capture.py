"""Decode selected DBC signal samples without pairing frames or resampling the bus."""

from bisect import bisect_left
from decimal import Decimal
import json
from operator import eq, ge, le

from . import recordings
from .state_product import MAX_US


_COMPARE = {"eq": eq, "ge": ge, "le": le}
RESPONSE = "response"


def bracket(rows, when):
    """Return one exact measurement or the two adjacent samples, never extrapolate."""
    pos = bisect_left(rows, when, key=lambda r: r["us"])
    if pos < len(rows) and rows[pos]["us"] == when:
        return [rows[pos]]
    return rows[pos - 1:pos + 1] if 0 < pos < len(rows) else []


def source_at(run, name, when, config):
    """Cite the exact input or its two neighbors. Only close, equal levels fill the gap."""
    pair = bracket(run["samples"][name], when)
    known = (pair and pair[0]["level"] == pair[-1]["level"]
             and pair[-1]["us"] - pair[0]["us"] <= config["signals"][name]["max_gap_us"])
    return dict(signal=name, level=pair[0]["level"] if known else None, lines=[r["line"] for r in pair])


def _signal(database, rule, name):
    if (not isinstance(rule, dict) or set(rule) != {"signal", "op", "value", "max_gap_us"}
            or not isinstance(rule["signal"], str) or rule["signal"].count(".") != 1):
        raise ValueError(f"{name} needs signal (Message.Signal), op, value and max_gap_us")
    message_name, signal_name = rule["signal"].split(".")
    messages = [m for m in database.messages if m.name == message_name]
    if len(messages) != 1:
        raise ValueError(f"unknown or ambiguous DBC message {message_name}")
    message, = messages
    if sum((m.frame_id, m.is_extended_frame) == (message.frame_id, message.is_extended_frame)
           for m in database.messages) != 1:
        raise ValueError(f"ambiguous frame ID for {message_name}")
    signals = [s for s in message.signals if s.name == signal_name]
    if len(signals) != 1 or signals[0].is_float:
        raise ValueError(f'{rule["signal"]} must identify one integer DBC signal')
    sig, = signals
    if not isinstance(rule["op"], str) or rule["op"] not in _COMPARE:
        raise ValueError(f"{name} needs an eq, ge or le comparison")
    threshold = rule["value"]
    if type(threshold) not in (int, Decimal) or not Decimal(threshold).is_finite():
        raise ValueError(f"{name} needs a finite numeric threshold")
    gap = recordings._integer(rule["max_gap_us"], 1, MAX_US, "max_gap_us")
    identifier = format(message.frame_id, "08X" if message.is_extended_frame else "03X")
    scale, offset = Decimal(str(sig.scale)), Decimal(str(sig.offset))
    if not scale.is_finite() or not offset.is_finite():
        raise ValueError(f"nonfinite DBC conversion for {name}")
    spec = dict(signal=rule["signal"], identifier=identifier, field=sig.name, op=rule["op"],
                value=str(threshold), unit=sig.unit or "", scale=str(scale), offset=str(offset), max_gap_us=gap)
    return spec, message


def _profile(raw, database):
    data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=recordings._unique, parse_float=Decimal)
    required = {"channel", "inputs", "output"}
    modes = ("delay_us", "memory", "clock", "chain")
    if not isinstance(data, dict) or not any(set(data) - {"reset_id"} == required | {mode} for mode in modes):
        raise ValueError("expected channel, inputs, output, either delay_us or memory or clock or chain and optional reset_id")
    if not isinstance(data["channel"], str) or not recordings._CHANNEL.fullmatch(data["channel"]):
        raise ValueError("invalid CAN channel")
    reset = recordings._identifier(data["reset_id"]) if "reset_id" in data else None
    if "delay_us" in data:
        window = data["delay_us"]
        if not isinstance(window, list) or len(window) != 2:
            raise ValueError("expected delay_us as [minimum, maximum]")
        low = recordings._integer(window[0], 0, MAX_US, "minimum delay")
        recordings._integer(window[1], low, MAX_US, "maximum delay")
    inputs = data["inputs"]
    if (not isinstance(inputs, dict) or not 1 <= len(inputs) <= 4 or RESPONSE in inputs
            or not all(recordings._EVENT.fullmatch(name) for name in inputs)):
        raise ValueError("expected one to four lowercase input aliases, excluding response")
    selected = {name: inputs[name] for name in sorted(inputs)}
    if "chain" in data:
        from .chain_timing import settings as chain_settings
        chain, taps = chain_settings(data["chain"], inputs)
        selected.update(taps)
    selected[RESPONSE] = data["output"]
    specs, messages = {}, {}
    for name, definition in selected.items():
        spec, message = _signal(database, definition, name)
        if spec["identifier"] == reset or any(spec["signal"] == other["signal"] for other in specs.values()):
            raise ValueError("select distinct signals and a separate reset frame")
        specs[name] = spec
        messages.setdefault(spec["identifier"], (message, {}))[1][name] = spec
    if "chain" in data:
        from .signal_ticks import predicate_levels
        chain["levels"] = predicate_levels(specs[chain["input"]], messages)
        return dict(channel=data["channel"], chain=chain, reset_id=reset,
                    inputs=sorted(inputs), signals=specs), messages
    if "memory" in data or "clock" in data:
        from .signal_ticks import settings
        mode = "clock" if "clock" in data else "memory"
        policy = settings(data[mode], sorted(inputs), specs, messages, infer=mode == "clock")
        return dict(channel=data["channel"], **{mode: policy}, reset_id=reset,
                    inputs=sorted(inputs), signals=specs), messages
    return dict(channel=data["channel"], delay_us=window, reset_id=reset,
                inputs=sorted(inputs), signals=specs), messages


def _decode(message, payload, line):
    from cantools.database.errors import DecodeError

    if len(payload) != message.length:
        raise ValueError(f"line {line}: {message.name} expects {message.length} bytes, got {len(payload)}")
    try:
        return message.decode(payload, decode_choices=False, scaling=False, allow_excess=False)
    except (DecodeError, ValueError, KeyError, TypeError, OverflowError) as exc:
        raise ValueError(f"line {line}: cannot decode {message.name}: {exc}") from exc


def _append(run, name, spec, raw, line, us):
    samples = run["samples"][name]
    value = level = None
    if raw is not None:
        value = Decimal(raw) * Decimal(spec["scale"]) + Decimal(spec["offset"])
        level = int(_COMPARE[spec["op"]](value, Decimal(spec["value"])))
        value = str(value)
    if samples:
        prev = samples[-1]
        if us == prev["us"] and raw != prev["raw"]:
            raise ValueError(f"line {line}: conflicting samples of {name} at the same timestamp")
        if us - prev["us"] > spec["max_gap_us"]:
            run["gaps"].append(dict(signal=name, lines=[prev["line"], line], duration_us=us - prev["us"]))
    samples.append(dict(line=line, us=us, raw=raw, value=value, level=level))


def _runs(raw, meta, config, messages, budget):
    reset = config["reset_id"]
    runs = []
    previous = None
    meta.update(ignored_frames=0, frames=0)
    for line, timestamp, channel, identifier, _, payload in recordings.frames(recordings._lines(raw)):
        if channel != config["channel"] or (identifier not in messages and identifier != reset):
            meta["ignored_frames"] += 1
            continue
        if previous is not None and timestamp < previous:
            raise ValueError(f"line {line}: CAN clock moved backwards")
        previous = timestamp
        if identifier == reset or (not runs and reset is None):
            if runs and not any(runs[-1]["samples"].values()):
                raise ValueError(f"line {line}: empty run before reset")
            runs.append(dict(id=f'{meta["id"]}/{len(runs)+1}', source=meta["id"], split=meta["split"],
                             origin_us=timestamp, reset_line=line if reset else None,
                             samples={name: [] for name in config["signals"]}, gaps=[]))
            if reset:
                continue
        if not runs:
            raise ValueError(f"line {line}: sample before first reset")
        run = runs[-1]
        us = recordings._integer(timestamp - run["origin_us"], 0, MAX_US, "time from reset")
        message, specs = messages[identifier]
        values = _decode(message, payload, line)
        meta["frames"] += 1
        budget -= len(specs)
        if budget < 0:
            raise ValueError(f"more than {recordings.MAX_SAMPLES} selected signal samples")
        for name, spec in specs.items():
            # Inactive multiplexed branches break continuity. They never mean zero.
            _append(run, name, spec, values.get(spec["field"]), line, us)
    if not runs or not any(runs[-1]["samples"].values()):
        raise ValueError("no selected data frames or empty final run")
    return runs, budget


def read(training, holdout, dbc, profile):
    """Use a single DBC snapshot and signal selection for both capture splits."""
    from ..readers.dbc import parse_dbc
    from cantools.database.errors import Error as DatabaseError

    files = recordings.CaptureFiles()
    raw, database = files.load(dbc, "dbc")
    try:
        loaded = parse_dbc(raw)
    except (DatabaseError, ValueError, TypeError, KeyError) as exc:
        raise ValueError(f"cannot parse DBC {dbc}: {exc}") from exc
    raw, selection = files.load(profile, "signals")
    config, messages = _profile(raw, loaded)
    runs, sources, budget = [], [], recordings.MAX_SAMPLES
    for path, raw, meta in files.captures(training, holdout):
        try:
            part, budget = _runs(raw, meta, config, messages, budget)
        except ValueError as exc:
            raise ValueError(f"{path}: {exc}") from exc
        sources.append(meta)
        runs.extend(part)
    return dict(dbc=database, profile=selection, config=config, sources=sources, runs=runs)
