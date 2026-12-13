"""Check inductive witnesses against external laws and the exact generated Rust, without search."""

from __future__ import annotations

import json

from . import state_inference, state_rust, timed
from .cargo_impact import load_links
from .cargo_laws import compile_laws
from .cargo_project import digest, source_patch
from .replay import _unique


FORMAT = "grap-controller-proof-v1"
TIMED_FORMAT = "grap-controller-proof-v2"
GUARDED_FORMAT = "grap-controller-proof-v3"
_MAX = 2**64 - 1


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _keys(obj, names):
    _require(isinstance(obj, dict) and obj.keys() == set(names), "unexpected certificate fields")


def _unsigned(value, maximum=_MAX):
    return type(value) is int and 0 <= value <= maximum


def format_for(code):
    if code["family"] == "timed" and any(timed.guards(code)):
        return GUARDED_FORMAT
    return TIMED_FORMAT if code["family"] == "timed" else FORMAT


def _i32(value):
    return type(value) is int and -(2**31) <= value < 2**31


def _validate_guard(guard):
    _require(isinstance(guard, dict), "invalid update guard")
    kind = guard.get("kind")
    if kind == "mode":
        _keys(guard, ("kind", "value"))
        _require(type(guard["value"]) is bool, "invalid mode guard")
        return
    _require(kind in ("age", "order"), "unknown update guard")
    _keys(guard, ["kind", "clock", "op"] + (["us"] if kind == "age" else []))
    _require(_unsigned(guard["clock"], 1), "invalid guard clock")
    if kind == "age":
        _require(guard["op"] in ("ge", "lt") and _unsigned(guard["us"]) and guard["us"] > 0,
                 "invalid age guard")
    else:
        _require(guard["op"] in ("gt", "ge"), "invalid order guard")


def _validate_timed(action, out):
    guarded = isinstance(action, dict) and "guard" in action
    _keys(action, ["mode", "clocks"] + (["guard"] if guarded else []))
    _require(action["mode"] in timed.MODE_ACTIONS, "invalid mode update")
    ops = action["clocks"]
    _require(isinstance(ops, list) and len(ops) == 2 and all(op in timed.CLOCK_ACTIONS for op in ops),
             "invalid clock updates")
    if guarded:
        _require(action["mode"] != "keep" or ops != ["keep", "keep"], "guard without an update")
        _validate_guard(action["guard"])
    _require(isinstance(out, dict), "invalid observation")
    if out.get("kind") == "constant":
        _keys(out, ("kind", "value"))
        _require(_i32(out["value"]), "invalid constant")
        return
    _keys(out, ("kind", "branches"))
    _require(out["kind"] == "regions" and isinstance(out["branches"], list)
             and 1 <= len(out["branches"]) <= 2, "invalid mode branches")
    for rule in out["branches"]:
        _require(isinstance(rule, dict), "invalid timing rule")
        startup = rule.get("clock") == timed.START
        _keys(rule, ["clock", "cuts", "values"] + ([] if startup else ["absent"]))
        _require(startup or (_unsigned(rule["clock"], 1) and _i32(rule["absent"])), "invalid clock or idle value")
        cuts, values = rule["cuts"], rule["values"]
        _require(isinstance(cuts, list) and len(cuts) <= timed.MAX_CUTS
                 and all(_unsigned(v) and v > 0 for v in cuts) and cuts == sorted(set(cuts)),
                 "invalid or unordered timing cutoffs")
        _require(isinstance(values, list) and len(values) == len(cuts) + 1 and all(map(_i32, values))
                 and all(x != y for x, y in zip(values, values[1:])), "invalid timing regions")


def program(plan):
    """Drop search metadata and retain just the instructions used by the emitter."""
    outputs = {e: {k: v for k, v in o.items() if k not in ("minimum", "absent_observed")}
               for e, o in plan["outputs"].items()}
    return dict(family=plan["family"], actions=plan["actions"], outputs=outputs)


