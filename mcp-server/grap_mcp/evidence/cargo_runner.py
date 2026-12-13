"""Build the original and the probed library, then run exact libtest cases."""

from __future__ import annotations

from collections import defaultdict
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

from .cargo_project import digest


def instrument(project, plan, template):
    """Emit nested switches in the original expression arms. Only one can be active."""
    guards = {}
    routes = []
    inserts = defaultdict(lambda: defaultdict(list))
    for route in plan["routes"]:
        chain = []
        for key in route["chain"]:
            fn = project.functions[key]
            if not fn["editable"]:
                raise ValueError(f"cannot instrument {key}")
            if key not in guards:
                guards[key] = len(guards) + 1
                guard = f' let __grap_guard = crate::__grap_impact::enter({guards[key]}); '
                inserts[fn["path"]][fn["entry"]].append(guard.encode())
            chain.append(guards[key])
        routes.append(f'({route["id"]}, &{chain})')
    for edit in sorted(plan["edits"], key=lambda e: (e["start"], -e["end"])):
        path, left, right = edit["path"], edit["start"], edit["end"]
        if project.files[path][left:right] != edit["before"].encode():
            raise ValueError("edit no longer matches source")
        # A nested left operand can start the enclosing switch's else block.
        # Rust parses a bare block there as a statement before e.g. >=.
        nested_left = bool(inserts[path][left])
        prefix = f'{{ if crate::__grap_impact::visit({edit["id"]}) {{ {edit["after"]} }} else {{ '
        if nested_left:
            prefix = "(" + prefix
        inserts[path][left].append(prefix.encode())
        inserts[path][right].insert(0, b" } })" if nested_left else b" } }")
    changed = {}
    for path, additions in inserts.items():
        raw = project.files[path]
        if b"__grap_" in raw:
            raise ValueError(f"reserved probe names already present in {path}")
        parts, cursor = [], 0
        for offset, items in sorted(additions.items()):
            parts.extend([raw[cursor:offset], *items])
            cursor = offset
        changed[path] = b"".join([*parts, raw[cursor:]])
    header = "const ROUTES: &[(usize, &[usize])] = &[" + ", ".join(routes) + "];"
    runtime = template.replace("// GRAP_ROUTES", header).encode()
    lib = "src/lib.rs"
    changed[lib] = changed.get(lib, project.files[lib]) + b"\n" + runtime
    return changed


def _build(project, root, target, tests):
    args = ["cargo", "test", "--offline", "--no-run", "--message-format=json",
            "--target-dir", str(target), "-p", project.package]
    if (root / "Cargo.lock").exists():
        args.append("--locked")
    targets = sorted({case["target"] for case in tests.values()})
    for name in targets:
        args.extend(["--lib"] if name == "lib" else ["--test", name])
    process = subprocess.run(args, cwd=root, env=dict(os.environ, CARGO_PROFILE_TEST_DEBUG="0"),
                             stdin=subprocess.DEVNULL, capture_output=True, timeout=300)
    binaries, errors = {}, []
    for line in process.stdout.splitlines():
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if msg.get("reason") == "compiler-message" and msg["message"]["level"] == "error":
            errors.append(msg["message"]["rendered"] or msg["message"]["message"])
        if msg.get("reason") != "compiler-artifact" or not msg.get("executable") or not msg["profile"]["test"]:
            continue
        artifact = msg["target"]
        key = "lib" if "lib" in artifact["kind"] else artifact["name"]
        expected = "src/lib.rs" if key == "lib" else f"tests/{key}.rs"
        if key not in targets or Path(artifact["src_path"]) != root / expected:
            continue
        exe = Path(msg["executable"]).resolve(strict=True)
        if not exe.is_relative_to(target.resolve()) or key in binaries:
            raise ValueError(f"invalid or ambiguous Cargo test executable for {key}")
        binaries[key] = exe
    if process.returncode:
        reason = "\n".join(errors) or process.stderr.decode("utf-8", "replace")
        raise ValueError("Cargo build failed. " + reason[-2400:])
    if set(targets) != binaries.keys():
        raise ValueError(f"missing Cargo test targets {sorted(set(targets) - binaries.keys())}")
    return binaries


def _verdict(case, code, text, shift):
    """Never infer success from zero matched tests or a detection from an arbitrary panic."""
    name = re.escape(case["name"])
    if code == 0 and re.search(rf"^test {name} \.\.\. ok$", text, re.M) and "ok. 1 passed; 0 failed" in text:
        return dict(state="passed")
    if code == 101 and re.search(rf"^test {name} \.\.\. FAILED$", text, re.M) and "0 passed; 1 failed" in text:
        panic = re.search(r"panicked at ([^\n]+):(\d+):(\d+):\n([^\n]*)", text)
        if panic and panic[1].replace("\\", "/") == case["path"]:
            line = int(panic[2]) - shift
            if [line, int(panic[3])] in case["assertions"]:
                return dict(state="assertion", line=line, column=int(panic[3]), message=panic[4][:300])
    return dict(state="incomplete", message=f"Missing, ignored, or unexpected test outcome (exit {code}).")


