"""Read reset-delimited input/output recordings with exact clocks and source lines."""

from collections import defaultdict
import csv
from hashlib import sha256
import json
from pathlib import Path
import re

from .state_product import MAX_US


MAX_BYTES = 32 * 1024 * 1024
MAX_SAMPLES = 100_000
_FIELDS = ("run", "us", "event", "output")
_EVENT = re.compile(r"[a-z][a-z0-9_]{0,47}")
_CHANNEL = re.compile(r"[A-Za-z0-9_.-]{1,32}")
_FRAME = re.compile(r"\((\d{1,20})\.(\d{1,6})\)\s+(\S+)\s+([0-9a-fA-F]+)#(#[0-9a-fA-F])?([0-9a-fA-F]*)", re.ASCII)


def _unique(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError(f"duplicate key {key!r}")
        result[key] = value
    return result


def _integer(value, low, high, field):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{field} must be an integer in [{low}, {high}]")
    return value


def _lines(raw):
    for line, text in enumerate(raw.decode("utf-8-sig").split("\n"), 1):
        text = text.removesuffix("\r")
        if len(text) > 4096 or "\r" in text:
            raise ValueError(f"line {line} is too long or contains an embedded carriage return")
        if text.strip():
            yield line, text


def _tabular(lines, kind):
    header = False
    for line, text in lines:
        try:
            if kind == "csv":
                fields = next(csv.reader([text], strict=True))
                if not header:
                    if len(fields) != len(_FIELDS) or set(fields) != set(_FIELDS):
                        raise ValueError("expected CSV header run,us,event,output")
                    header = fields
                    continue
                row = dict(zip(header, fields, strict=True))
                for key in ("us", "output"):
                    if not re.fullmatch(r"-?[0-9]{1,20}", row[key]):
                        raise ValueError(f"expected a decimal integer for {key}")
                    row[key] = int(row[key])
            else:
                row = json.loads(text, object_pairs_hook=_unique)
                if not isinstance(row, dict) or set(row) != set(_FIELDS):
                    raise ValueError("expected exactly run, us, event and output")
            run, event = row["run"], row["event"]
            if not isinstance(run, str) or not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,63}", run):
                raise ValueError("invalid run identifier")
            if not isinstance(event, str) or not _EVENT.fullmatch(event):
                raise ValueError("expected a short lowercase event identifier")
            us = _integer(row["us"], 0, MAX_US, "us")
            value = _integer(row["output"], -(2**31), 2**31 - 1, "output")
            yield run, line, us, event, value
        except (csv.Error, ValueError, RecursionError) as exc:
            raise ValueError(f"line {line}: {exc}") from exc


def _identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-fA-F]{3}(?:[0-9a-fA-F]{5})?", value):
        raise ValueError("expected a three or eight digit hexadecimal CAN ID")
    if int(value, 16) > (0x7FF if len(value) == 3 else 0x1FFFFFFF):
        raise ValueError("CAN ID exceeds the frame format")
    return value.upper()


def _mapping(raw):
    config = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique)
    fields = {"channel", "reset_id", "sample_id", "event_byte", "output_byte", "signed", "events"}
    if not isinstance(config, dict) or config.keys() != fields:
        raise ValueError(f"expected CAN map fields {', '.join(sorted(fields))}")
    if not isinstance(config["channel"], str) or not _CHANNEL.fullmatch(config["channel"]):
        raise ValueError("invalid CAN channel")
    for key in ("sample_id", "reset_id"):
        config[key] = _identifier(config[key])
    for key in ("event_byte", "output_byte"):
        _integer(config[key], 0, 63, key)
    if config["event_byte"] == config["output_byte"] or config["reset_id"] == config["sample_id"]:
        raise ValueError("use distinct CAN IDs and distinct byte positions")
    events = config["events"]
    if type(config["signed"]) is not bool or not isinstance(events, dict) or not events:
        raise ValueError("expected a Boolean signed flag and a nonempty events map")
    for key, name in events.items():
        if not re.fullmatch(r"[0-9A-F]{2}", key) or not isinstance(name, str) or not _EVENT.fullmatch(name):
            raise ValueError("map two uppercase hexadecimal digits to a lowercase event name")
    return config


def frames(lines):
    """Yield physical lines and integer timestamps before applying any signal profile."""
    for line, text in lines:
        frame = _FRAME.fullmatch(text.strip())
        if not frame:
            raise ValueError(f"line {line}: expected a timestamped candump data frame")
        seconds, fraction, channel, identifier, fd, data = frame.groups()
        try:
            identifier = _identifier(identifier)
        except ValueError as exc:
            raise ValueError(f"line {line}: {exc}") from exc
        if len(data) % 2 or len(data) > (128 if fd else 16):
            raise ValueError(f"line {line}: invalid CAN payload length")
        timestamp = int(seconds) * 1_000_000 + int(fraction.ljust(6, "0"))
        yield line, timestamp, channel, identifier, bool(fd), bytes.fromhex(data)


