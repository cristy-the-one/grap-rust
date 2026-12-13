"""Small, descriptive AST checks for linked Python tests. No test imports."""

from __future__ import annotations

import ast
from collections import Counter, defaultdict


def _comparison(stmt):
    if isinstance(stmt, ast.Assert) and isinstance(stmt.test, ast.Compare) and len(stmt.test.ops) == 1:
        return stmt.test.left, stmt.test.ops[0], stmt.test.comparators[0]
    return None


def _elapsed(expr):
    """Recognize a millisecond conversion of a timestamp difference."""
    if not (isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Mult)
            and isinstance(expr.right, ast.Constant) and expr.right.value == 1000):
        return False
    call = expr.left
    if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
            and call.func.attr == "total_seconds" and not call.args and not call.keywords):
        return False
    diff = call.func.value
    return (isinstance(diff, ast.BinOp) and isinstance(diff.op, ast.Sub)
            and all(isinstance(v, ast.Attribute) and v.attr == "timestamp" for v in (diff.left, diff.right)))


def _duration(loop):
    values = {}
    for stmt in loop.body:
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
            values[stmt.targets[0].id] = stmt.value
        elif pair := _comparison(stmt):
            left, op, right = pair
            if isinstance(op, ast.LtE):
                left, right = right, left
            elif not isinstance(op, ast.GtE):
                continue
            expr = values.get(left.id) if isinstance(left, ast.Name) else left
            if _elapsed(expr) and isinstance(right, ast.Name) and right.id.endswith("_ms"):
                yield ("elapsed_lower_bound", stmt,
                       "Compares a timestamp difference in milliseconds against a minimum inside a loop.")


def _sequence(loop, lengths):
    call = loop.iter
    if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id == "zip"
            and len(call.args) == 2 and all(isinstance(a, ast.Name) for a in call.args)
            and isinstance(loop.target, ast.Tuple) and len(loop.target.elts) == 2
            and all(isinstance(t, ast.Name) for t in loop.target.elts)):
        return
    a, b = [v.id for v in call.args]
    x, y = [v.id for v in loop.target.elts]
    if a == b or x == y:
        return
    strict = any(k.arg == "strict" and isinstance(k.value, ast.Constant) and k.value.value is True
                 for k in call.keywords)
    equal_length = (a in lengths and b in lengths and lengths[a] == lengths[b]
                    or lengths.get(a) == f"len({b})" or lengths.get(b) == f"len({a})")
    for stmt in loop.body:
        pair = _comparison(stmt)
        if not pair or not isinstance(pair[1], ast.Eq):
            continue
        left, _, right = pair
        if not (isinstance(left, ast.Attribute) and isinstance(right, ast.Attribute)
                and left.attr == right.attr and ast.unparse(left.value) == x and ast.unparse(right.value) == y
                or ast.unparse(left) == x and ast.unparse(right) == y):
            continue
        if strict or equal_length:
            yield ("paired_order", stmt, f"Compares {a} and {b} pairwise with an explicit length check.")
        else:
            yield ("prefix_only", stmt, f"zip stops at the shorter input. Check that len({a}) equals len({b}) "
                   "or use zip(..., strict=True). A missing tail can escape this comparison.")


def _patterns(fn):
    lengths = {}
    for stmt in fn.body:
        if isinstance(stmt, (ast.Return, ast.Raise, ast.Break, ast.Continue)):
            return
        if isinstance(stmt, ast.Assign):
            for target in stmt.targets:
                if isinstance(target, ast.Name):
                    lengths = {k: v for k, v in lengths.items() if target.id not in (k, v)}
        if pair := _comparison(stmt):
            left, op, right = pair
            if (isinstance(op, ast.Eq) and isinstance(left, ast.Call) and ast.unparse(left.func) == "len"
                    and len(left.args) == 1 and isinstance(left.args[0], ast.Name)
                    and (isinstance(right, (ast.Name, ast.Constant))
                         or isinstance(right, ast.Call) and ast.unparse(right.func) == "len")):
                lengths[left.args[0].id] = ast.unparse(right)
        if isinstance(stmt, ast.For):
            yield from _duration(stmt)
            yield from _sequence(stmt, lengths)


def inspect_assertions(trace, artifacts, functions):
    """The enclosing function and status are context, never a replay verdict."""
    status = defaultdict(Counter)
    for report in trace["reports"]:
        if report["origin"] == "executed":
            for case in report["cases"]:
                if case["link"] in ("definition", "definition+junit"):
                    status[case["family"]][case["status"]] += 1
    findings = []
    for definition in trace["definitions"]:
        source = definition["source"]
        path = source["path"]
        if path not in functions:
            functions[path] = {
                (cls.name, fn.name): fn for cls in ast.parse(artifacts[path].text()).body
                if isinstance(cls, ast.ClassDef) for fn in cls.body if isinstance(fn, ast.FunctionDef)
            }
        family = definition["family"]
        fn = functions[path].get((source["declared_by"], family.rsplit("::", 1)[1]))
        if fn is None:
            continue
        for kind, stmt, message in _patterns(fn):
            findings.append(dict(kind=kind, message=message, expression=ast.unparse(stmt.test),
                                 source=artifacts[path].cite(line=stmt.lineno), family=family,
                                 counts=dict(status[family])))
    return findings
