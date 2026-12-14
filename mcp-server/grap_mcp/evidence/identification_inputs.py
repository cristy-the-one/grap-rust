"""Shared contract for timed input alphabets and exact observations."""

from . import decision_cases, recordings


MAX_STATES = 8
MAX_LENGTH = 64
MAX_STEPS = 8192


def validate(profile):
    if not isinstance(profile, dict) or set(profile) != {"question", "inputs", "max_states", "reset_cost"}:
        raise ValueError("identification needs question, inputs, max_states and reset_cost")
    decision_cases._text(profile["question"], "question", 1024)
    recordings._integer(profile["reset_cost"], 0, 10**9, "reset_cost")
    recordings._integer(profile["max_states"], 1, MAX_STATES, "max_states")
    menu = profile["inputs"]
    if not isinstance(menu, dict) or not 1 <= len(menu) <= 8:
        raise ValueError("declare 1 to 8 timed inputs")
    symbols = {}
    for key, entry in menu.items():
        decision_cases._name(key)
        if not isinstance(entry, dict) or set(entry) != {"event", "after_us", "cost"}:
            raise ValueError("each input needs event, after_us and cost")
        event = entry["event"]
        if not isinstance(event, str) or not recordings._EVENT.fullmatch(event):
            raise ValueError("invalid input event")
        gap = recordings._integer(entry["after_us"], 0, recordings.MAX_US // MAX_LENGTH, "after_us")
        recordings._integer(entry["cost"], 1, 10**9, "cost")
        if (event, gap) in symbols:
            raise ValueError("duplicate event and delay")
        symbols[event, gap] = key
    return symbols


def steps(menu, inputs):
    now, steps = 0, []
    for key in inputs:
        now += menu[key]["after_us"]
        steps.append(dict(event=menu[key]["event"], us=now))
    return steps


def validate_run(menu, inputs, outputs, source):
    decision_cases._text(source, "source")
    if (not isinstance(inputs, list) or not 1 <= len(inputs) <= MAX_LENGTH
            or not all(isinstance(k, str) and k in menu for k in inputs)):
        raise ValueError("each run needs 1 to 64 declared inputs")
    if not isinstance(outputs, list) or len(inputs) != len(outputs):
        raise ValueError("supply one output for every requested input")
    for value in outputs:
        recordings._integer(value, -(2**31), 2**31 - 1, "output")