def _validate_program(code, events):
    _keys(code, ["family", "actions", "outputs"])
    family = code["family"]
    _require(isinstance(family, str) and family in state_inference._INITIAL, "unknown controller family")
    _keys(code["actions"], events)
    _keys(code["outputs"], events)
    for event in events:
        if family == "timed":
            _validate_timed(code["actions"][event], code["outputs"][event])
            continue
        _require(code["actions"][event] in state_inference._FAMILIES[family], "invalid update")
        out = code["outputs"][event]
        _require(isinstance(out, dict), "invalid observation")
        kind = out.get("kind")
        values = ["low", "high"]
        keys = ["kind"]
        if kind == "constant":
            values = ["value"]
        elif kind == "threshold" and family != "bool":
            _require(_unsigned(out.get("cutoff")), "invalid cutoff")
            keys.append("cutoff")
            if family == "Option<u64>":
                values.append("absent")
        elif not ((kind == "flag" and family == "bool") or (kind == "present" and family == "Option<u64>")):
            raise ValueError("invalid observation for this controller")
        _keys(out, keys + values)
        _require(all(type(out[k]) is int and -(2**31) <= out[k] < 2**31 for k in values), "invalid i32 result")


def check_counterexample(model, code, steps, actual):
    """Replay the original table with concrete times before feeding any failure back."""
    edges = {(r["from"], r["event"], r.get("after_us", 0)): r for r in model["transitions"]}
    initial = stored = state_inference._INITIAL[code["family"]]
    q, now = model["initial"], 0
    _require(steps, "empty counterexample")
    for i, step in enumerate(steps, 1):
        event, delay = step["event"], step["after_us"]
        row = edges.get((q, event, delay))
        now += delay
        _require(row and now <= _MAX and step == dict(row, after_us=delay, us=now), "illegal counterexample")
        observed = state_inference._read(code, stored, event, now)
        if i == len(steps):
            _require(observed == actual and observed != row["expect"], "mismatch did not reproduce")
        else:
            _require(observed == row["expect"], "earlier mismatch in the history")
        q = row["to"]
        stored = state_inference._advance(initial, stored, code["actions"][event], now)


def check_invariant(model, code, rows):
    """Check initiation, real predecessor edges and closure using concrete timestamp operations."""
    _require(isinstance(rows, list) and 1 <= len(rows) <= 65536, "missing or excessive invariant")
    family = code["family"]
    initial = state_inference._INITIAL[family]
    caps = timed.limits(code) if family == "timed" else None
    ordered = caps and timed.tracks_order(code)
    ceiling = max(caps.values()) if caps else max(out.get("cutoff", 0) for out in code["outputs"].values())
    absolute = family == "stateless" or (family == "u64" and "clear" in code["actions"].values())
    outgoing = {}
    for i, edge in enumerate(model["transitions"]):
        outgoing.setdefault(edge["from"], {})[i] = edge

    def region(q, stored, t):
        if caps:
            ages = tuple(None if at is None else min(t - at, caps[i]) for i, at in enumerate(stored[1:]))
            memory = (stored[0], *ages)
            if ordered:
                a, b = stored[1:]
                order = None if a is None or b is None else (a > b) - (a < b)
                memory = (*memory, order)
            return q, memory, min(t, caps[timed.START])
        if family == "stateless":
            memory = None
        elif family == "bool" or stored is None:
            memory = stored
        else:
            memory = min(t - stored, ceiling)
        return q, memory, min(t, ceiling) if absolute else 0

    # Decode each capped age into one concrete timestamp representative.
    nodes, registers = {}, []
    for i, row in enumerate(rows):
        _keys(row, ["state", "us", "memory", "via"])
        q, t, age = row["state"], row["us"], row["memory"]
        _require(isinstance(q, str) and q in outgoing and _unsigned(t), "invalid control or arrival time")
        if caps:
            _require(isinstance(age, list) and len(age) == (4 if ordered else 3) and type(age[0]) is bool,
                     "invalid mode or clock vector")
            _require(all(v is None or _unsigned(v, min(t, caps[j])) for j, v in enumerate(age[1:3])),
                     "impossible clock age")
            if ordered:
                _require(age[3] is None or (type(age[3]) is int and age[3] in (-1, 0, 1)), "invalid clock order")
            stored = (age[0], *(None if v is None else t - v for v in age[1:3]))
        elif family == "stateless":
            _require(age is None, "unexpected stored state")
            stored = 0
        elif family == "bool":
            _require(type(age) is bool, "expected Boolean state")
            stored = age
        elif family == "Option<u64>" and age is None:
            stored = None
        else:
            _require(_unsigned(age, min(t, ceiling)), "impossible timestamp age")
            stored = t - age
        key = (q, tuple(age), min(t, caps[timed.START])) if ordered else region(q, stored, t)
        _require(key not in nodes, "duplicate region")
        nodes[key] = t
        registers.append(stored)
        via = row["via"]
        if i == 0:
            _require(via is None and t == 0 and key == region(model["initial"], initial, 0), "invalid start")
            continue
        _require(isinstance(via, list) and len(via) == 2 and _unsigned(via[0], i - 1)
                 and _unsigned(via[1]), "invalid predecessor")
        parent, edge_id = via
        prev = rows[parent]
        edge = outgoing[prev["state"]].get(edge_id)
        _require(edge and prev["us"] + edge.get("after_us", 0) == t, "unreachable arrival time")
        updated = state_inference._advance(initial, registers[parent], code["actions"][edge["event"]], t)
        _require(region(edge["to"], updated, t) == key, "unreachable region")
        if ordered:
            # Recover exact stamps from the predecessor path. Saturation
            # alone cannot tell which of two old stamps was written last.
            registers[i] = updated

    checks = overflow = 0
    for row, stored in zip(rows, registers):
        for edge in outgoing[row["state"]].values():
            now = row["us"] + edge.get("after_us", 0)
            if now > _MAX:
                overflow += 1
                continue
            event = edge["event"]
            _require(state_inference._read(code, stored, event, now) == edge["expect"], "wrong transition output")
            checks += 1
            if edge["to"] in model["terminal"]:
                continue
            updated = state_inference._advance(initial, stored, code["actions"][event], now)
            target = region(edge["to"], updated, now)
            _require(target in nodes and nodes[target] <= now, "invariant is not closed")
    return dict(states=len(nodes), checks=checks, overflow=overflow, cap_us=ceiling)


