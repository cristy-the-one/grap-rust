"""Read explicit requirement IDs and pytest annotations from source, without imports."""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass

from .bundle import Artifact


def requirements(files: list[Artifact]) -> dict[str, dict]:
    found = {}
    for file in files:
        if file.kind != "requirement_source":
            continue
        lines = file.text().splitlines()
        for i, line in enumerate(lines):
            if not (match := re.match(r"^\.\. \w+_req::\s+(.+)$", line)):
                continue
            fields = {}
            body = []
            for part in lines[i+1:]:
                if part and not part[0].isspace():
                    break
                field = re.match(r"\s+:(\w+):\s*(.+)", part)
                if field:
                    fields[field[1]] = field[2]
                elif part.strip():
                    body.append(part.strip())
            if key := fields.get("id"):
                if key in found:
                    raise ValueError(f"duplicate requirement {key} at {file.revision}")
                found[key] = dict(id=key, title=match[1], text=" ".join(body),
                                  fields=fields, source=file.cite(line=i+1))
    return found


def annotations(files: list[Artifact]):
    for file in files:
        if file.kind == "implementation_source" and file.path.endswith(".rs"):
            for i, line in enumerate(file.text().splitlines(), 1):
                if match := re.match(r"\s*//\s*req-Id:\s*(\w+)\s*$", line):
                    yield match[1], file.cite(line=i)


def _integer(node, env):
    """Only bounded integer constants, aliases and a small set of arithmetic operators."""
    if isinstance(node, ast.Constant) and type(node.value) is int:
        value = node.value
    elif isinstance(node, ast.Name):
        value = env.get(node.id)
    elif (isinstance(node, ast.Attribute) and node.attr == "param"
          and isinstance(node.value, ast.Name) and node.value.id == "request"):
        value = env.get("request.param")
    elif isinstance(node, ast.BinOp):
        a, b = _integer(node.left, env), _integer(node.right, env)
        if isinstance(node.op, ast.Pow) and 0 <= b <= 63:
            value = a ** b
        elif isinstance(node.op, ast.Mult):
            value = a * b
        elif isinstance(node.op, ast.Sub):
            value = a - b
        else:
            raise ValueError
    else:
        raise ValueError
    if value is None or value.bit_length() > 64:
        raise ValueError
    return value


def _fixture_value(fn, param):
    env = {"request.param": param}
    for stmt in fn.body:
        if (isinstance(stmt, ast.Assign) and len(stmt.targets) == 1
                and isinstance(stmt.targets[0], ast.Name)):
            try:
                env[stmt.targets[0].id] = _integer(stmt.value, env)
            except ValueError:
                env.pop(stmt.targets[0].id, None)
        elif isinstance(stmt, ast.Return):
            return _integer(stmt.value, env)
        elif (isinstance(stmt, ast.If) and not stmt.orelse and len(stmt.body) == 1
              and isinstance(stmt.body[0], ast.Expr) and isinstance(stmt.body[0].value, ast.Call)
              and ast.unparse(stmt.body[0].value.func) in {"pytest.xfail", "pytest.skip"}):
            # Report only the configured value on the returning branch.
            continue
        else:
            raise ValueError
    raise ValueError


def _fixture(methods) -> dict:
    fixtures = [(fn, dec) for fn in methods for dec in fn.decorator_list
                if isinstance(dec, ast.Call) and ast.unparse(dec.func) == "pytest.fixture"
                and any(k.arg == "params" for k in dec.keywords)]
    if len(fixtures) != 1:
        return {}
    fn, dec = fixtures[0]
    kwargs = {k.arg: k.value for k in dec.keywords}
    params = kwargs["params"]
    if "ids" in kwargs or "name" in kwargs:
        return {}
    try:
        if isinstance(params, (ast.List, ast.Tuple)):
            values = [_integer(n, {}) for n in params.elts]
        elif (isinstance(params, ast.Call) and ast.unparse(params.func) == "range"
              and 1 <= len(params.args) <= 3 and not params.keywords):
            values = range(*(_integer(n, {}) for n in params.args))
        else:
            return {}
        if len(values) > 4096 or len(set(values)) != len(values):
            return {}
        return {str(p): dict(fixture=fn.name, line=dec.lineno, parameter=p,
                             value=_fixture_value(fn, p)) for p in values}
    except (ValueError, OverflowError):
        return {}


