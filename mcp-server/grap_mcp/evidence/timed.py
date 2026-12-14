"""Instruction set for inferred controllers with two optional clocks and a mode bit."""

from bisect import bisect_right


INITIAL = (False, None, None)
MODE_ACTIONS = ("keep", "set", "clear", "toggle")
CLOCK_ACTIONS = ("keep", "stamp", "refresh", "clear")
MAX_CUTS = 3
START = "startup"


def guards(code):
    for action in code["actions"].values():
        if isinstance(action, dict) and "guard" in action:
            yield action["guard"]


def tracks_order(code):
    return any(g["kind"] == "order" for g in guards(code))


def enabled(guard, stored, now):
    """Evaluate the guard on pre-event timestamps. Empty clocks fail comparisons."""
    if guard["kind"] == "mode":
        return stored[0] == guard["value"]
    slot = guard["clock"]
    stamp = stored[slot + 1]
    if stamp is None:
        return False
    if guard["kind"] == "age":
        return (now - stamp >= guard["us"]) == (guard["op"] == "ge")
    other = stored[2 - slot]
    return other is not None and (stamp > other or (stamp == other and guard["op"] == "ge"))


def update(stored, action, now):
    if "guard" in action and not enabled(action["guard"], stored, now):
        return stored
    return write_registers(stored, action, now)


def write_registers(stored, action, now):
    mode, a, b = stored

    def write(op, prior):
        if op == "stamp" or (op == "refresh" and prior is not None):
            return now
        return None if op == "clear" else prior

    switch = action["mode"]
    if switch != "keep":
        mode = not mode if switch == "toggle" else switch == "set"
    first, second = action["clocks"]
    return mode, write(first, a), write(second, b)


def branch(out, state):
    return int(state[0]) if len(out["branches"]) == 2 else 0


def segments(out, state):
    """The register can hold a timestamp or a symbolic clock index."""
    rule = out["branches"][branch(out, state)]
    clock = rule["clock"]
    origin = 0 if clock == START else state[clock + 1]
    if origin is None:
        return None, (), (rule["absent"],)
    return origin, rule["cuts"], rule["values"]


def read(out, state, now):
    origin, cuts, values = segments(out, state)
    return values[0] if not cuts else values[bisect_right(cuts, now - origin)]


def values(out):
    for rule in out["branches"]:
        yield from rule["values"]
        if "absent" in rule:
            yield rule["absent"]


def limits(code):
    """Ages beyond the last test of each clock are equivalent for every continuation."""
    caps = {START: 0, 0: 0, 1: 0}
    for guard in guards(code):
        if guard["kind"] == "age":
            slot = guard["clock"]
            caps[slot] = max(caps[slot], guard["us"])
        elif guard["kind"] == "order":
            # A fresh stamp can tie a register written at the same instant.
            for slot in (0, 1):
                caps[slot] = max(caps[slot], 1)
    for out in code["outputs"].values():
        for r in out.get("branches", ()):
            if r["cuts"]:
                caps[r["clock"]] = max(caps[r["clock"]], r["cuts"][-1])
    return caps


def axis(event, mode, index):
    # Event IDs cannot contain a dot. Keep distinct thresholds independent.
    return f"{event}.{mode}.{index + 1}"


def cutoffs(code):
    for event, out in code["outputs"].items():
        for mode, rule in enumerate(out.get("branches", ())):
            for i, cut in enumerate(rule["cuts"]):
                yield axis(event, mode, i), rule, i, cut


def ranges(doc, models):
    """Lower each boundary only across the preceding gap in certified ages.

    Disjoint gaps preserve ordering. Thus at any fixed age only one boundary
    in the selected branch can move across that age, even for A/B/A outputs.
    """
    code = doc["controller"]
    bounds = {key: [rule["cuts"][i - 1] + 1 if i else 1, cut]
              for key, rule, i, cut in cutoffs(code)}
    for key, model in models.items():
        edges = {}
        for edge in model["transitions"]:
            edges.setdefault(edge["from"], []).append(edge)
        for node in doc["invariants"][key]:
            for edge in edges[node["state"]]:
                delay = edge.get("after_us", 0)
                now = node["us"] + delay
                event = edge["event"]
                out = code["outputs"][event]
                if now >= 1 << 64 or out["kind"] == "constant":
                    continue
                stored = node["memory"]
                mode = branch(out, stored)
                rule = out["branches"][mode]
                clock = rule["clock"]
                age = node["us"] if clock == START else stored[clock + 1]
                if age is None:
                    continue
                for i, cut in enumerate(rule["cuts"]):
                    if age + delay < cut:
                        pair = bounds[axis(event, mode, i)]
                        pair[0] = max(pair[0], age + delay + 1)
    return bounds


def describe_guard(guard):
    if guard["kind"] == "mode":
        return f'mode {int(guard["value"])}'
    clock = guard["clock"] + 1
    if guard["kind"] == "age":
        op = "≥" if guard["op"] == "ge" else "<"
        return f'clock {clock} age {op} {guard["us"]} µs'
    condition = "later than" if guard["op"] == "gt" else "at or after"
    return f"clock {clock} stamped {condition} clock {3 - clock}"


def explain_prefix(question, programs):
    """Record modeled writes separately from the measured Rust responses."""
    decisions = []
    for rank, code in programs.items():
        if code["family"] != "timed" or not any(guards(code)):
            continue
        state = INITIAL
        for i, step in enumerate(question["history"], 1):
            event, now = step["event"], step["us"]
            action = code["actions"][event]
            after = update(state, action, now)
            if "guard" in action:
                decisions.append(dict(rank=rank, step=i, event=event, us=now, guard=action["guard"],
                                      taken=enabled(action["guard"], state, now),
                                      before=list(state), after=list(after)))
            state = after
    if decisions:
        question["guard_trace"] = decisions


def describe_action(action):
    if isinstance(action, str):
        return action
    edits = [f"{op} clock {i + 1}" for i, op in enumerate(action["clocks"]) if op != "keep"]
    if action["mode"] != "keep":
        edits.append(f'{action["mode"]} mode')
    text = ", ".join(edits) or "keep"
    return f'{text} if {describe_guard(action["guard"])}' if "guard" in action else text


def describe_axis(key, code=None):
    if "." not in key:
        return key
    event, branch_id, number = key.split(".")
    if code is None:
        return f"{event} branch {branch_id}, cutoff {number}"
    branches = code["outputs"][event]["branches"]
    mode, i = int(branch_id), int(number)
    values = branches[mode]["values"]
    name = f"{event} mode {mode}" if len(branches) > 1 else event
    return f"{name} #{i} ({values[i - 1]} → {values[i]})"


def describe_output(out, *, show_cuts=True):
    parts = []
    for mode, rule in enumerate(out["branches"]):
        clock = rule["clock"]
        result = str(rule["values"][0])
        for cut, value in zip(rule["cuts"], rule["values"][1:]):
            result += f", {value} from {cut} µs" if show_cuts else f" → {value}"
        if clock != START:
            result = f'clock {clock + 1} · {result}, {rule["absent"]} if empty'
        elif rule["cuts"]:
            result = f"since startup · {result}"
        parts.append(f"mode {mode} · {result}" if len(out["branches"]) > 1 else result)
    return " / ".join(parts)
