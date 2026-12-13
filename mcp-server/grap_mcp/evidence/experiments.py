"""Build experiments from local Rust source, then run only on explicit request."""

from __future__ import annotations

from contextlib import contextmanager
from hashlib import sha256
from itertools import islice
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

from .instrumentation import probe_plan
from .replay import _document, _fields, load_rules, review_temporal
from .rust_probes import instrument_rust, locate
from .search import Search
from .stimuli import Silence, Switches
from .temporal_review import render_temporal


def _digest(data):
    return sha256(data).hexdigest()


def _capture(path, rules, revision):
    report = review_temporal(rules, local_revision=revision, events=path)
    raw = path.read_bytes()
    if _digest(raw) != report["event_source"]["sha256"]:
        raise ValueError("capture changed during replay")
    return report, json.loads(raw.decode("utf-8-sig"))["streams"]


def _signature(kind, witness):
    # Avoid volatile timestamps and worker IDs when comparing independent executions.
    parts = [kind, witness.get("phase")]
    events = witness["events"]
    if kind == "silence" and witness.get("phase") != "disarmed":
        parts.append(witness["elapsed_us"] - witness["bound_us"])
    elif kind == "fifo":
        parts.extend((e["event"], e["item"]) for e in events if e["event"] in ("put", "take"))
    elif kind == "deadline":
        # A missing response and a late response are different defects.
        parts.extend((e["event"], e["id"]) for e in events)
    elif kind == "sleep":
        parts.extend((events[0]["task"], events[0]["duration_us"]))
    elif kind == "pool":
        parts.extend((events[-1]["task"], events[-1]["ok"], witness["capacity"]))
    elif kind == "overflow":
        parts.append(events[0]["result"])
    elif kind in {"ownership", "after_yield"}:
        parts.extend((e["event"], e["task"]) for e in events if e["event"] in ("run", "yield"))
    return json.dumps(parts, separators=(",", ":"), ensure_ascii=False)


# Preserve the trigger on a regression run. Ignore measured outcomes and
# runtime worker IDs, which may legitimately change after a correction.
_INPUTS = {
    "silence": {"arm": ("us",), "heartbeat": ("us",), "warning": ("us",), "disarm": ("us",)},
    "fifo": {"put": ("item",)},
    "ownership": {"bind": ("task", "owner"), "run": ("task",)},
    "after_yield": {"bind": ("task", "owner"), "run": ("task",), "yield": ("task",)},
    "deadline": {"request": ("id",)},
    "sleep": {"sleep": ("task", "duration_us")},
    "pool": {"open": ("capacity",), "acquire": ("task",), "release": ("task",)},
    "overflow": {"spawn": ("local_full", "global_full")},
    "progress": {"sleep": ("task",)},
}


def _trigger(kind, events):
    fields = _INPUTS[kind]
    values = [[e["event"], *(e[key] for key in fields[e["event"]])] for e in events if e["event"] in fields]
    if kind in {"after_yield", "ownership", "progress"}:
        values.sort()
    return _digest(json.dumps(values, separators=(",", ":")).encode())


def _checks(report):
    return {c["id"]: c for row in report["temporal"] for c in row["checks"]}


def _assessment(check, events, expected):
    state = check["state"]
    stream, = check["streams"]
    if "reason" in stream:
        return dict(state=state, finding=stream["reason"])
    witness = stream["witnesses"][0]
    result = dict(state=state, finding=witness["message"], trigger=_trigger(check["kind"], events))
    if state == "violated":
        result["signature"] = _signature(check["kind"], witness)
    elif expected and result["trigger"] != expected:
        result.update(state="inconclusive", changed=True, finding="The recorded input conditions changed on this revision.")
    return result


def _load_suite(path, rules):
    doc, source = _document(path, "profile_sha256 source_sha256 check drive tests")
    if doc["project"] != rules["project"] or doc["profile_sha256"] != rules["source"]["sha256"]:
        raise ValueError("regression suite requires the original project and profile hash")
    if not isinstance(doc["source_sha256"], str) or not re.fullmatch("[0-9a-f]{64}", doc["source_sha256"]):
        raise ValueError("invalid original source hash")
    if type(doc["drive"]) is not bool or not isinstance(doc["tests"], list) or not doc["tests"]:
        raise ValueError("expected a non-empty regression suite")
    if doc["drive"] and not doc["check"]:
        raise ValueError("driven regression needs a specific check")
    return doc, source


def _targets(tests, space, checks):
    targets = {}
    for test in tests:
        _fields(test, "check args trigger")
        args, key, trigger = test["args"], test["check"], test["trigger"]
        if (not isinstance(key, str) or key not in checks or not isinstance(args, list)
                or not all(isinstance(s, str) for s in args) or not space.accepts(tuple(args))
                or not isinstance(trigger, str) or not re.fullmatch("[0-9a-f]{64}", trigger)):
            raise ValueError("regression input is outside the current source or check domain")
        identity = tuple(args), key
        if identity in targets:
            raise ValueError("duplicate regression input for one check")
        targets[identity] = trigger
    return targets