@dataclass
class Definition:
    family: str
    requirements: tuple[str, ...]
    source: dict
    expected_return_code: str | None
    parameters: dict
    assertions: tuple[int, ...]
    oracle: dict | None = None


def _literal_dict(node):
    """Reject duplicate keys, computed keys and unpacking."""
    if not isinstance(node, ast.Dict):
        return {}
    items = {}
    for key, value in zip(node.keys, node.values):
        if not isinstance(key, ast.Constant) or not isinstance(key.value, str) or key.value in items:
            return {}
        items[key.value] = value
    return items


def _body(fn):
    return fn.body[1:] if ast.get_docstring(fn) is not None else fn.body


def _oracle(methods, fn, params, codes):
    """Bind the configured argument and the direct assertion independently.

    A parameterized fixture on the same class does not prove which input the
    test configures. Follow only a direct, unmodified runtime field binding.
    """
    if not params or len(codes) != 1 or "test_config" not in methods:
        return None
    config = methods["test_config"][1]
    statements = _body(config)
    if (len(statements) != 1 or not isinstance(statements[0], ast.Return)
            or not any(isinstance(d, ast.Call) and ast.unparse(d.func) == "pytest.fixture"
                       for d in config.decorator_list)):
        return None
    fixture = next(iter(params.values()))["fixture"]
    if fixture not in {a.arg for a in config.args.args} or "results" not in {a.arg for a in fn.args.args}:
        return None
    runtime = _literal_dict(_literal_dict(statements[0].value).get("runtime"))
    fields = [k for k, v in runtime.items() if isinstance(v, ast.Name) and v.id == fixture]
    body = _body(fn)
    if len(fields) != 1 or not body or not isinstance(body[0], ast.Assert):
        return None
    if ast.unparse(body[0].test) != f"results.return_code == ResultCode.{codes[0]}":
        return None
    return dict(fixture=fixture, field=fields[0], config_line=statements[0].lineno,
                code=codes[0], assertion_line=body[0].lineno)


def _assertions(fn):
    """Direct assertion sites before any possible early return or generator exit."""
    for stmt in fn.body:
        if any(isinstance(n, (ast.Return, ast.Yield, ast.YieldFrom)) for n in ast.walk(stmt)):
            break
        if isinstance(stmt, ast.Assert):
            yield stmt.lineno


def _lineage(cls, classes):
    """Follow unambiguous in-file single inheritance. A child override wins."""
    seen = set()
    while cls is not None and cls.name not in seen:
        seen.add(cls.name)
        yield cls
        if len(cls.bases) != 1 or not isinstance(cls.bases[0], ast.Name):
            break
        cls = classes.get(cls.bases[0].id)


def definitions(files: list[Artifact]) -> dict[str, Definition]:
    found = {}
    for file in files:
        if file.kind != "test_definition" or not file.path.endswith(".py"):
            continue
        classes = {}
        for cls in (node for node in ast.parse(file.text()).body if isinstance(node, ast.ClassDef)):
            methods = {}
            for owner in _lineage(cls, classes):
                for fn in owner.body:
                    if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        methods.setdefault(fn.name, (owner, fn))
            classes[cls.name] = cls
            params = _fixture([fn for _, fn in methods.values()])
            for owner, fn in methods.values():
                for dec in fn.decorator_list:
                    if not isinstance(dec, ast.Call) or ast.unparse(dec.func) != "add_test_properties":
                        continue
                    for kw in dec.keywords:
                        if kw.arg != "partially_verifies" or not isinstance(kw.value, ast.List):
                            continue
                        keys = tuple(dict.fromkeys(n.value for n in kw.value.elts
                                                   if isinstance(n, ast.Constant)
                                                   and isinstance(n.value, str)))
                        if not keys:
                            continue
                        codes = [m[1] for stmt in fn.body if isinstance(stmt, ast.Assert)
                                 if (m := re.fullmatch(r"results\.return_code == ResultCode\.(\w+)",
                                                      ast.unparse(stmt.test)))]
                        family = f"{file.path}::{cls.name}::{fn.name}"
                        if family in found:
                            raise ValueError(f"ambiguous test definition {family}")
                        source = file.cite(line=kw.lineno, declared_by=owner.name, class_line=cls.lineno)
                        found[family] = Definition(family, keys, source,
                                                   codes[0] if len(codes) == 1 else None, params,
                                                   tuple(_assertions(fn)), _oracle(methods, fn, params, codes))
    return found
