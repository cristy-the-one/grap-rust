"""Check inductive witnesses against external laws and the exact generated Rust, without search."""

from __future__ import annotations

import json

from . import hidden, state_inference, timed


FORMAT = "grap-controller-proof-v1"
TIMED_FORMAT = "grap-controller-proof-v2"
GUARDED_FORMAT = "grap-controller-proof-v3"
HIDDEN_FORMAT = "grap-controller-proof-v4"
_MAX = 2**64 - 1


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _keys(obj, names):
    _require(isinstance(obj, dict) and obj.keys() == set(names), "unexpected certificate fields")


def _unsigned(value, maximum=_MAX):
    return type(value) is int and 0 <= value <= maximum


def format_for(code):
    if code["family"] == "hidden":
        return HIDDEN_FORMAT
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


def _validate_hidden(code):
    """All states must have a total response and successor for every delay band."""
    size = None
    boundaries = 0
    for event, op in code["actions"].items():
        out = code["outputs"][event]
        _keys(op, ("cuts", "next"))
        _keys(out, ("kind", "values"))
        cuts = op["cuts"]
        _require(isinstance(cuts, list) and len(cuts) <= hidden.MAX_CUTS
                 and all(_unsigned(c) and c for c in cuts) and cuts == sorted(set(cuts)),
                 "invalid inter-event delays")
        boundaries += len(cuts)
        _require(out["kind"] == "states" and isinstance(op["next"], list)
                 and isinstance(out["values"], list), "invalid state table")
        if size is None:
            size = len(op["next"])
        _require(1 <= size <= hidden.MAX_STATES and len(op["next"]) == len(out["values"]) == size,
                 "inconsistent state count")
        for targets, values in zip(op["next"], out["values"]):
            _require(isinstance(targets, list) and isinstance(values, list)
                     and len(targets) == len(values) == len(cuts) + 1
                     and all(_unsigned(t, size - 1) for t in targets) and all(map(_i32, values)),
                     "invalid state transition")
    _require(size and boundaries <= hidden.MAX_CUTS, "invalid hidden controller size")
    reached = {0}
    for _ in range(size):
        reached.update({t for op in code["actions"].values() for s in reached for t in op["next"][s]})
    _require(len(reached) == size, "unreachable controller state")


def _validate_program(code, events):
    _keys(code, ["family", "actions", "outputs"])
    family = code["family"]
    _require(isinstance(family, str) and family in state_inference._INITIAL, "unknown controller family")
    _keys(code["actions"], events)
    _keys(code["outputs"], events)
    if family == "hidden":
        _validate_hidden(code)
        return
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
        elif family == "hidden":
            # At the start of every outgoing edge the previous timestamp
            # equals the current arrival time, so no age needs to be stored.
            memory = stored[0]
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
        elif family == "hidden":
            size = len(next(iter(code["actions"].values()))["next"])
            _require(_unsigned(age, size - 1), "invalid hidden state")
            stored = (age, t)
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


def check_separation(models, code, bound, witnesses):
    """Check a state lower bound directly against the external law tables.

    Each pair of prefixes must disagree on a shared continuation. Verify
    complete paths within individual laws, with no stitching at shared names.
    The lower bound is independent of the candidate's actual state numbers.
    """
    size = len(next(iter(code["actions"].values()))["next"])
    _require(_unsigned(bound, size) and bound > 0 and isinstance(witnesses, list)
             and len(witnesses) == bound * (bound - 1) // 2, "invalid state lower bound")
    tables = []
    for model in models.values():
        edges = {(r["from"], r["event"], r.get("after_us", 0)): (r["expect"], r["to"])
                 for r in model["transitions"]}
        tables.append((model["initial"], edges))

    def verify(path, length):
        _require(isinstance(path, list) and length <= len(path) <= 65536, "invalid distinguishing history")
        active, word, raw, now = tables, [], [], 0
        for step in path:
            _keys(step, ("event", "after_us", "expect"))
            event, delay, output = step["event"], step["after_us"], step["expect"]
            _require(isinstance(event, str) and event in code["actions"] and _unsigned(delay) and _i32(output),
                     "invalid distinguishing input")
            now += delay
            active = [(edge[1], edges) for state, edges in active
                      if (edge := edges.get((state, event, delay))) and edge[0] == output]
            _require(active and now <= _MAX, "distinguishing history is not required by any single law")
            band = sum(delay >= cut for cut in code["actions"][event]["cuts"])
            word.append((event, band))
            raw.append((event, delay))
        return tuple(word[:-length]), word[-length:], tuple(raw[:-length]), raw[-length:], output

    pairs, prefixes = set(), {}
    exact = True
    for item in witnesses:
        _keys(item, ("paths", "length"))
        paths, length = item["paths"], item["length"]
        _require(isinstance(paths, list) and len(paths) == 2 and _unsigned(length) and length,
                 "invalid separating pair")
        a, u, raw_a, raw_u, x = verify(paths[0], length)
        b, v, raw_b, raw_v, y = verify(paths[1], length)
        _require(a != b and u == v and x != y, "histories do not separate two states")
        pair = frozenset((a, b))
        _require(pair not in pairs, "duplicate separating pair")
        pairs.add(pair)
        left = prefixes.setdefault(a, raw_a)
        right = prefixes.setdefault(b, raw_b)
        exact &= raw_u == raw_v and left == raw_a and right == raw_b
    _require(bound == 1 or len(prefixes) == bound, "incomplete pairwise state separation")
    return dict(states=size, minimum=bound, pairs=len(pairs), exact_delays=exact)


def check(doc, project, laws, rules_ref, profile_ref, source, patch, *, details=None):
    """Bind all library laws for this method to the program and reproduce both artifacts."""
    # Checking observed paths alone needs neither Cargo nor the native extension.
    from . import state_rust
    from .cargo_project import digest, source_patch

    fields = ["format", "revision", "function", "profile_sha256", "rules_sha256", "source_sha256",
              "patch_sha256", "controller", "invariants"]
    if isinstance(doc, dict) and doc.get("format") == HIDDEN_FORMAT:
        fields.extend(("lower_bound", "distinctions"))
    _keys(doc, fields)
    _require(doc["format"] in (FORMAT, TIMED_FORMAT, GUARDED_FORMAT, HIDDEN_FORMAT), "unknown proof format")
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
    counts = {k: check_invariant(model, code, doc["invariants"][k]) for k, model in models.items()}
    if code["family"] == "hidden":
        separation = check_separation(models, code, doc["lower_bound"], doc["distinctions"])
        if details is not None:
            details.update(separation)
    return counts


def check_file(project, profile, rules, certificate, *, details=None):
    """Use only the caller's inputs and fixed neighboring artifacts. Never execute project code."""
    from .cargo_impact import load_links
    from .cargo_laws import compile_laws
    from .replay import _unique

    links, profile_ref = load_links(project, profile)
    laws, rules_ref, _ = compile_laws(project, links, rules, expand_replays=True)
    doc = json.loads(certificate.read_bytes(), object_pairs_hook=_unique)
    source = certificate.with_name("implementation.rs").read_bytes()
    patch = certificate.with_name("verified.patch").read_bytes()
    return check(doc, project, laws, rules_ref, profile_ref, source, patch, details=details)
