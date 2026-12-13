"""Emit an isolated private state replacement from an inferred update/output table."""

import re

import pygrap


def inspect(project, function, events):
    path, owner, method = function.split("::")
    raw = project.files[path]
    fn = project.functions[function]
    if not hasattr(pygrap, "state_sites"):
        raise ValueError("rebuild pygrap from this checkout for state synthesis")
    info = pygrap.state_sites(raw.decode(), owner, method, fn["line"])
    if "rewrite" not in info:
        raise ValueError("rebuild pygrap from this checkout for state synthesis")
    scope = info["rewrite"]
    if not scope:
        raise ValueError("expected private scalar fields, derived Default and a single local dispatch method")
    arms = [r["event"] for r in info["arms"]]
    if len(arms) != len(events) or set(arms) != events:
        raise ValueError("every literal arm must be modeled exactly once in the implementation")
    if any(not re.fullmatch(r"[a-z][a-z0-9_]{0,47}", e) for e in events):
        raise ValueError("expected plain modeled event identifiers")
    names = [scope["event"], info["clock"]]
    if any(not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", n) or n == "__value" for n in names):
        raise ValueError("unsupported event or clock identifier")
    start, end = scope["fallback"]
    if not fn["entry"] <= start < end <= fn["exit"]:
        raise ValueError("invalid fallback range")
    fields = {k: dict(type=ty, line=line) for k, (ty, line) in sorted(info["fields"].items())}
    return dict(event=scope["event"], clock=info["clock"], fields=fields,
                fallback=raw[start:end].decode(), order=arms)


def _branch(condition, low, high):
    if (low, high) == (0, 1):
        return f"i32::from({condition})"
    return f"if {condition} {{ {high} }} else {{ {low} }}"


def _read(family, output, clock):
    kind = output["kind"]
    if kind == "constant":
        return str(output["value"])
    low, high = output["low"], output["high"]
    if kind == "flag":
        return _branch("self.active", low, high)
    if kind == "present":
        return _branch("self.last_event_us.is_some()", low, high)
    cutoff = output["cutoff"]
    if family == "Option<u64>":
        absent = output["absent"]
        binding = "at" if clock != "at" else "start"
        fallback = f"_ => {low}," if absent == low else f"Some(_) => {low},\n    None => {absent},"
        return ("match self.last_event_us {\n"
                f"    Some({binding}) if {clock} - {binding} >= {cutoff} => {high},\n    {fallback}\n}}")
    age = clock if family == "stateless" else f"{clock} - self.last_event_us"
    return _branch(f"{age} >= {cutoff}", low, high)


def _write(family, op, clock):
    if op == "keep":
        return ""
    if family == "bool":
        value = {"set": "true", "clear": "false", "toggle": "!self.active"}[op]
        return f"self.active = {value};"
    if op == "refresh":
        return ("if self.last_event_us.is_some() {\n"
                f"    self.last_event_us = Some({clock});\n}}")
    if family == "u64":
        value = "0" if op == "clear" else clock
    else:
        value = "None" if op == "clear" else f"Some({clock})"
    return f"self.last_event_us = {value};"


def _arm(plan, event, clock):
    out = plan["outputs"][event]
    read = _read(plan["family"], out, clock)
    write = _write(plan["family"], plan["actions"][event], clock)
    if not write:
        return read + ","
    # Read the old value first when the same input both observes and updates state.
    if out["kind"] == "constant":
        block = f"{write}\n{read}"
    else:
        block = f"let __value = {read};\n{write}\n__value"
    return "{\n    " + block.replace("\n", "\n    ") + "\n}"


def implement(project, function, layout, plan):
    clock = layout["clock"]
    arms = []
    for event in layout["order"]:
        expr = _arm(plan, event, clock).replace("\n", "\n            ")
        arms.append(f'            "{event}" => {expr}')
    fallback = layout["fallback"]
    arms.append(f'            _ => {fallback},')
    timed = (any(r["kind"] == "threshold" for r in plan["outputs"].values())
             or any(op in ("stamp", "refresh") for op in plan["actions"].values()))
    unused = "" if timed else f"\n        let _ = {clock};"
    body = unused + f'\n        match {layout["event"]} {{\n' + "\n".join(arms) + "\n        }\n    "
    if b"\r\n" in project.files[project.functions[function]["path"]]:
        body = body.replace("\r\n", "\n").replace("\n", "\r\n")
    reduced = project.with_state_fields(function, plan["family"])
    return reduced.with_function_body(function, body.encode())