def check(doc, project, laws, rules_ref, profile_ref, source, patch):
    """Bind all library laws for this method to the program and reproduce both artifacts."""
    _keys(doc, ("format", "revision", "function", "profile_sha256", "rules_sha256", "source_sha256",
                "patch_sha256", "controller", "invariants"))
    _require(doc["format"] in (FORMAT, TIMED_FORMAT, GUARDED_FORMAT), "unknown proof format")
    _require(doc["revision"] == project.revision, "different project snapshot")
    _require(doc["profile_sha256"] == profile_ref["sha256"] and doc["rules_sha256"] == rules_ref["sha256"],
             "different profile or laws")
    function = doc["function"]
    models = {k: v["model"] for k, v in laws.items() if v["function"] == function
              and v["kind"] == "state_machine" and v["model"]["driver"] == "library"}
    _require(models, "no applicable state machine")
    _keys(doc["invariants"], models)
    events = {edge["event"] for model in models.values() for edge in model["transitions"]}
    code = doc["controller"]
    _validate_program(code, events)
    _require(doc["format"] == format_for(code), "wrong proof format for controller family")
    layout = state_rust.inspect(project, function, events)
    candidate = state_rust.implement(project, function, layout, code)
    path = project.functions[function]["path"]
    _require(doc["source_sha256"] == digest(source) and candidate.files[path] == source, "source mismatch")
    _require(doc["patch_sha256"] == digest(patch) and source_patch(project, {path: source}) == patch, "patch mismatch")
    return {k: check_invariant(model, code, doc["invariants"][k]) for k, model in models.items()}


def check_file(project, profile, rules, certificate):
    """Use only the caller's inputs and fixed neighboring artifacts. Never execute project code."""
    links, profile_ref = load_links(project, profile)
    laws, rules_ref, _ = compile_laws(project, links, rules, expand_replays=True)
    doc = json.loads(certificate.read_bytes(), object_pairs_hook=_unique)
    source = certificate.with_name("implementation.rs").read_bytes()
    patch = certificate.with_name("verified.patch").read_bytes()
    return check(doc, project, laws, rules_ref, profile_ref, source, patch)