class Experiment:
    def __init__(self, source, profile, templates, *, drive=None, check=None, events=None, regress=None):
        if source.suffix.lower() != ".rs":
            raise ValueError("exploration requires a local Rust binary source file")
        if sum(option is not None for option in (drive, check, regress)) > 1 or (regress and events):
            raise ValueError("use one of --drive, --check or --regress. Omit --events with --regress")
        raw = source.read_bytes()
        self.revision = _digest(raw)
        rules = load_rules(profile, archive=False)
        self.suite = None
        self.prior = None
        previous = []
        if regress:
            self.suite, self.prior = _load_suite(regress, rules)
            check = self.suite["check"]
            drive = check if self.suite["drive"] else None
        elif events:
            report, previous = _capture(events, rules, self.revision)
            self.prior = dict(report["event_source"], states={k: v["state"] for k, v in _checks(report).items()})
        self.key = drive if drive is not None else check
        if self.key is not None:
            if not isinstance(self.key, str) or self.key not in rules["checks"]:
                raise ValueError(f"unknown check {self.key}")
            rules = dict(rules, checks={self.key: rules["checks"][self.key]})
        self.rules = rules
        sites = locate(raw)
        self.space = Silence(rules["checks"][drive], sites, previous) if drive else Switches(sites)
        self.targets = _targets(self.suite["tests"], self.space, rules["checks"]) if regress else {}
        template = (templates / "probe_runtime.rs").read_text("utf-8")
        self.binary = RustProgram(source.name, raw, sites, rules, template, self.space)
        self.plan, self.program = self.binary.plan, self.binary.program

    def describe(self, budget):
        if self.suite:
            seeds = [list(a) for a in dict.fromkeys(k[0] for k in self.targets)]
        else:
            seeds = list(islice(self.space.candidates(), budget))
        return dict(self.plan, domain=self.space.describe(), seeds=seeds, budget=budget, prior=self.prior,
                    regression_of=self.suite["source_sha256"] if self.suite else None,
                    instrumented_sha256=_digest(self.program))

    def regressions(self, summary):
        tests = []
        for example in summary["counterexamples"]:
            if example["status"] != "confirmed":
                continue
            check = example["check"]
            trial = summary["trials"][example["case"] - 1]
            tests.append(dict(check=check, args=example["args"], trigger=trial["checks"][check]["trigger"]))
        if tests:
            return dict(version=1, project=self.rules["project"], source_sha256=self.revision,
                        profile_sha256=self.rules["source"]["sha256"], check=self.key,
                        drive=isinstance(self.space, Silence), tests=tests)
        return None

    def execute(self, out, budget, timeout):
        with self.binary.runner(out, timeout, self.targets) as execute:
            prior_states = (self.prior or {}).get("states", {})
            focus = {k for k, v in prior_states.items() if v != "observed"}
            search = Search(self.space, execute, budget, focus)
            result = search.regress(self.suite["tests"]) if self.suite else search.explore()
            if isinstance(self.space, Silence):
                result["coverage"] = self.space.coverage(result["trials"])
            return result


class RustProgram:
    """Bind the same instrumentation and replay contract to each source revision."""

    def __init__(self, name, raw, sites, rules, template, space=None, *, reach=None):
        self.revision = _digest(raw)
        self.rules = rules
        self.space = space
        self.track_reach = reach is not None
        self.plan = probe_plan(review_temporal(rules, local_revision=self.revision))
        outputs = instrument_rust(self.plan, raw, name, template, sites=sites,
                                  driver=space.driver if space else "", reach=reach)
        errors = [f'{c["id"]} {issue}' for c in self.plan["checks"] for issue in c["issues"]]
        if errors or not outputs:
            raise ValueError("cannot instrument selected checks. " + " ".join(errors))
        self.program = outputs["instrumented.rs"]

    @contextmanager
    def runner(self, out, timeout, targets=None):
        """Compile once in a temporary directory. Each input gets a fresh process and trace."""
        targets = targets or {}
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source, exe = root / "instrumented.rs", root / "trial.exe"
            source.write_bytes(self.program)
            compilation = subprocess.run(["rustc", "--edition=2021", source, "-o", exe], cwd=root,
                                         stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
            if compilation.returncode:
                raise ValueError("Rust build failed. " + compilation.stderr.decode("utf-8", "replace")[:2000])

            def execute(number, args, purpose):
                name = f"case-{number:04d}"
                trial = dict(id=number, args=list(args), purpose=purpose)
                work = root / name
                work.mkdir()
                capture = work / "events.json"
                try:
                    result = subprocess.run([exe, *args], cwd=work, stdin=subprocess.DEVNULL,
                                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                            env=dict(os.environ, GRAP_TRACE=str(capture)), timeout=timeout)
                    if result.returncode:
                        raise ValueError(f"program exited with status {result.returncode}")
                    if not capture.is_file() or capture.is_symlink():
                        raise ValueError("no regular capture file")
                    if self.track_reach:
                        hit = capture.with_suffix(".hit")
                        if not hit.is_file() or hit.is_symlink() or hit.stat().st_size != 1:
                            raise ValueError("missing mutation marker")
                        marker = hit.read_bytes()
                        if marker not in (b"\x00", b"\x01"):
                            raise ValueError("invalid mutation marker")
                        trial["reached"] = marker == b"\x01"
                    dest = out / (name + ".json")
                    with dest.open("xb") as file:
                        file.write(capture.read_bytes())
                    report, streams = _capture(dest, self.rules, self.revision)
                    recorded = {s["check"]: s["events"] for s in streams}
                    if len(recorded) != len(streams) or set(recorded) != set(self.rules["checks"]):
                        raise ValueError("need exactly one stream per selected check")
                    checks = {k: _assessment(c, recorded[k], targets.get((args, k)))
                              for k, c in _checks(report).items()}
                    if args and isinstance(self.space, Silence):
                        trial["samples"] = self.space.check_capture(args, streams)
                except (ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as exc:
                    error = "program timed out" if isinstance(exc, subprocess.TimeoutExpired) else str(exc)
                    return dict(trial, checks={k: dict(state="error", finding=error) for k in self.rules["checks"]})
                with (out / (name + ".html")).open("x", encoding="utf-8") as file:
                    file.write("\n".join(render_temporal(report)))
                return dict(trial, checks=checks, capture=dest.name, sha256=report["event_source"]["sha256"])

            yield execute
