"""Shared contract for timed input alphabets and exact observations."""

from . import decision_cases, recordings


MAX_STATES = 8
MAX_LENGTH = 64
MAX_STEPS = 8192


def fault_limit(profile):
    return profile.get("resets", profile).get("max_faults")


def validate(profile):
    optional = {"resets", "max_states", "max_faults"}
    if not isinstance(profile, dict) or set(profile) - optional != {"question", "inputs", "reset_cost"}:
        raise ValueError("identification needs question, inputs and reset_cost")
    if "max_faults" in profile:
        if "resets" in profile:
            raise ValueError("with restart tests declare max_faults only inside resets")
        recordings._integer(profile["max_faults"], 0, 3, "max_faults")
    decision_cases._text(profile["question"], "question", 1024)
    recordings._integer(profile["reset_cost"], 0, 10**9, "reset_cost")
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
    if "resets" in profile:
        settings = profile["resets"]
        if not isinstance(settings, dict) or set(settings) - {"start", "depth"} != {"test", "max_faults"}:
            raise ValueError("resets needs test and max_faults")
        tests = settings["test"]
        if (not isinstance(tests, list) or not tests or not all(isinstance(k, str) and k in menu for k in tests)
                or len(tests) != len(set(tests))):
            raise ValueError("test needs distinct declared restart inputs")
        recordings._integer(settings["max_faults"], 0, 3, "max_faults")
        if settings.get("start") == "unknown":
            if "max_states" in profile or len(tests) == len(menu):
                raise ValueError("unknown starts need a non-restart input and no max_states")
            recordings._integer(settings.get("depth"), 1, 2, "depth")
            return symbols
        if "start" in settings or "depth" in settings:
            raise ValueError("only unknown starts use start and depth")
    recordings._integer(profile.get("max_states"), 1, MAX_STATES, "max_states")
    return symbols


def steps(menu, inputs):
    now, steps = 0, []
    for key in inputs:
        now += menu[key]["after_us"]
        steps.append(dict(event=menu[key]["event"], us=now))
    return steps


def validate_source(source):
    decision_cases._text(source, "source")


def validate_run(menu, inputs, outputs, source):
    validate_source(source)
    if (not isinstance(inputs, list) or not 1 <= len(inputs) <= MAX_LENGTH
            or not all(isinstance(k, str) and k in menu for k in inputs)):
        raise ValueError("each run needs 1 to 64 declared inputs")
    if not isinstance(outputs, list) or len(inputs) != len(outputs):
        raise ValueError("supply one output for every requested input")
    for value in outputs:
        recordings._integer(value, -(2**31), 2**31 - 1, "output")
