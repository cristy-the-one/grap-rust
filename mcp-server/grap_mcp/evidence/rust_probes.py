"""Bind replay schemas to typed Rust observation points. Edit by UTF-8 byte span."""

from __future__ import annotations

from collections import defaultdict
import json
import re

from .temporal import schema_for


def _markers(lines, start):
    """Only contiguous line comments immediately above the parsed item."""
    if start:
        for i in range(start - 2, -1, -1):
            if not lines[i].lstrip().startswith("//"):
                break
            match = re.fullmatch(r"\s*//\s*(req-Id|grap-event):\s*(\S+)\s*", lines[i])
            if match:
                yield match[1], match[2], i + 1


def locate(raw, *, mutations=False):
    import pygrap

    if not hasattr(pygrap, "probe_sites"):
        raise ValueError("rebuild pygrap from this checkout for Rust instrumentation")
    text = raw.decode("utf-8")
    if text.startswith("\ufeff"):
        raise ValueError("use UTF-8 without a BOM for Rust instrumentation")
    if "__grap_" in text:
        raise ValueError("source already contains reserved __grap_ names")
    lines = text.split("\n")
    if mutations:
        try:
            sites = pygrap.probe_sites(text, mutations=True)
        except TypeError as exc:
            raise ValueError("rebuild pygrap from this checkout for mutation testing") from exc
    else:
        sites = pygrap.probe_sites(text)
    for site in sites:
        direct = list(dict.fromkeys(marker for line in (site["start_line"], site["attr_line"], site["line"])
                                    for marker in _markers(lines, line)))
        inherited = _markers(lines, site["impl_line"])
        site["links"] = {key: i for tag, key, i in [*inherited, *direct] if tag == "req-Id"}
        names = [name for tag, name, _ in direct if tag == "grap-event"]
        if len(names) > 1:
            raise ValueError(f"multiple grap-event annotations at line {site['line']}")
        site["event"] = names[0] if names else site["name"]
        if raw[site["entry"] - 1:site["entry"]] != b"{" or raw[site["exit"]:site["exit"] + 1] != b"}":
            raise ValueError("Rust source byte offsets do not match function braces")
    return sites


_TYPES = {int: {"unsigned", "u64"}, bool: {"bool"}, str: {"&str"}}
_VARIANTS = {int: "Count", bool: "Flag", str: "Text"}


def _bind(site, fields):
    if not site["plain"]:
        return None, "Needs a direct synchronous function with plain parameters and attributes."
    params = site["parameters"].copy()
    clock = params.pop("now_us", "u64")
    if clock != "u64":
        return None, "The logical clock must be now_us: u64."
    if params.keys() - fields.keys():
        return None, "Unexpected parameters. Check field names and clock units."
    sources = {}
    remaining = fields.keys() - params.keys()
    if site["result"] != "()":
        if len(remaining) != 1 or site["may_escape"]:
            return None, "Needs one unambiguous result field and a body without early returns or macros."
        name = next(iter(remaining))
        params[name] = site["result"]
        sources[name] = "return"
    for name, kind in fields.items():
        if params.get(name) not in _TYPES[kind]:
            return None, f"Need {name} as {' or '.join(sorted(_TYPES[kind]))}."
        sources.setdefault(name, name)
    return sources, None


def _call(index, site, sources, fields):
    # Identifiers here come only from the closed replay schema, never the profile.
    args = []
    for name, kind in fields.items():
        value = "__grap_result" if sources[name] == "return" else name
        if kind is int and site["parameters"].get(name, site["result"]) == "unsigned":
            value = f"{value} as u64"
        args.append(f'("{name}", crate::__grap_capture::Value::{_VARIANTS[kind]}({value}))')
    clock = "::std::option::Option::" + ("Some(now_us)" if "now_us" in site["parameters"] else "None")
    return f'crate::__grap_capture::record({index}, {clock}, "{site["event"]}", &[{", ".join(args)}]);'


def _match(check, sites, path):
    key = check["requirement"]
    concurrent = check.get("ordering") == "causal"
    schema = schema_for(check)
    selected = []
    for event, fields in schema.items():
        candidates = [s for s in sites if key in s["links"] and s["event"] == event]
        if len(candidates) != 1:
            check["issues"].append(f"{event} needs one linked function. Found {len(candidates)}.")
        for site in candidates:
            sources, issue = _bind(site, fields)
            entry = dict(path=path, line=site["line"], annotation=site["links"][key],
                         function="::".join(filter(None, (site["owner"], site["name"]))),
                         event=event, fields=sources, at="entry" if site["result"] == "()" else "return")
            check["sites"].append(entry)
            if issue:
                check["issues"].append(f"{entry['function']} at line {entry['line']}. {issue}")
            else:
                selected.append((site, sources, fields))
    if concurrent:
        if any("now_us" in s["parameters"] for s, _, _ in selected):
            check["issues"].append("Causal probes require worker order without a logical clock argument.")
        check["clock"] = "worker sequence"
        return selected
    if len({s["owner"] for s, _, _ in selected}) > 1:
        check["issues"].append("Events span different owners. Confirm a single controller context.")
    clocks = {"now_us" if "now_us" in s["parameters"] else "Instant" for s, _, _ in selected}
    if len(clocks) > 1:
        check["issues"].append("Cannot mix now_us and Instant clocks in one stream.")
    if not check["issues"]:
        check["clock"] = clocks.pop()
    return selected


