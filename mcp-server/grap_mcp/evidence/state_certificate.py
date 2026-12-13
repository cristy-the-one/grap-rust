"""Check inductive witnesses against external laws and the exact generated Rust, without search."""

from __future__ import annotations

import json

from . import state_inference, state_rust
from .cargo_impact import load_links
from .cargo_laws import compile_laws
from .cargo_project import digest, source_patch
from .replay import _unique


FORMAT = "grap-controller-proof-v1"
_MAX = 2**64 - 1


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _keys(obj, names):
    _require(isinstance(obj, dict) and obj.keys() == set(names), "unexpected certificate fields")


def _unsigned(value, maximum=_MAX):
    return type(value) is int and 0 <= value <= maximum


def program(plan):
    """Drop search metadata and retain just the instructions used by the emitter."""
    outputs = {e: {k: v for k, v in o.items() if k not in ("minimum", "absent_observed")}
               for e, o in plan["outputs"].items()}
    return dict(family=plan["family"], actions=plan["actions"], outputs=outputs)


def _validate_program(code, events):
    _keys(code, ["family", "actions", "outputs"])
    family = code["family"]
    _require(isinstance(family, str) and family in state_inference._FAMILIES, "unknown controller family")
    _keys(code["actions"], events)
    _keys(code["outputs"], events)
    for event in events:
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
    ceiling = max(out.get("cutoff", 0) for out in code["outputs"].values())
    absolute = family == "stateless" or (family == "u64" and "clear" in code["actions"].values())
    outgoing = {}
    for i, edge in enumerate(model["transitions"]):
        outgoing.setdefault(edge["from"], {})[i] = edge

    def region(q, stored, t):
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
        if family == "stateless":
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
        key = region(q, stored, t)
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
    _require(doc["format"] == FORMAT, "unknown proof format")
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
