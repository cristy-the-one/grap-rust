"""Emit an isolated private state replacement from an inferred update/output table."""

import re
from string import Template

from . import timed


def inspect(project, function, events):
    import pygrap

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


def _intervals(rule, clock):
    slot = rule["clock"]
    origin = "__origin" if clock != "__origin" else "__base"
    age = clock if slot == timed.START else f"{clock} - {origin}"
    expr = str(rule["values"][-1])
    if rule["cuts"]:
        arms = []
        lo = 0
        for cut, value in zip(rule["cuts"], rule["values"]):
            arms.append(f"    {lo}..={cut - 1} => {value},")
            lo = cut
        arms.append(f"    _ => {expr},")
        expr = f"match {age} {{\n" + "\n".join(arms) + "\n}"
    if slot == timed.START:
        return expr
    binding = origin if rule["cuts"] else "_"
    expr = expr.replace("\n", "\n    ")
    return (f"match self.clock_{slot + 1}_us {{\n    Some({binding}) => {expr},\n"
            f'    None => {rule["absent"]},\n}}')


def _updates(action, clock):
    for i, op in enumerate(action["clocks"], 1):
        field = f"self.clock_{i}_us"
        if op == "refresh":
            yield f"if {field}.is_some() {{\n    {field} = Some({clock});\n}}"
        elif op == "stamp":
            yield f"{field} = Some({clock});"
        elif op == "clear":
            yield f"{field} = None;"
    if action["mode"] != "keep":
        value = {"set": "true", "clear": "false", "toggle": "!self.mode"}[action["mode"]]
        yield f"self.mode = {value};"


def _condition(guard, clock):
    if guard["kind"] == "mode":
        return "self.mode" if guard["value"] else "!self.mode"
    slot = guard["clock"] + 1
    field = f"self.clock_{slot}_us"
    if guard["kind"] == "age":
        binding = "__at" if clock != "__at" else "__base"
        op = ">=" if guard["op"] == "ge" else "<"
        return f'matches!({field}, Some({binding}) if {clock} - {binding} {op} {guard["us"]})'
    op = ">" if guard["op"] == "gt" else ">="
    return (f"matches!(({field}, self.clock_{3 - slot}_us), "
            f"(Some(__a), Some(__b)) if __a {op} __b)")


def _hidden_arm(plan, event, clock, *, save_clock=True):
    action = plan["actions"][event]
    lines = []
    uses_time = any(a["cuts"] for a in plan["actions"].values())
    if uses_time and clock in ("__next", "__output", "__band"):
        lines.append(f"let __time = {clock};")
        clock = "__time"
    if action["cuts"]:
        tests = [f"usize::from({clock} - self.last_event_us >= {c})" for c in action["cuts"]]
        lines.append('let __band = ' + ' + '.join(tests) + ';')
    lines.append("let (__next, __output) = match self.phase {")
    for state, (targets, values) in enumerate(zip(action["next"], plan["outputs"][event]["values"])):
        cells = [f"({t}, {v})" for t, v in zip(targets, values)]
        expr = f'[{", ".join(cells)}][__band]' if len(set(cells)) > 1 else cells[0]
        lines.append(f"    {state} => {expr},")
    lines.extend(["    _ => unreachable!(),", "};", "self.phase = __next;"])
    if uses_time and save_clock:
        lines.append(f"self.last_event_us = {clock};")
    lines.append("__output")
    return "{\n    " + "\n    ".join(lines) + "\n}"


_MODULE = Template("""
pub mod candidate_$rank {
    #[derive(Default)]
    pub struct Controller {
        phase: u8,
        last_event_us: u64,
    }

    impl Controller {
        /// Unknown events and decreasing timestamps leave state unchanged.
        pub fn step(&mut self, event: &str, now_us: u64) -> Option<i32> {
            if now_us < self.last_event_us {
                return None;
            }
            let output = match event {
$arms
                _ => return None,
            };
            self.last_event_us = now_us;
            Some(output)
        }
    }

    #[test]
    fn replay_training() {
        let mut device = Controller::default();
        for &(event, us, observed, reset) in super::TRAINING {
            if reset {
                device = Controller::default();
            }
$assertion
        }
    }
}""")


