"""Reconstruct potential inputs strictly before a response, independently for each reset."""

from collections import Counter
from hashlib import sha256
import json

from . import recordings


def _names(items, key, minimum=0):
    if (not isinstance(items, list) or not minimum <= len(items) <= 32
            or any(not isinstance(s, str) or not recordings._EVENT.fullmatch(s) for s in items)
            or len(set(items)) != len(items)):
        raise ValueError(f"{key} needs {minimum} to 32 distinct event names")


def prepare(profile, training):
    fields = {"target", "sensors", "modes", "max_age_us", "costs", "max_terms"}
    if not isinstance(profile, dict) or set(profile) - fields:
        raise ValueError("invalid context profile")
    target, sensors = profile.get("target"), profile.get("sensors", [])
    _names([target], "target")
    _names(sensors, "sensors")
    if target in sensors:
        raise ValueError("the target response cannot be a sensor")
    modes, ages, costs = (profile.get(k, {}) for k in ("modes", "max_age_us", "costs"))
    if not all(isinstance(v, dict) for v in (modes, ages, costs)):
        raise ValueError("modes, max_age_us and costs must be objects")
    _names(list(modes), "modes")
    for mode, names in modes.items():
        _names(names, mode, 2)
        if set(names).intersection(sensors):
            raise ValueError("mode transitions must be input events")
    if set(ages) - set(sensors):
        raise ValueError("max_age_us applies only to declared sensors")
    for age in ages.values():
        recordings._integer(age, 0, recordings.MAX_US, "max_age_us")
    events = sorted({s["event"] for run in training for s in run["steps"]} - set(sensors))
    if target not in events:
        raise ValueError("no target event in training")
    _names(events, "training inputs")
    variables = ["elapsed_us", "gap_us", "previous"]
    variables.extend(f"{op}.{name}" for name in events for op in ("count", "streak", "age_us"))
    variables.extend(f"mode.{name}" for name in modes)
    variables.extend(f"value.{name}" for name in sensors)
    if set(costs) - set(variables):
        raise ValueError("costs must refer to known context variables")
    for value in costs.values():
        if value is not None:
            recordings._integer(value, 1, 10**9, "cost")
    width = recordings._integer(profile.get("max_terms", 2), 1, 3, "max_terms")
    return dict(target=target, sensors=sensors, events=events, modes=modes, max_age_us=ages, max_terms=width,
                costs={v: costs.get(v, 1) for v in sorted(variables)})


class _History:
    def __init__(self, config):
        self.config = config
        self.counts = Counter()
        self.latest = {}
        self.modes = {}
        self.previous, self.streak, self.time = "START", 0, 0

    def advance(self, step):
        event = step["event"]
        self.latest[event] = step
        if event in self.config["sensors"]:
            return
        self.counts[event] += 1
        self.streak = self.streak + 1 if self.previous == event else 1
        self.previous, self.time = event, step["us"]
        for name, changes in self.config["modes"].items():
            if event in changes:
                self.modes[name] = event

    def values(self, now):
        result = dict(elapsed_us=now, gap_us=now - self.time, previous=self.previous)
        for event in self.config["events"]:
            result[f"count.{event}"] = self.counts[event]
            result[f"streak.{event}"] = self.streak if self.previous == event else 0
            latest = self.latest.get(event)
            result[f"age_us.{event}"] = now - latest["us"] if latest else None
        for name in self.config["modes"]:
            result[f"mode.{name}"] = self.modes.get(name)
        for name in self.config["sensors"]:
            latest = self.latest.get(name)
            max_age = self.config["max_age_us"].get(name, recordings.MAX_US)
            fresh = latest and now - latest["us"] <= max_age
            result[f"value.{name}"] = latest["output"] if fresh else None
        return result


def before_last(config, steps):
    """Apply the same history semantics to an experiment without looking at its response."""
    history = _History(config)
    for step in steps[:-1]:
        history.advance(step)
    return history.values(steps[-1]["us"])


def _update(digest, step, config):
    event = step["event"]
    reading = step["output"] if event in config["sensors"] else None
    digest.update(json.dumps([event, step["us"], reading], separators=(",", ":")).encode())


def fingerprint(config, steps):
    digest = sha256()
    for step in steps:
        _update(digest, step, config)
    return digest.hexdigest()


def samples(config, runs, limit):
    rows = []
    for run in runs:
        history = _History(config)
        digest = sha256()
        for i, step in enumerate(run["steps"], 1):
            event, now = step["event"], step["us"]
            _update(digest, step, config)
            if event == config["target"]:
                if len(rows) >= limit:
                    raise ValueError(f"more than {limit} target observations in this split")
                rows.append(dict(run=run["id"], step=i, line=step["line"], us=now, history=digest.hexdigest(),
                                 values=history.values(now), output=step["output"]))
            history.advance(step)
    return rows


def signature(candidate, values):
    bits = ""
    for term in candidate["terms"]:
        value = values[term["variable"]]
        if value is None:
            return None
        if "equals" in term:
            if value not in term["known"]:
                return None
            high = value == term["equals"]
        else:
            if term["low"] < value < term["high"]:
                return None
            high = value >= term["high"]
        bits += "1" if high else "0"
    return bits


def predict(candidate, values):
    cell = candidate["table"].get(signature(candidate, values))
    return cell["output"] if cell else None
