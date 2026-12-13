"""Finite timed state machines for Cargo laws. The driver receives only inputs."""

from __future__ import annotations

from collections import defaultdict, deque
import re

from .cargo_project import digest
from .replay import _fields, _text


MAX_PREFIXES = 512
_MAX_US = 2**64 - 1
_ID = re.compile(r"[a-z][a-z0-9_]{0,47}")


def _identifier(name):
    if not _ID.fullmatch(_text(name)):
        raise ValueError("expected a short lowercase state, event or driver identifier")
    return name


def _delay(item):
    delay = item.get("after_us", 0)
    if type(delay) is not int or not 0 <= delay <= _MAX_US:
        raise ValueError("expected an unsigned microsecond delay")
    return delay


def _driver(project, functions, name):
    """Use a public step method or a project-owned adapter for an existing API."""
    if name != "library":
        path = f"tests/grap_drivers/{_identifier(name)}.rs"
        if path not in project.files:
            raise ValueError(f"missing test driver {path}")
        return dict(path=path, sha256=digest(project.files[path]), receiver="adapter::Driver", method="step")
    if len(functions) != 1:
        raise ValueError("the library driver needs one linked public method")
    parts = functions[0].split("::")
    if len(parts) != 3 or not parts[0].startswith("src/") or not parts[0].endswith(".rs"):
        raise ValueError("expected a public method such as src/lib.rs::Device::step")
    path, owner, method = parts
    modules = path[4:-3].split("/")
    if modules == ["lib"] or modules[-1] == "mod":
        modules.pop()
    if any(not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", x) for x in [*modules, owner, method]):
        raise ValueError("expected plain Rust identifiers for a state machine")
    return dict(receiver="::".join(["lib", *modules, owner]), method=method)


def _model(rule):
    names = "id requirement kind driver initial terminal transitions depth"
    optional = ("replay", "observations", "driver_sha256")
    _fields(rule, names + "".join(" " + k for k in optional if k in rule))
    labels = rule.get("observations", {})
    if not isinstance(labels, dict) or len(labels) > 128:
        raise ValueError("expected an object with at most 128 observation labels")
    for key, text in labels.items():
        if (not re.fullmatch(r"0|-?[1-9][0-9]{0,9}", key) or not -(2**31) <= int(key) < 2**31
                or len(_text(text)) > 64):
            raise ValueError("expected i32 keys with short observation labels")
    initial = _identifier(rule["initial"])
    terminal = rule["terminal"]
    if not isinstance(terminal, list) or len({_identifier(s) for s in terminal}) != len(terminal):
        raise ValueError("expected a list of distinct terminal states")
    depth = rule["depth"]
    if type(depth) is not int or not 1 <= depth <= 16:
        raise ValueError("expected depth between 1 and 16")
    rows = rule["transitions"]
    if not isinstance(rows, list) or not 1 <= len(rows) <= 128:
        raise ValueError("expected 1 to 128 transitions")
    edges = defaultdict(dict)
    targets = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("expected a transition object")
        _fields(row, "from event to expect" + (" after_us" if "after_us" in row else ""))
        source, event, target = (_identifier(row[k]) for k in ("from", "event", "to"))
        delay, expected = _delay(row), row["expect"]
        if type(expected) is not int or not -(2**31) <= expected < 2**31:
            raise ValueError("expected an i32 observation")
        if (event, delay) in edges[source]:
            raise ValueError(f"ambiguous transition at {source} for {event} after {delay} us")
        edges[source][event, delay] = dict(row, after_us=delay)
        targets.add(target)
    if initial not in edges or set(terminal) != targets - edges.keys():
        raise ValueError("declare every state without outgoing transitions as terminal")
    return edges


def _extend(steps, row):
    now = (steps[-1]["us"] if steps else 0) + row["after_us"]
    if now > _MAX_US:
        raise ValueError("state machine clock overflow")
    return [*steps, dict(row, us=now)]


def _histories(rule, edges):
    """Keep distinct histories even if they arrive at the same model state."""
    queue = deque([(rule["initial"], [])])
    cases, visited, prefixes = [], set(), 0
    while queue:
        state, steps = queue.popleft()
        if len(steps) == rule["depth"] or state not in edges:
            cases.append(dict(steps=steps))
            continue
        visited.add(state)
        for key, row in sorted(edges[state].items()):
            prefixes += 1
            if prefixes > MAX_PREFIXES:
                raise ValueError(f"more than {MAX_PREFIXES} legal prefixes, reduce the depth or branching")
            queue.append((row["to"], _extend(steps, row)))
    if visited != edges.keys():
        raise ValueError("unreachable transitions or insufficient depth to exercise them")
    # Exercise long histories first. Reduction independently searches short prefixes.
    cases.sort(key=lambda c: -len(c["steps"]))
    return cases, prefixes


def _replay(rule, edges):
    inputs = rule["replay"]
    if not isinstance(inputs, list) or not 1 <= len(inputs) <= rule["depth"]:
        raise ValueError("expected a nonempty replay within the model depth")
    steps, state = [], rule["initial"]
    for item in inputs:
        _fields(item, "event after_us")
        key = _identifier(item["event"]), _delay(item)
        row = edges.get(state, {}).get(key)
        if row is None:
            raise ValueError(f"illegal replay at state {state}")
        steps = _extend(steps, row)
        state = row["to"]
    return [dict(steps=steps)]


def compile_machine(project, functions, rule):
    edges = _model(rule)
    driver = _driver(project, functions, rule["driver"])
    if "driver_sha256" in rule and ("path" not in driver or rule["driver_sha256"] != driver["sha256"]):
        raise ValueError("the test driver does not match the saved SHA-256")
    cases, prefixes = _histories(rule, edges)
    if "replay" in rule:
        cases = _replay(rule, edges)
    metadata = dict(model=rule, driver=driver, prefixes=prefixes)
    return cases, metadata


def rust_body(driver, cases):
    """The expectation stays on the test side of the driver boundary."""
    header = ""
    if "path" in driver:
        header = f'    #[path = "{driver["path"][6:]}"]\n    mod adapter;\n'
    rows = []
    for case in cases:
        sequence = ", ".join(f'("{s["event"]}", {s["us"]}, {s["expect"]})' for s in case["steps"])
        rows.append(f"        &[{sequence}],\n")
    return (header + "    #[rustfmt::skip]\n    let cases: &[&[(&str, u64, i32)]] = &[\n"
            + "".join(rows) + "    ];\n" + """    for (index, events) in cases.iter().enumerate() {
        let case = index + 1;
        let mut device = %s::default();
        for (i, &(event, now_us, expected)) in events.iter().enumerate() {
            let step = i + 1;
            let actual: i32 = device.%s(event, now_us);
            assert!(
                actual == expected,
                "case {case}: step {step} {event} returned {actual}, expected {expected}"
            );
        }
    }
""" % (driver["receiver"], driver["method"]))


def observation(example):
    match = re.fullmatch(r"step ([1-9][0-9]*) ([a-z0-9_]+) returned (-?[0-9]+), expected (-?[0-9]+)",
                         example["observed"])
    steps = example["inputs"]["steps"]
    if not match or int(match[1]) > len(steps):
        return None
    index, event, actual, expected = int(match[1]), match[2], int(match[3]), int(match[4])
    row = steps[index - 1]
    if (event, expected) != (row["event"], row["expect"]) or actual == expected or not -(2**31) <= actual < 2**31:
        return None
    return dict(step=index, actual=actual, transition={k: v for k, v in row.items() if k != "us"})


def shorter_paths(law):
    """Every legal shorter word occurs as a prefix of at least one maximal path."""
    failure = law["witness"]["failure"]
    target = failure["transition"]
    paths = {}
    for case in law["cases"]:
        for i, row in enumerate(case["steps"][:failure["step"] - 1], 1):
            if all(row[k] == value for k, value in target.items()):
                steps = case["steps"][:i]
                key = tuple((s["event"], s["after_us"]) for s in steps)
                paths[key] = dict(steps=steps)
    return [paths[k] for k in sorted(paths, key=lambda p: (len(p), p))]
