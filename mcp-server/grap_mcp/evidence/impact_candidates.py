"""Construct focused Rust tests from trusted source and previously observed assertion sites."""

from collections import defaultdict

import pygrap

from .cargo_project import digest
from .search import greedy_cover


def _matching_bytes(raw, expected):
    # A Git blob can differ from a working copy by the checkout's newline policy.
    lf = raw.replace(b"\r\n", b"\n")
    for data in (raw, lf, lf.replace(b"\n", b"\r\n")):
        if digest(data) == expected:
            return data
    raise ValueError("the reference file does not match the baseline SHA-256")


def _layout(raw):
    if not hasattr(pygrap, "cargo_test_layout"):
        raise ValueError("rebuild pygrap from this checkout for Rust test generation")
    return pygrap.cargo_test_layout(raw.decode("utf-8"))


def _case(layout, test):
    matches = [item for item in layout["cases"] if item["line"] == test["line"]
               and (test["name"] == item["scope"] + item["name"]
                    or test["name"].endswith("::" + item["scope"] + item["name"]))]
    if len(matches) != 1 or not matches[0]["plain"]:
        raise ValueError("expected one plain synchronous #[test] function at the recorded site")
    case = matches[0]
    if [list(stmt[:2]) for stmt in case["statements"]] != test["assertions"]:
        raise ValueError("the assertions must be standalone statements")
    return case


def _focused(raw, case, keep, name, newline):
    """Preserve setup, including loops and local bindings. Remove unrelated assertion statements."""
    indent = raw[raw.rfind(b"\n", 0, case["start"]) + 1:case["start"]]
    if indent.strip():
        indent = b"    " * case["scope"].count("::")
    prefix = indent + b"#[test]\n" + indent + b"fn " + name.encode()
    body = raw[case["body"]:case["end"]]
    for line, column, left, right in reversed(case["statements"]):
        if (line, column) in keep:
            continue
        if not case["body"] <= left < right < case["end"]:
            raise ValueError("invalid statement range")
        start = raw.rfind(b"\n", 0, left) + 1
        end = raw.find(b"\n", right)
        if end != -1 and not raw[start:left].strip() and not raw[right:end].strip():
            left, right = start, end + 1
        body = body[:left - case["body"]] + body[right - case["body"]:]
    return (prefix + body.replace(b"\r\n", b"\n")).replace(b"\n", newline).decode()


def _candidate(project, baseline, test, targets, read_source, used):
    previous = baseline["tests"][test]
    path = previous["path"]
    if path not in project.files or not path.endswith(".rs"):
        raise ValueError("the original Rust file is missing")
    expected = baseline["files"][path]
    current = project.files[path]
    raw = current if digest(current) == expected else _matching_bytes(read_source(path), expected)
    original = _case(_layout(raw), previous)
    locations = [(line, col) for line, col, _, _ in original["statements"]]
    keep = {site for site in targets.values()}
    if not keep.issubset(locations):
        raise ValueError("the prior failure is outside the trusted assertion statements")
    layout = _layout(current)
    sites = [offset for prefix, offset in layout["scopes"] if prefix == original["scope"]]
    if len(sites) != 1:
        raise ValueError("the original module is missing or ambiguous")

    # If only the profile lost the test, reconnect the existing definition.
    existing = project.tests.get(test)
    if existing and existing["path"] == path:
        old_fn = raw[original["start"]:original["end"]].replace(b"\r\n", b"\n")
        for item in layout["cases"]:
            if (item["line"] == existing["line"] and item["name"] == original["name"]
                    and item["scope"] == original["scope"] and item["plain"]
                    and current[item["start"]:item["end"]].replace(b"\r\n", b"\n") == old_fn):
                return dict(kind="relink", test=test, source_test=test, path=path, source_sha256=expected,
                            ordinals={k: locations.index(v) for k, v in targets.items()})

    stem = "grap_regression_" + original["name"]
    prefix = test.rsplit("::", 1)[0] + "::"
    name, number = stem, 1
    while prefix + name in used:
        number += 1
        name = f"{stem}_{number}"
    used.add(prefix + name)
    retained = [pos for pos in locations if pos in keep]
    newline = b"\r\n" if b"\r\n" in current else b"\n"
    code = _focused(raw, original, keep, name, newline)
    return dict(kind="generate", test=prefix + name, source_test=test, path=path, source_sha256=expected,
                offset=sites[0], code=code, ordinals={k: retained.index(v) for k, v in targets.items()})


def propose(project, baseline, losses, read_source):
    """Find a deterministic cover of lost path/edit pairs using known detectors."""
    targets = defaultdict(dict)
    for index, loss in enumerate(losses):
        for test, site in loss["previous"]["detectors"].items():
            targets[test][index] = site["line"], site["column"]
    options, skipped = {}, []
    used = set(project.tests) | project.ambiguous
    for test, sites in sorted(targets.items()):
        try:
            candidate = _candidate(project, baseline, test, sites, read_source, used)
            if candidate["kind"] == "relink":
                for index in list(candidate["ordinals"]):
                    if test in losses[index]["current"]["outcomes"]:
                        del candidate["ordinals"][index]
                if not candidate["ordinals"]:
                    raise ValueError("the identical test is already selected and no longer detects the edit")
            options[test] = candidate
        except ValueError as exc:
            skipped.append(dict(test=test, reason=str(exc)))
    coverage = {name: set(c["ordinals"]) for name, c in options.items()}
    order = greedy_cover(coverage, lambda t: (options[t]["kind"] != "relink", len(options[t].get("code", "")), t))
    candidates = [options[test] for test in order]
    covered = set().union(*(c["ordinals"] for c in candidates))
    return candidates, skipped, sorted(set(range(len(losses))) - covered)


def materialize(project, links, candidates, losses):
    """Build the exact source and profile that will be tested. Leave all inputs untouched."""
    insertions = defaultdict(lambda: defaultdict(list))
    for candidate in candidates:
        if candidate["kind"] == "generate":
            insertions[candidate["path"]][candidate.pop("offset")].append(candidate["code"].encode())
        for index in candidate["ordinals"]:
            tests = links[losses[index]["requirement"]]["tests"]
            if candidate["test"] not in tests:
                tests.append(candidate["test"])
    replacements = {}
    for path, groups in insertions.items():
        raw = project.files[path]
        newline = b"\r\n" if b"\r\n" in raw else b"\n"
        for offset, cases in sorted(groups.items(), reverse=True):
            line = raw.rfind(b"\n", 0, offset) + 1
            if not raw[line:offset].strip():
                offset = line
            gap = newline if raw[:offset].endswith(b"\n") else newline * 2
            raw = raw[:offset] + gap + (newline * 2).join(cases) + newline + raw[offset:]
        replacements[path] = raw
    patched = project.with_test_sources(replacements)
    generated = {c["test"] for c in candidates if c["kind"] == "generate"}
    if patched.tests.keys() != project.tests.keys() | generated:
        raise ValueError("candidate introduced unexpected or ambiguous test definitions")
    for candidate in candidates:
        case = patched.tests[candidate["test"]]
        if case["path"] != candidate["path"]:
            raise ValueError("candidate moved to a different file")
        candidate["targets"] = []
        for index, ordinal in candidate.pop("ordinals").items():
            if ordinal >= len(case["assertions"]):
                raise ValueError("expected assertion missing from the candidate")
            line, column = case["assertions"][ordinal]
            candidate["targets"].append(dict(loss=index, line=line, column=column))
    profile = dict(version=1, project=project.package, requirements=list(links.values()))
    return patched, profile, replacements