def _trial(root, exe, case, active, timeout, folder, shift):
    folder.mkdir()
    with TemporaryDirectory() as hits:
        env = dict(os.environ, GRAP_ACTIVE=active, GRAP_HITS=hits)
        env.pop("RUST_TEST_NOCAPTURE", None)
        args = [exe, "--exact", case["name"], "--color", "never", "--test-threads=1", "--format", "pretty"]
        if case.get("show_output"):
            args.append("--show-output")
        try:
            result = subprocess.run(args, cwd=root, stdin=subprocess.DEVNULL, capture_output=True,
                                    timeout=timeout, env=env)
        except subprocess.TimeoutExpired:
            return dict(state="incomplete", message="Test timed out.", hits=[])
        raw = result.stdout + b"\n" + result.stderr
        text = raw.decode("utf-8", "replace").replace("\r\n", "\n")
        evidence = _verdict(case, result.returncode, text, shift)
        markers = sorted(p.name for p in Path(hits).iterdir() if re.fullmatch(r"\d+-\d+", p.name))
        log = folder / "test.txt"
        log.write_bytes(raw)
        return dict(evidence, hits=markers, exit_code=result.returncode, log=log.relative_to(folder.parent.parent).as_posix(),
                    sha256=digest(raw))


def _pair(root, binaries, case, active, timeout, folder, shift=0):
    folder.mkdir()
    runs = [_trial(root, binaries[case["target"]], case, active, timeout, folder / str(i), shift)
            for i in (1, 2)]
    return dict(state=pair_state(runs, active), trials=runs)


def pair_state(runs, active):
    """Apply the same repeatability rule during execution and saved-log review."""
    a, b = runs
    state = "incomplete"
    if a["state"] == b["state"] and a["hits"] == b["hits"] and (not active or active in a["hits"]):
        if a["state"] == "passed":
            state = "survived" if active else "passed"
        elif (active and a["state"] == "assertion"
              and all(a[k] == b[k] for k in ("line", "column", "message"))):
            state = "detected"
    return state


def line_shift(plan, case):
    return sum(e["after"].count("\n") for e in plan["edits"]
               if e["path"] == case["path"] and e["line"] < case["line"])


def comparisons(plan):
    """The ordered matrix also determines the on-disk trial numbers."""
    for edit in plan["edits"]:
        for route in plan["routes"]:
            if edit["function"] == route["chain"][-1]:
                for name in route["tests"]:
                    yield dict(edit=edit["id"], route=route["id"], requirement=route["requirement"], test=name)


def _write(root, files):
    for path, content in files.items():
        dest = root / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(content)


def _verify(root, files):
    for path, content in files.items():
        if (root / path).read_bytes() != content:
            raise ValueError(f"build input changed during campaign at {path}")


def _controls(project, root, target, tests, output, timeout, result, phase, shifts):
    binaries = _build(project, root, target, tests)
    result["builds"][phase] = {k: digest(p.read_bytes()) for k, p in binaries.items()}
    lock = digest((root / "Cargo.lock").read_bytes())
    if result.setdefault("lock_sha256", lock) != lock:
        raise ValueError("Cargo.lock changed between control builds")
    for i, (name, case) in enumerate(tests.items(), 1):
        result[phase][name] = _pair(root, binaries, case, "", timeout, output / f"{phase}-{i}", shifts.get(name, 0))
    return binaries


def run_original(project, tests, output, timeout):
    """Run the same two independent controls even for functions with no mutation sites."""
    result = dict(builds={}, original={})
    try:
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "app"
            _write(root, project.files)
            _controls(project, root, Path(tmp) / "build", tests, output, timeout, result, "original", {})
            _verify(root, project.files)
    except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
        result["blocked"] = str(exc)
    return result


def _run(project, plan, template, output, timeout, root, target, result):
    if not plan["tests"] or not plan["edits"]:
        raise ValueError("no testable function edits selected")
    patched = instrument(project, plan, template)
    result["instrumented"] = {p: digest(data) for p, data in patched.items()}
    tests = plan["tests"]
    _write(root, project.files)
    shifts = {name: line_shift(plan, case) for name, case in tests.items()}
    for phase in ("original", "probed"):
        if phase == "probed":
            _write(root, patched)
        binaries = _controls(project, root, target, tests, output, timeout, result, phase,
                             shifts if phase == "probed" else {})
        _verify(root, project.files if phase == "original" else {**project.files, **patched})
        if any(pair["state"] != "passed" for pair in result[phase].values()):
            result["failed_phase"] = phase
            raise ValueError(f"Not all {phase} tests passed twice. No mutations scored.")

    for index, record in enumerate(comparisons(plan), 1):
        name = record["test"]
        active = f'{record["edit"]}-{record["route"]}'
        if active not in result["probed"][name]["trials"][0]["hits"]:
            record.update(state="unreached", trials=[])
        else:
            folder = output / f"comparison-{index}"
            record.update(_pair(root, binaries, tests[name], active, timeout, folder, shifts[name]))
        result["comparisons"].append(record)
    _verify(root, {**project.files, **patched})


def execute(project, plan, template, output, timeout):
    result = dict(exit_code=2, builds={}, original={}, probed={}, comparisons=[])
    try:
        with TemporaryDirectory() as tmp:
            _run(project, plan, template, output, timeout, Path(tmp) / "app", Path(tmp) / "build", result)
    except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
        result["blocked"] = str(exc)
        return result
    result["results"], result["exit_code"] = score(plan, result["comparisons"])
    return result


def score(plan, records):
    groups = defaultdict(list)
    for c in records:
        groups[c["requirement"], c["edit"]].append(c)
    results = []
    for (req, edit), group in sorted(groups.items()):
        states = {c["state"] for c in group}
        state = next(s for s in ("detected", "incomplete", "survived", "unreached") if s in states)
        results.append(dict(requirement=req, edit=edit, state=state,
                            detectors=sorted({c["test"] for c in group if c["state"] == "detected"})))
    code = 2
    if results and not plan["gaps"] and not any(c["state"] == "incomplete" for c in records):
        code = int(any(r["state"] != "detected" for r in results))
    return results, code
