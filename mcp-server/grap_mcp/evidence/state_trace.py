"""Connect observed state changes to direct Rust field references and event arms."""

from __future__ import annotations

import re

import pygrap


def sites(project, law):
    if law["model"]["driver"] != "library":
        raise ValueError("state inspection requires a library driver")
    if not hasattr(pygrap, "state_sites"):
        raise ValueError("rebuild pygrap from this checkout for state diagnosis")
    key = law["function"]
    path, owner, method = key.split("::")
    raw = project.files[path]
    fn = project.functions[key]
    if b"__grap_diagnose" in raw:
        raise ValueError("reserved diagnosis names already in source")
    info = pygrap.state_sites(raw.decode(), owner, method, fn["line"])
    arms = {}
    referenced = set()
    for arm in info["arms"]:
        event = arm["event"]
        if event in arms or not fn["entry"] <= arm["start"] < arm["end"] <= fn["exit"]:
            raise ValueError("ambiguous or invalid event arm")
        arm["body"] = raw[arm["start"]:arm["end"]].decode()
        for access in ("reads", "writes"):
            arm[access] = [dict(field=f, line=line, column=column) for f, line, column in arm[access]]
            referenced.update(r["field"] for r in arm[access])
        arms[event] = arm
    events = {row["event"] for row in law["model"]["transitions"]}
    if not events <= arms.keys():
        raise ValueError("each modeled event needs a literal match arm")
    fields = {k: dict(type=ty, line=line) for k, (ty, line) in sorted(info["fields"].items()) if k in referenced}
    if not 1 <= len(fields) <= 16:
        raise ValueError("expected 1 to 16 directly referenced scalar or Option fields")
    if any(not re.fullmatch(r"(?:r#)?[a-zA-Z_][a-zA-Z0-9_]*", k) for k in [info["clock"], *fields]):
        raise ValueError("unsupported field or clock identifier")
    return dict(function=key, path=path, clock=info["clock"], fields=fields,
                arms={k: arms[k] for k in sorted(events)})


def instrument(project, layout):
    """Observe the selected arm before dispatch and the return value even for early returns."""
    key = layout["function"]
    fn = project.functions[key]
    raw = project.files[fn["path"]]
    fields = ", ".join("self." + name for name in layout["fields"])
    pattern = "|".join("{:?}" for _ in layout["fields"])
    pieces = [b" let __grap_diagnose_result: i32 = (|| {"]
    cursor = fn["entry"]
    for arm in sorted(layout["arms"].values(), key=lambda a: a["start"]):
        marker = (f'{{ ::std::println!("__grap_diagnose_before {arm["event"]} {{}} {pattern}", '
                  f'{layout["clock"]}, {fields}); ')
        pieces.extend([raw[cursor:arm["start"]], marker.encode(), raw[arm["start"]:arm["end"]], b" }"])
        cursor = arm["end"]
    pieces.append(raw[cursor:fn["exit"]])
    pieces.append((f'}})(); ::std::println!("__grap_diagnose_after {{}} {pattern}", '
                   f'__grap_diagnose_result, {fields}); __grap_diagnose_result ').encode())
    return project.with_function_body(key, b"".join(pieces))


def _values(text, fields):
    values = text.split("|")
    if len(values) != len(fields):
        raise ValueError("incomplete field snapshot")
    for value, info in zip(values, fields.values()):
        ty = info["type"]
        primitive = ty.removeprefix("Option<").removesuffix(">")
        number = r"(?:true|false)" if primitive == "bool" else r"-?[0-9]{1,20}"
        pattern = rf"(?:None|Some\({number}\))" if ty.startswith("Option") else number
        if not re.fullmatch(pattern, value):
            raise ValueError("unsupported field value")
    return dict(zip(fields, values))


def trace(raw, layout, steps, outputs):
    """Reject lost, duplicated, reordered or discontinuous records."""
    lines = [line.split() for line in raw.decode("utf-8", "replace").splitlines()
             if line.startswith("__grap_diagnose_")]
    if len(lines) != 2 * len(steps) or len(outputs) != len(steps):
        raise ValueError("missing or extra diagnostic observations")
    rows = []
    for i, (step, actual) in enumerate(zip(steps, outputs)):
        start, end = lines[2*i:2*i+2]
        event = step["event"]
        if (len(start) != 4 or start[:3] != ["__grap_diagnose_before", event, str(step["us"])]
                or len(end) != 3 or end[:2] != ["__grap_diagnose_after", str(actual)]):
            raise ValueError("instrumentation changed the replay or its observed output")
        before, after = (_values(line[-1], layout["fields"]) for line in (start, end))
        if rows and rows[-1]["after"] != before:
            raise ValueError("state changed outside the observed event arms")
        rows.append(dict(step=i + 1, event=event, us=step["us"], line=layout["arms"][event]["line"],
                         before=before, after=after, actual=actual, expected=step["expect"]))
    return rows


def proposals(layout, rows):
    """Try restoring a retained value at each intervening arm, including the consumer."""
    reader = layout["arms"][rows[-1]["event"]]
    plans = []
    for field in sorted({r["field"] for r in reader["reads"]} & layout["fields"].keys()):
        initial = rows[0]["before"][field]
        retained = rows[-1]["before"][field]
        if initial == retained:
            continue
        changed = [r for r in rows[:-1] if r["before"][field] != r["after"][field]]
        if not changed:
            continue
        producer = changed[-1]
        origin = layout["arms"][producer["event"]]
        writes = [r for r in origin["writes"] if r["field"] == field]
        reads = [r for r in reader["reads"] if r["field"] == field]
        seen = set()
        for step in rows[producer["step"]:]:
            arm = layout["arms"][step["event"]]
            if step["event"] in seen or any(w["field"] == field for w in arm["writes"]):
                continue
            seen.add(step["event"])
            plans.append(dict(field=field, retained=retained, initial=initial, writer=producer["step"],
                              writes=writes, reads=reads, event=step["event"], step=step["step"],
                              line=arm["line"], empty=arm["empty"], before=arm["body"]))
    # At the same site, try the value retained across more events first.
    return sorted(plans, key=lambda p: (not p["empty"], p["step"], p["writer"], p["field"]))


def intervene(project, layout, plan):
    """Change one arm in one temporary source copy. Only typed values can become literals."""
    key = layout["function"]
    fn = project.functions[key]
    raw = project.files[fn["path"]]
    arm = layout["arms"][plan["event"]]
    field = plan["field"]
    value = plan["initial"]
    _values(value, {field: layout["fields"][field]})
    statement = f"self.{field} = {value}"
    # A block arm need not have a trailing comma. Keep its braces and comments.
    replacement = statement if arm["body"] == "()" else f'{{ {statement}; {arm["body"]} }}'
    body = raw[fn["entry"]:arm["start"]] + replacement.encode() + raw[arm["end"]:fn["exit"]]
    return project.with_function_body(key, body), replacement
