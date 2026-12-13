"""Find concrete disagreements at the same unsigned configuration value.

Only explicit links within the selected revision participate. No test status
is interpreted as the value returned by a program.
"""

from __future__ import annotations

import ast
import operator
import re
from collections import Counter, defaultdict
from itertools import combinations

import pygrap

from .discovery import derive, matches_name

_OPERATORS = {"<": operator.lt, "<=": operator.le, ">": operator.gt,
              ">=": operator.ge, "==": operator.eq, "!=": operator.ne}
_CODES = {"SUCCESS": "accept", "PANIC": "reject"}
_UNSIGNED = {"u8": 8, "u16": 16, "u32": 32, "u64": 64, "usize": 32}
_SETUP = r" when the [\w-]+(?: [\w-]+)? is (?:built|configured|created)"
_SUBJECT = r"(?:a|an|the) [\w-]+(?: [\w-]+){0,6}"


def _power(value):
    return value > 0 and value & (value - 1) == 0


def _rule(text):
    """Recognize only statements where the direction of the predicate is known."""
    numeric = [c for c in derive(text) if c["kind"] == "boundary"]
    if len(numeric) != 1:
        return None
    check, = numeric
    spec = check["boundary"]
    if spec["step"] != "1" or spec["unit"] or any(int(n) < 0 for n in spec["limits"]):
        return None
    statement = check["claim"].rstrip(".")
    before, _, after = statement.partition(spec["expression"])
    if spec["kind"] == "range":
        # A text like "change from 2 to 5" is not a range contract.
        if not spec["expression"].lower().startswith("in ") or not re.fullmatch(
                rf"{_SUBJECT} (?:is configured(?:{_SETUP},)?|"
                r"(?:shall|must) be(?: configurable| configured| accepted)?) ", before, re.I):
            return None
        if re.search(r"\b(?:not|except|unless|if|without|only|and|or)\b", before, re.I):
            return None
        if after and not re.fullmatch(r", and does not change while the [\w-]+ runs", after, re.I):
            return None
        following = text[check["span"]["end"]:].strip()
        outside = bool(re.match(r"(?:a configuration|a value|values) outside this range "
                                rf"(?:shall|must) be rejected(?:{_SETUP})?(?:\.|$)", following, re.I))
        on_match, otherwise = "accept", "reject" if outside else None
    else:
        if not re.fullmatch(rf"{_SUBJECT} ", before, re.I):
            return None
        if re.search(r"\b(?:not|except|unless|if|when|without|only|and|or)\b", before, re.I):
            return None
        match = re.fullmatch(r" (?:shall|must) be (rejected|accepted)(?: as a non-recoverable error)?"
                             rf"(?:{_SETUP})?", after, re.I)
        if not match:
            return None
        on_match, otherwise = match[1].lower().removesuffix("ed"), None
    return dict(expression=spec["expression"], kind=spec["kind"], limits=list(map(int, spec["limits"])),
                relation=spec["relation"], on_match=on_match, otherwise=otherwise,
                span=check["span"], probes=[int(p["value"]) for p in spec["probes"]])


def _expected(rule, value):
    low = rule["limits"][0]
    if rule["kind"] == "range":
        matches = low <= value <= rule["limits"][1]
    elif rule["kind"] == "power_or_lower_bound":
        matches = value < low or not _power(value)
    else:
        matches = _OPERATORS[rule["relation"]](value, low)
    return rule["on_match"] if matches else rule["otherwise"]


def _entry(guard, value):
    for op, limit, _ in guard["atoms"]:
        if not (_power(value) if op == "power_of_two" else _OPERATORS[op](value, limit)):
            return "reject"
    return "accept"


def _rust(artifacts):
    if not hasattr(pygrap, "rust_evidence"):
        raise ValueError("rebuild pygrap from this checkout for Rust syntax analysis")
    guards, calls, errors = defaultdict(list), defaultdict(list), []
    for path, file in sorted(artifacts.items()):
        if file.kind != "implementation_source" or not path.endswith(".rs"):
            continue
        text = file.text()
        try:
            facts = pygrap.rust_evidence(text)
        except ValueError as exc:
            errors.append(dict(source=file.cite(), reason=str(exc)))
            continue
        lines = text.splitlines()
        for row in facts["guards"]:
            # The annotation must belong to this method's comment block.
            for index in range(row["line"] - 2, -1, -1):
                line = lines[index].strip()
                if not line.startswith("//"):
                    break
                if re.fullmatch(r"//\s*req-Id:\s*\w+", line):
                    guards[path, index + 1].append(dict(row, source=file.cite(line=row["assert_line"]),
                                                       annotation_line=index + 1))
        for test, owner, method, value, line, constant in facts["test_calls"]:
            calls[owner, method, value].append(dict(test=test, source=file.cite(line=line),
                                                     constant_line=constant or None))
    return guards, calls, errors


def _exit_codes(artifacts):
    """Only decode recorded JUnit return_code values with an archived codebook."""
    files = [a for a in artifacts.values() if a.kind == "test_harness"
             and a.path.rsplit("/", 1)[-1] == "result_code.py"]
    if len(files) != 1:
        return {}
    file, = files
    classes = [n for n in ast.parse(file.text()).body if isinstance(n, ast.ClassDef) and n.name == "ResultCode"]
    if len(classes) != 1:
        return {}
    result = {}
    for stmt in classes[0].body:
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant):
            continue
        if not (isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name)):
            return {}
        name = stmt.targets[0].id
        if name in _CODES:
            if (not isinstance(stmt.value, ast.Constant) or type(stmt.value.value) is not int
                    or stmt.value.value in result or any(r["name"] == name for r in result.values())):
                return {}
            result[stmt.value.value] = dict(name=name, disposition=_CODES[name], source=file.cite(line=stmt.lineno))
    return result if len(result) == len(_CODES) else {}


