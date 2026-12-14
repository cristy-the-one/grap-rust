"""Read a local Cargo library into an immutable build snapshot without invoking Cargo."""

from __future__ import annotations

from collections import defaultdict
from copy import copy
from difflib import unified_diff
from hashlib import sha256
from pathlib import Path, PurePosixPath
import re
import subprocess
import tomllib

import pygrap


_RUST_AREAS = ("src", "tests", "examples", "benches")


def digest(raw):
    return sha256(raw).hexdigest()


def source_patch(project, replacements):
    """Produce a Git patch using repo-relative names and normalized text lines."""
    pieces = []
    for path, data in sorted(replacements.items()):
        if any(c in path for c in '\r\n\t"\\'):
            raise ValueError("unsupported patch filename")
        before = project.files[path].decode().replace("\r\n", "\n").splitlines(keepends=True)
        after = data.decode().replace("\r\n", "\n").splitlines(keepends=True)
        for line in unified_diff(before, after, "a/" + path, "b/" + path):
            pieces.append(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n")
    return "".join(pieces).encode()


def snapshot_digest(hashes):
    return digest(b"".join(k.encode() + b"\0" + bytes.fromhex(h) for k, h in sorted(hashes.items())))


def _facts(raw, path):
    if not hasattr(pygrap, "cargo_facts"):
        raise ValueError("rebuild pygrap from this checkout for Cargo impact analysis")
    if raw.startswith(b"\xef\xbb\xbf"):
        raise ValueError(f"{path} needs UTF-8 without a BOM")
    try:
        return pygrap.cargo_facts(raw.decode("utf-8"))
    except ValueError as exc:
        raise ValueError(f"cannot parse {path}. {exc}") from exc


def _snapshot(root):
    """Preserve conventional package layout and explicitly named workspace members."""
    files = {}

    def add(p):
        if not p.is_file() or p.is_symlink() or p.resolve() != p or not p.is_relative_to(root):
            raise ValueError(f"expected a regular file inside the project at {p}")
        files[p.relative_to(root).as_posix()] = p.read_bytes()

    add(root / "Cargo.toml")
    manifest = tomllib.loads(files["Cargo.toml"].decode("utf-8"))
    package = manifest.get("package", {}).get("name")
    if not package or manifest.get("lib", {}).get("path", "src/lib.rs") != "src/lib.rs":
        raise ValueError("expected a root Cargo package with src/lib.rs")
    roots = [root]
    for member in manifest.get("workspace", {}).get("members", []):
        if member == ".":
            continue
        if not member or Path(member).anchor or ".." in Path(member).parts or "*" in member:
            raise ValueError("workspace members must be explicit directories inside the project")
        path = root / member
        add(path / "Cargo.toml")
        roots.append(path)
    if (root / "Cargo.lock").exists():
        add(root / "Cargo.lock")
    for folder in roots:
        if (folder / "build.rs").exists():
            add(folder / "build.rs")
        for area in _RUST_AREAS:
            directory = folder / area
            if directory.exists() and directory.resolve() != directory:
                raise ValueError(f"linked project directory {directory}")
            for p in directory.rglob("*.rs"):
                add(p)
    if "src/lib.rs" not in files:
        raise ValueError("missing src/lib.rs")
    return package, files


def _resolve(module, parts, aliases):
    """Resolve explicit local paths without falling back to a global name match."""
    parts = list(parts)
    if parts[0] in aliases:
        choices = aliases[parts[0]]
        if len(choices) != 1:
            return None
        parts = choices[0] + parts[1:]
        if not parts or parts[0] not in ("crate", "self", "super"):
            module = ()
    if parts[0] == "crate":
        module, parts = (), parts[1:]
    elif parts[0] == "self":
        parts = parts[1:]
    while parts and parts[0] == "super":
        if not module:
            return None
        module, parts = module[:-1], parts[1:]
    return module + tuple(parts)


def _functions(raw, path, facts):
    for row in facts["functions"]:
        if raw[row["entry"] - 1:row["entry"]] != b"{" or raw[row["exit"]:row["exit"] + 1] != b"}":
            raise ValueError(f"invalid function offsets in {path}")
        content = raw[row["start"]:row["exit"] + 1].replace(b"\r\n", b"\n")
        yield f'{path}::{row["name"]}', dict(row, path=path, digest=digest(content))


def _outside_functions(raw, facts):
    """Keep simultaneous changes to constants, imports and type definitions visible."""
    lines = raw.splitlines(keepends=True)
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line))
    ranges = [(fn["start"], fn["exit"] + 1) for fn in facts["functions"]]
    ranges.extend((offsets[start - 1], offsets[end]) for _, start, end, _ in facts["tests"])
    parts, cursor = [], 0
    for start, end in sorted(ranges):
        parts.append(raw[cursor:start])
        cursor = end
    parts.append(raw[cursor:])
    return [line.strip() for line in b"".join(parts).splitlines() if line.strip()]