def standalone(plans, training, *, sparse=False):
    """Render a library of hypotheses with one shared, training-only Rust replay."""
    ty = "Option<i32>" if sparse else "i32"
    assertion = "            assert_eq!(device.step(event, us), Some(observed));"
    if sparse:
        assertion = """            let actual = device.step(event, us).expect("known input");
            if let Some(value) = observed {
                assert_eq!(actual, value);
            }"""
    lines = ["//! Inferred hypotheses. Predictions outside the recording need independent evidence.",
             "", "#[cfg(test)]", f"const TRAINING: &[(&str, u64, {ty}, bool)] = &["]
    for run in training:
        for i, row in enumerate(run["steps"]):
            event = row["event"]
            if not re.fullmatch(r"[a-z][a-z0-9_]{0,47}", event):
                raise ValueError("invalid event identifier")
            value = row["output"]
            if sparse:
                value = "None" if value is None else f"Some({value})"
            lines.append(f'    ("{event}", {row["us"]}, {value}, {"true" if not i else "false"}),')
    lines.append("];")
    for plan in plans:
        arms = []
        for event in sorted(plan["actions"]):
            expr = _hidden_arm(plan, event, "now_us", save_clock=False).replace("\n", "\n                ")
            arms.append(f'                "{event}" => {expr}')
        lines.append(_MODULE.substitute(rank=plan["rank"], arms="\n".join(arms), assertion=assertion))
    return "\n".join(lines) + "\n"


def _arm(plan, event, clock):
    if plan["family"] == "hidden":
        return _hidden_arm(plan, event, clock)
    out = plan["outputs"][event]
    if out["kind"] == "regions":
        rules = [_intervals(r, clock) for r in out["branches"]]
        read = rules[0]
        if len(rules) == 2:
            low, high = (s.replace("\n", "\n    ") for s in rules)
            read = f"if self.mode {{\n    {high}\n}} else {{\n    {low}\n}}"
    else:
        read = _read(plan["family"], out, clock)
    action = plan["actions"][event]
    write = "\n".join(_updates(action, clock)) if plan["family"] == "timed" else _write(plan["family"], action, clock)
    if not write:
        return read + ","
    if plan["family"] == "timed" and "guard" in action:
        condition = _condition(action["guard"], clock)
        write = f"if {condition} {{\n    " + write.replace("\n", "\n    ") + "\n}"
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
    fields = {}
    if plan["family"] == "hidden":
        uses_time = any(a["cuts"] for a in plan["actions"].values())
        fields = dict(clocks=int(uses_time))
    elif plan["family"] == "timed":
        rules = [r for out in plan["outputs"].values() for r in out.get("branches", ())]
        actions = plan["actions"].values()
        slots = [r["clock"] for r in rules if r["clock"] != timed.START]
        slots.extend(i for a in actions for i, op in enumerate(a["clocks"]) if op != "keep")
        guards = list(timed.guards(plan))
        slots.extend(g["clock"] if g["kind"] == "age" else 1 for g in guards if g["kind"] != "mode")
        gated = (any(len(out.get("branches", ())) == 2 for out in plan["outputs"].values())
                 or any(g["kind"] == "mode" for g in guards))
        fields = dict(clocks=max(slots, default=-1) + 1, mode=gated or any(a["mode"] != "keep" for a in actions))
        uses_time = any(g["kind"] == "age" for g in guards) or any(r["cuts"] for r in rules) or any(
            op in ("stamp", "refresh") for a in actions for op in a["clocks"])
    else:
        uses_time = (any(r["kind"] == "threshold" for r in plan["outputs"].values())
                     or any(op in ("stamp", "refresh") for op in plan["actions"].values()))
    unused = "" if uses_time else f"\n        let _ = {clock};"
    body = unused + f'\n        match {layout["event"]} {{\n' + "\n".join(arms) + "\n        }\n    "
    if b"\r\n" in project.files[project.functions[function]["path"]]:
        body = body.replace("\r\n", "\n").replace("\n", "\r\n")
    reduced = project.with_state_fields(function, plan["family"], **fields)
    return reduced.with_function_body(function, body.encode())