def _metadata(plan, streams, track_reach):
    # JSON inside ASCII Rust string literals. Never insert profile text as code.
    header = json.dumps(dict(version=1, project=plan["project"], revision=plan["revision"]))[:-1]
    header += ',"streams":['
    modes = {"Instant": "Host", "now_us": "Logical", "worker sequence": "Causal"}
    literals = [f"({json.dumps(json.dumps(key))}, Mode::{modes[clock]})" for key, clock in streams]
    return (f"const HEADER: &str = {json.dumps(header)};\n"
            f"    const TRACK_REACH: bool = {str(track_reach).lower()};\n"
            f"    const CHECKS: &[(&str, Mode)] = &[{', '.join(literals)}];")


def _queue(check, sites, path):
    """Prefer explicit boundaries. Otherwise try one non-escaping local VecDeque."""
    if check["kind"] != "fifo" or check.get("ordering") == "causal":
        return None
    key = check["requirement"]
    linked = [s for s in sites if key in s["links"]]
    if any(s["event"] in ("put", "take") for s in linked):
        return None
    queues = [(s, q) for s in linked for q in s["queues"]]
    if not queues:
        return None
    if len(queues) != 1:
        check["issues"].append("Multiple local queues share this requirement.")
        return None
    site, queue = queues[0]
    if (not site["plain"] or not queue["valid"]
            or not re.fullmatch(r"[a-zA-Z_]\w*", queue["name"], re.ASCII)):
        check["issues"].append("Cannot track all queue uses. Check aliases, macros and unsupported operations.")
    for method, line, _, _ in queue["operations"]:
        event = "put" if method.startswith("push") else "take"
        check["sites"].append(dict(path=path, line=line, annotation=site["links"][key],
                                   function=f"{site['name']} · {queue['name']}.{method}", event=event,
                                   at="successful operation", payload=queue["payload"],
                                   fields={"item": "stored" if event == "put" else "removed"}))
    if {s["event"] for s in check["sites"]} != {"put", "take"}:
        check["issues"].append("Need both insertion and removal sites.")
    check["clock"] = "Instant"
    return queue


def _wrap_queue(inserts, queue, index):
    inserts[queue["start"]] += f"\n    crate::__grap_capture::start_queue({index});"
    for method, _, start, end in queue["operations"]:
        if method.startswith("push"):
            item = f'{queue["name"]}.{method.removeprefix("push_")}()'
            inserts[start] += "{ "
            inserts[end] = f"; crate::__grap_capture::put({index}, {item}); }}" + inserts[end]
        else:
            inserts[start] += f"crate::__grap_capture::take({index}, "
            inserts[end] = ")" + inserts[end]


def instrument_rust(plan, raw, path, template, *, sites=None, driver="", reach=None):
    if sites is None:
        sites = locate(raw)
    mains = [s for s in sites if s["name"] == "main" and s["owner"] is None]
    edits, streams, inserts = defaultdict(list), [], defaultdict(str)
    for check in plan["checks"]:
        if check["action"] != "review":
            continue
        queue = _queue(check, sites, path)
        selected = [] if queue or check["issues"] else _match(check, sites, path)
        if len(mains) != 1 or not mains[0]["plain"] or mains[0]["result"] != "()":
            check["issues"].append("Need one unconditional, synchronous fn main() returning unit.")
        if check["issues"]:
            continue
        check["action"] = "instrument"
        check["collector"] = "instrumented.rs"
        if queue:
            _wrap_queue(inserts, queue, len(streams))
        for site, sources, fields in selected:
            call = _call(len(streams), site, sources, fields)
            edits[site["entry"], site["exit"], site["result"] != "()"].append(call)
        streams.append((check["id"], check["clock"]))
    if not streams:
        return {}
    if reach is not None:
        # Inside any queue/result wrappers, exactly where the edited expression executes.
        start, end = reach
        if not 0 <= start < end <= len(raw):
            raise ValueError("invalid mutation expression range")
        inserts[start] += "{ crate::__grap_capture::reach(); "
        inserts[end] = " }" + inserts[end]
    entry = edits[mains[0]["entry"], mains[0]["exit"], False]
    entry.insert(0, "let __grap_guard = crate::__grap_capture::begin();")
    if driver:
        entry.insert(1, driver)
    for (start, end, result), calls in edits.items():
        body = "\n        ".join(calls)
        if result:
            inserts[start] = "\n        let __grap_result = {" + inserts[start]
            inserts[end] += f"}};\n        {body}\n        __grap_result\n    "
        else:
            inserts[start] = f"\n        {body}\n" + inserts[start]
    parts, last = [], 0
    for offset, insertion in sorted(inserts.items()):
        parts.extend((raw[last:offset], insertion.encode()))
        last = offset
    runtime = template.replace("// GRAP_METADATA", _metadata(plan, streams, reach is not None))
    parts.extend((raw[last:], b"\n", runtime.encode()))
    return {"instrumented.rs": b"".join(parts)}