def _can(lines, mapping, meta):
    """A sample frame carries both the event and response. Never guess a pairing."""
    origin = previous = None
    samples = run = 0
    meta["ignored_frames"] = 0
    meta["resets"] = []
    for line, timestamp, channel, identifier, _, payload in frames(lines):
        if channel != mapping["channel"] or identifier not in (mapping["sample_id"], mapping["reset_id"]):
            meta["ignored_frames"] += 1
            continue
        if previous is not None and timestamp < previous:
            raise ValueError(f"line {line}: CAN clock moved backwards")
        previous = timestamp
        if identifier == mapping["reset_id"]:
            if origin is not None and not samples:
                raise ValueError(f"line {line}: empty CAN run before reset")
            origin = timestamp
            samples = 0
            run += 1
            meta["resets"].append(dict(line=line, run=str(run), timestamp_us=timestamp))
            continue
        if origin is None:
            raise ValueError(f"line {line}: sample before first reset")
        if max(mapping["event_byte"], mapping["output_byte"]) >= len(payload):
            raise ValueError(f"line {line}: missing sample byte")
        code = f'{payload[mapping["event_byte"]]:02X}'
        if code not in mapping["events"]:
            raise ValueError(f"line {line}: unmapped event byte {code}")
        value = payload[mapping["output_byte"]]
        if mapping["signed"] and value >= 128:
            value -= 256
        samples += 1
        yield str(run), line, timestamp - origin, mapping["events"][code], value
    if origin is not None and not samples:
        raise ValueError("empty CAN run after final reset")


class CaptureFiles:
    """Apply one byte budget across metadata and both splits."""

    def __init__(self):
        self.size = 0

    def load(self, path, key):
        path = Path(path)
        with path.open("rb") as stream:
            raw = stream.read(MAX_BYTES - self.size + 1)
        self.size += len(raw)
        if self.size > MAX_BYTES:
            raise ValueError(f"recordings exceed {MAX_BYTES} bytes")
        return raw, dict(id=key, name=path.name, bytes=len(raw), sha256=sha256(raw).hexdigest())

    def captures(self, training, holdout):
        if not training or len(training) + len(holdout) > 64:
            raise ValueError("provide training recordings and at most 64 files in total")
        seen = {}
        for split, files in (("train", training), ("holdout", holdout)):
            for i, path in enumerate(files, 1):
                key = split[0].upper() + str(i)
                raw, meta = self.load(path, key)
                digest = meta["sha256"]
                if digest in seen:
                    raise ValueError(f"{key} duplicates {seen[digest]} byte for byte")
                seen[digest] = key
                yield Path(path), raw, dict(meta, split=split)


def read(training, holdout=(), can_map=None, *, context=None):
    """File-local run IDs prevent accidental concatenation across captures."""
    files = CaptureFiles()
    sources, runs = [], []
    total = 0
    profile = None
    if can_map is not None:
        raw, profile = files.load(can_map, "map")
        profile["config"] = _mapping(raw)
    used = False
    for path, raw, meta in files.captures(training, holdout):
        # Preserve the v1 report's field order for byte-exact replay. CAN
        # metadata (ignored frames and resets) originally preceded split.
        key, split = meta["id"], meta.pop("split")
        kind = path.suffix.lower()[1:]
        groups = defaultdict(list)
        try:
            if kind in ("csv", "jsonl"):
                samples = _tabular(_lines(raw), kind)
            elif kind in ("log", "candump") and profile:
                used = True
                samples = _can(_lines(raw), profile["config"], meta)
            else:
                raise ValueError("use .csv, .jsonl, or a .log/.candump file with --can-map")
            for run, line, us, event, value in samples:
                steps = groups[run]
                if us > MAX_US or (steps and steps[-1]["us"] > us):
                    raise ValueError(f"line {line}: clock moved backwards or overflowed in run {run}")
                total += 1
                if total > MAX_SAMPLES:
                    raise ValueError(f"more than {MAX_SAMPLES} observations")
                steps.append(dict(line=line, event=event, us=us, output=value))
            if not groups:
                raise ValueError("no observations")
        except (ValueError, RecursionError) as exc:
            raise ValueError(f"{path}: {exc}") from exc
        sources.append(dict(meta, split=split, runs=len(groups), samples=sum(map(len, groups.values()))))
        runs.extend(dict(id=f"{key}/{name}", source=key, split=split, steps=steps)
                    for name, steps in groups.items())
    if profile and not used:
        raise ValueError("--can-map needs a .log or .candump recording")
    data = dict(sources=sources, can_map=profile, runs=runs)
    if context is not None:
        raw, meta = files.load(context, "context")
        data["context"] = dict(meta, config=json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique))
    return data