def _evidence(verification, trace, guard, codes):
    """Group repetitions by family, configured value, origin, status and raw outcome."""
    tests, observations = defaultdict(list), defaultdict(list)
    bound, skipped = set(), []
    for declaration in trace["definitions"]:
        fn = verification.test_families[declaration["family"]]
        oracle = fn.oracle
        if not oracle or oracle["field"] != guard["method"].removeprefix("set_") or oracle["code"] not in _CODES:
            skipped.append(fn.family)
            continue
        bound.add(fn.family)
        for p in fn.parameters.values():
            tests[p["value"]].append(dict(oracle, family=fn.family, source=fn.source,
                                          fixture_line=p["line"], parameter=p["parameter"],
                                          disposition=_CODES[oracle["code"]]))
    for report in trace["reports"]:
        groups = {}
        for case in report["cases"]:
            if case["family"] not in bound or not case["input"]:
                continue
            value = case["input"]["value"]
            status = case["status"]
            linked = case["link"] in ("definition", "definition+junit")
            direct = report["origin"] == "executed" and linked and status in ("passed", "failed")
            raw = case.get("return_code")
            actual = codes.get(raw) if direct else None
            key = (case["family"], value, case["link"], status, raw)
            if key not in groups:
                row = dict(family=case["family"], run=report["id"], attempt=report["attempt"],
                           url=report["url"], origin=report["origin"], status=status, direct=direct,
                           link=case["link"], example=case["case"], source=case["source"],
                           return_code=raw, actual=actual, count=0)
                groups[key] = row
                observations[value].append(row)
            groups[key]["count"] += 1
    return tests, observations, skipped


def _compare(value, rule, guard, tests, observations, mentions):
    expected, entry = _expected(rule, value), _entry(guard, value)
    claims = {"requirement": {expected} if expected else set(), "entry_guard": {entry},
              "assertion": {t["disposition"] for t in tests},
              "recorded": {r["actual"]["disposition"] for r in observations if r["actual"]}}
    conflicts = []
    for name, outcomes in claims.items():
        if len(outcomes) > 1:
            conflicts.append(f"opposing_{name}")
    for left, right in combinations(claims, 2):
        if claims[left] and claims[right] and claims[left].isdisjoint(claims[right]):
            conflicts.append(f"{left}_vs_{right}")
    statuses = {o["status"] for o in observations if o["direct"]}
    return dict(value=value, probe=value in rule["probes"], expected=expected, entry=entry,
                tests=tests, observations=observations, rust_tests=mentions,
                failed_test="failed" in statuses, conflicts=conflicts)


def _analyze(verification, req, rule, guards, calls, codes, run_id):
    trace = verification.trace(req["id"], run_id=run_id)
    matches = [guard for ref in trace["implementation_references"]
               for guard in guards[ref["path"], ref["line"]]]
    if len(matches) != 1 or not matches_name(matches[0]["method"].removeprefix("set_"), req):
        return None
    guard, = matches
    tests, observed, skipped = _evidence(verification, trace, guard, codes)
    # Include neighbours of both sources' thresholds, even when the fixtures
    # skip the entire region in which their behavior differs.
    domain_max = (1 << _UNSIGNED[guard["type"]]) - 1
    values = set(rule["probes"]) | set(tests)
    for op, n, _ in guard["atoms"]:
        if op != "power_of_two":
            values.update(i for i in (n - 1, n, n + 1) if 0 <= i <= domain_max)
    inputs = [_compare(v, rule, guard, tests[v], observed[v], calls[guard["owner"], guard["method"], v])
              for v in sorted(values) if 0 <= v <= domain_max]
    if not inputs:
        return None
    return dict(id=req["id"], title=req["title"], source=req["source"], text=req["text"],
                rule=rule, guard=guard, inputs=inputs, unbound_tests=skipped,
                outside_domain=sorted(v for v in values if not 0 <= v <= domain_max))


def contradictions(verification, *, requirement=None, run_id=None):
    records = verification.requirements
    if not records:
        raise ValueError("no requirements found for comparison")
    if requirement is not None and requirement not in records:
        raise ValueError(f"unknown requirement {requirement}")
    if run_id is not None and not any(r["id"] == run_id for r in verification.runs.values()):
        raise ValueError(f"unknown run {run_id} at {verification.revision}")
    guards, calls, errors = _rust(verification.artifacts)
    codes = _exit_codes(verification.artifacts)
    rows, skipped = [], []
    for key in ([requirement] if requirement is not None else sorted(records)):
        req = records[key]
        rule = _rule(req["text"])
        row = _analyze(verification, req, rule, guards, calls, codes, run_id) if rule else None
        if row:
            rows.append(row)
        else:
            reason = ("Need exactly one linked unsigned setter with a supported entry assertion."
                      if rule else "No supported, unambiguous integer acceptance or rejection rule.")
            skipped.append(dict(id=key, source=req["source"], reason=reason))
    inputs = [p for row in rows for p in row["inputs"]]
    observations = [o for p in inputs for o in p["observations"]]
    summary = dict(compared=len(rows), abstained=len(skipped), values=len(inputs),
                   conflicts=sum(bool(p["conflicts"]) for p in inputs),
                   test_values=sum(bool(p["tests"]) for p in inputs),
                   failed_values=sum(p["failed_test"] for p in inputs),
                   executed=sum(o["count"] for o in observations if o["direct"]),
                   recorded=sum(o["count"] for o in observations if o["actual"]),
                   kinds=dict(Counter(k for p in inputs for k in p["conflicts"])))
    return dict(project=verification.project, revision=verification.revision, run_id=run_id,
                comparisons=rows, abstentions=skipped, parse_errors=errors, summary=summary)