class CargoProject:
    def __init__(self, root):
        self.root = root.resolve(strict=True)
        self.package, self.files = _snapshot(self.root)
        self._index()

    def check_evidence_dir(self, folder):
        """A report can contain Rust files that would change the next snapshot."""
        folder = folder.resolve()
        for name in self.files:
            if Path(name).name == "Cargo.toml":
                package = (self.root / name).parent
                if any(folder.is_relative_to(package / area) for area in _RUST_AREAS):
                    raise ValueError("store evidence outside Cargo source directories")

    def with_test_sources(self, replacements):
        """Parse a separate candidate snapshot, retaining the original build inputs."""
        existing = {path.casefold() for path in self.files}
        for path in replacements:
            if path in self.files and path.endswith(".rs"):
                continue
            if not re.fullmatch(r"tests/[a-zA-Z_][a-zA-Z0-9_]*\.rs", path):
                raise ValueError("expected an existing Rust source or a conventional integration test")
            target = path.casefold()
            if target == "tests/lib.rs" or target in existing or target[:-3] + "/main.rs" in existing:
                raise ValueError(f"integration test target already in use at {path}")
            existing.add(target)
        candidate = copy(self)
        candidate.files = {**self.files, **replacements}
        candidate._index()
        if ({k: f["digest"] for k, f in self.functions.items()} !=
                {k: f["digest"] for k, f in candidate.functions.items()}):
            raise ValueError("candidate changed a library function")
        return candidate

    def with_function_body(self, key, body):
        """Reparse a temporary implementation experiment, confined to one function body."""
        fn = self.functions[key]
        path = fn["path"]
        raw = self.files[path]
        data = raw[:fn["entry"]] + body + raw[fn["exit"]:]
        candidate = copy(self)
        candidate.files = {**self.files, path: data}
        candidate._index()
        current = candidate.functions.get(key)
        if (not current or current["entry"] != fn["entry"] or current["exit"] != fn["entry"] + len(body)
                or candidate.functions.keys() != self.functions.keys()
                or any(candidate.functions[k]["digest"] != f["digest"]
                       for k, f in self.functions.items() if k != key)):
            raise ValueError("experiment escaped the selected function body")
        return candidate

    def with_state_fields(self, key, family, *, clocks=0, mode=False):
        """Replace only the private fields of a syntax-checked experimental controller."""
        declarations = {"stateless": "", "bool": "active: bool,",
                        "u64": "last_event_us: u64,", "Option<u64>": "last_event_us: Option<u64>,"}
        if family == "hidden":
            declarations[family] = "phase: u8," + ("\n    last_event_us: u64," if clocks else "")
        if family == "timed":
            if type(clocks) is not int or not 0 <= clocks <= 2 or type(mode) is not bool:
                raise ValueError("invalid timed state layout")
            fields = [f"clock_{i + 1}_us: Option<u64>," for i in range(clocks)]
            if mode:
                fields.append("mode: bool,")
            declarations[family] = "\n    ".join(fields)
        path, owner, method = key.split("::")
        raw = self.files[path]
        info = pygrap.state_sites(raw.decode(), owner, method, self.functions[key]["line"])
        if "rewrite" not in info:
            raise ValueError("rebuild pygrap from this checkout for state synthesis")
        scope = info["rewrite"]
        if not scope or family not in declarations:
            raise ValueError("unsupported private state replacement")
        start, end = scope["start"], scope["end"]
        if not (0 < start <= end < len(raw) and raw[start-1:start] == b"{" and raw[end:end+1] == b"}"):
            raise ValueError("invalid private field offsets")
        field = declarations[family]
        block = (f"\n    {field}\n" if field else "").encode()
        if b"\r\n" in raw:
            block = block.replace(b"\n", b"\r\n")
        candidate = copy(self)
        candidate.files = {**self.files, path: raw[:start] + block + raw[end:]}
        candidate._index()
        if candidate.tests.keys() != self.tests.keys() or candidate.functions.keys() != self.functions.keys() or any(
                candidate.functions[k]["digest"] != f["digest"] for k, f in self.functions.items()):
            raise ValueError("state replacement changed a test or method")
        return candidate

    def _index(self):
        self.hashes = {k: digest(v) for k, v in sorted(self.files.items())}
        self.revision = snapshot_digest(self.hashes)
        self.functions, self.tests, self.calls = {}, {}, {}
        self.modules, self.ambiguous = {}, set()
        definitions, pending = defaultdict(list), []
        for module, path in self._modules((), "src/lib.rs"):
            facts = self.modules[path]
            aliases = defaultdict(list)
            for key, target in facts["imports"]:
                aliases[key].append(target)
            for key, row in _functions(self.files[path], path, facts):
                self._insert(self.functions, key, row)
                definitions[module + tuple(row["name"].split("::"))].append(key)
                for parts, line in row["calls"]:
                    pending.append((key, _resolve(module, parts, aliases), line))
            for name, line, end, assertions in facts["tests"]:
                self._test("lib", "::".join((*module, name)), path, line, end, assertions)
        for key, symbol, line in pending:
            candidates = definitions.get(symbol, [])
            if len(candidates) == 1 and key in self.functions and candidates[0] in self.functions:
                self.calls.setdefault((key, candidates[0]), []).append(line)
        for path, raw in sorted(self.files.items()):
            p = PurePosixPath(path)
            if p.parent == PurePosixPath("tests") and p.suffix == ".rs" and p.stem != "lib":
                for name, line, end, assertions in _facts(raw, path)["tests"]:
                    self._test(p.stem, name, path, line, end, assertions)

    def _modules(self, module, path):
        facts = self.modules[path] = _facts(self.files[path], path)
        yield module, path
        for child in sorted(set(facts["modules"])):
            nested = (*module, child)
            prefix = "src/" + "/".join(nested)
            matches = [p for p in (prefix + ".rs", prefix + "/mod.rs") if p in self.files]
            if len(matches) == 1:
                yield from self._modules(nested, matches[0])

    def _insert(self, table, key, value):
        if key in table or key in self.ambiguous:
            table.pop(key, None)
            self.ambiguous.add(key)
        else:
            table[key] = value

    def _test(self, target, name, path, line, end, assertions):
        key = f"{target}::{name}"
        self._insert(self.tests, key, dict(id=key, target=target, name=name, path=path, line=line, end_line=end,
                                          assertions=[list(pos) for pos in assertions]))

    def at(self, locations):
        changes = {}
        for location in locations:
            path, _, line = location.replace("\\", "/").rpartition(":")
            if not line.isdecimal():
                raise ValueError("expected a project-relative source path and line")
            matches = [key for key, fn in self.functions.items()
                       if fn["path"] == path and fn["line"] <= int(line) <= fn["end_line"]]
            if len(matches) != 1:
                raise ValueError(f"expected one supported function at {location}")
            changes[matches[0]] = "selected"
        return dict(locations=locations, functions=changes, gaps=[])

    def _git(self, *args):
        result = subprocess.run(["git", "--no-optional-locks", *args], cwd=self.root, timeout=30,
                                stdin=subprocess.DEVNULL, capture_output=True)
        if result.returncode:
            raise ValueError(result.stderr.decode("utf-8", "replace")[:500])
        return result.stdout

    def commit(self, ref):
        return self._git("rev-parse", "--verify", "--end-of-options", ref + "^{commit}").decode().strip()

    def committed_source(self, commit, path):
        if path not in self.files or not path.endswith(".rs"):
            raise ValueError("unknown source file in Git reference")
        prefix = self._git("rev-parse", "--show-prefix").decode().strip()
        return self._git("cat-file", "blob", f"{commit}:{prefix}{path}")

    def since(self, ref, files=()):
        """Compare committed and working function bodies, including untracked modules."""
        git = self._git
        commit = self.commit(ref)
        prefix = git("rev-parse", "--show-prefix").decode().strip()
        old = {p.decode() for p in git("ls-tree", "-r", "-z", "--name-only", commit, "--", "src").split(b"\0")
               if p.endswith(b".rs")}
        current = {p for p in self.files if p.startswith("src/") and p.endswith(".rs")}
        requested = {name.replace("\\", "/") for name in files}
        if requested - (old | current):
            raise ValueError("unknown source file in Git comparison")
        changes, gaps = {}, []
        for path in sorted(requested or old | current):
            before = git("cat-file", "blob", f"{commit}:{prefix}{path}") if path in old else b""
            after = self.files.get(path, b"")
            if before.replace(b"\r\n", b"\n") == after.replace(b"\r\n", b"\n"):
                continue
            if path not in self.modules:
                gaps.append(f"{path} removed or outside the library module tree")
                continue
            old_facts = _facts(before, path)
            previous = dict(_functions(before, path, old_facts))
            present = {k: v for k, v in self.functions.items() if v["path"] == path}
            for key in previous.keys() - present.keys():
                gaps.append(f"{key} removed, renamed or ambiguous")
            for key, fn in present.items():
                if key not in previous:
                    changes[key] = "added"
                elif previous[key]["digest"] != fn["digest"]:
                    changes[key] = "modified"
            if _outside_functions(before, old_facts) != _outside_functions(after, self.modules[path]):
                gaps.append(f"{path} changed outside supported functions")
        return dict(base=commit, files=sorted(requested), functions=changes, gaps=sorted(gaps))
