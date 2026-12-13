"""Measure one requirement against single edits to a trusted local Rust binary."""

from __future__ import annotations

from collections import Counter
import json
import subprocess

from .experiments import RustProgram, _digest, _load_suite, _targets
from .replay import load_rules
from .rust_probes import locate
from .stimuli import Silence, Switches


_TIMING = {
    "arm": {"skip_write", "invert_guard"},
    "heartbeat": {"skip_write", "invert_guard"},
    "disarm": {"skip_write", "invert_guard"},
    "warning": {"boundary", "invert_guard"},
}


def _edits(raw, sites, check):
    """Only change the methods or the local deque actually bound to this check."""
    requirement = check["requirement"]
    local = any(s["at"] == "successful operation" for s in check["sites"])
    for site in sites:
        if requirement not in site["links"]:
            continue
        queue_ops = {(start, end) for q in site["queues"] if q["valid"]
                     for _, _, start, end in q["operations"]}
        for edit in site.get("mutations", ()):
            event, op = site["event"], edit["operator"]
            left, right = edit["expression"]
            start, end = edit["start"], edit["end"]
            if not site["entry"] <= left <= start < end <= right <= site["exit"]:
                raise ValueError("Rust mutation offsets are outside their function")
            if check["kind"] == "silence":
                if op not in _TIMING.get(event, ()):
                    continue
            elif check["kind"] == "fifo" and op == "queue_end":
                operation = "put" if edit["replacement"].startswith("push") else "take"
                if local:
                    if (left, right) not in queue_ops:
                        continue
                    event = operation
                elif event != operation:
                    continue
            else:
                continue
            before = raw[left:right]
            after = raw[left:start] + edit["replacement"].encode() + raw[end:right]
            if before == after:
                raise ValueError("empty Rust mutation")
            yield dict(operator=op, line=edit["line"], function="::".join(
                filter(None, [site["owner"], site["name"]])), event=event,
                annotation=site["links"][requirement], start=left, end=right,
                before=before.decode(), after=after.decode())


def _apply(raw, edit):
    start, end = edit["start"], edit["end"]
    if raw[start:end] != edit["before"].encode():
        raise ValueError("mutation no longer matches the original source")
    after = edit["after"].encode()
    return raw[:start] + after + raw[end:], (start, start + len(after))


def compare(pair, key, reference=None):
    """Two independent trials must agree. Only a new, reproduced violation is a kill."""
    a, b = pair
    first, second = a["checks"][key], b["checks"][key]

    def outcome(state, finding):
        return dict(state=state, finding=finding, trials=pair)

    for result in (first, second):
        if result["state"] not in {"observed", "violated"}:
            return outcome("incomplete", result["finding"])
    if first["state"] != second["state"] or first.get("signature") != second.get("signature"):
        return outcome("incomplete", "The verdict or violation changed on repeat.")
    trigger = first.get("trigger")
    if not trigger or trigger != second.get("trigger"):
        return outcome("incomplete", "The recorded inputs changed on repeat.")
    if reference is None:
        if first["state"] != "observed":
            return outcome("incomplete", "Original source violates the rule. " + first["finding"])
        return dict(outcome("observed", first["finding"]), trigger=trigger)
    if reference != trigger:
        return outcome("incomplete", "The recorded inputs differ from the original run.")
    if type(a.get("reached")) is not bool or a["reached"] is not b.get("reached"):
        return outcome("incomplete", "The expression was not reached consistently.")
    if first["state"] == "violated":
        if not a["reached"] or not first.get("signature"):
            return outcome("incomplete", "Cannot attribute this violation to the edited expression.")
        return outcome("killed", first["finding"])
    if not a["reached"]:
        return outcome("unreached", "Neither run executed this expression.")
    return outcome("survived", "Both runs executed the change and satisfied the check.")


def _verdict(outcomes):
    states = {o["state"] for o in outcomes}
    for state in ("killed", "incomplete", "survived", "unreached"):
        if state in states:
            return state
    return "incomplete"


def _warning_difference(folder, trials, baseline):
    """Find an observed output change that the selected rule left unconstrained."""
    def samples(directory, trial):
        raw = (directory / trial["capture"]).read_bytes()
        if _digest(raw) != trial["sha256"]:
            raise ValueError("recording changed after replay")
        stream, = json.loads(raw)["streams"]
        return [(e["us"], e["active"]) for e in stream["events"] if e["event"] == "warning"]

    before, again = [samples(folder.parent / "baseline", t) for t in baseline]
    after, repeat = [samples(folder, t) for t in trials]
    if before != again or after != repeat:
        raise ValueError("warning output varied between repetitions")
    for (us, old), (time, new) in zip(before, after, strict=True):
        if us != time:
            raise ValueError("warning sample times changed")
        if old != new:
            return dict(us=us, original=old, mutated=new)


def _cover(inputs, mutants):
    """Cover the mutations detected by generated inputs. Prefer shorter histories on ties."""
    detects = {i: {m["id"] for m in mutants if m["outcomes"][i]["state"] == "killed"}
               for i in range(1, len(inputs))}
    remaining = set().union(*detects.values())
    chosen = []
    while remaining:
        index = min(detects, key=lambda i: (-len(remaining & detects[i]), len(inputs[i]), i))
        chosen.append(dict(index=index, detects=sorted(detects[index])))
        remaining -= detects[index]
    return chosen


class Campaign:
    """Compare main alone to main plus generated histories or saved inputs."""

    def __init__(self, source, profile, templates, *, check=None, drive=None, regress=None):
        if source.suffix.lower() != ".rs":
            raise ValueError("mutation testing requires a local Rust binary source file")
        if sum(arg is not None for arg in (check, drive, regress)) != 1:
            raise ValueError("select one of --check, --drive and --regress")
        self.name = source.name
        self.raw = source.read_bytes()
        self.template = (templates / "probe_runtime.rs").read_text("utf-8")
        rules = load_rules(profile, archive=False)
        self.suite = None
        self.targets = {}
        if regress:
            doc, record = _load_suite(regress, rules)
            self.suite = dict(record, source_sha256=doc["source_sha256"])
            check = doc["check"]
            drive = check if doc["drive"] else None
        self.key = key = drive if drive is not None else check
        if not isinstance(key, str) or key not in rules["checks"]:
            raise ValueError("select a single check ID from the profile")
        rule = rules["checks"][key]
        if rule["kind"] not in {"silence", "fifo"}:
            raise ValueError("mutation operators support silence and FIFO checks")
        self.rules = dict(rules, checks={key: rule})
        sites = locate(self.raw, mutations=True)
        self.space = Silence(rule, sites) if drive else None
        self.inputs = [()]
        if regress:
            self.space = self.space or Switches(sites)
            self.targets = _targets(doc["tests"], self.space, self.rules["checks"])
            self.inputs.extend(args for args, _ in self.targets if args)
        elif drive:
            self.inputs.extend(self.space.candidates())
        self.base = RustProgram(self.name, self.raw, sites, self.rules, self.template, self.space)
        self.edits = sorted(_edits(self.raw, sites, self.base.plan["checks"][0]),
                            key=lambda e: (e["start"], e["end"]))
        if not self.edits:
            raise ValueError("no supported mutations in the selected check's linked Rust code")

    def describe(self, limit):
        if limit < 1:
            raise ValueError("the mutant limit must be positive")
        mutants = []
        for i, edit in enumerate(self.edits[:limit], 1):
            raw, _ = _apply(self.raw, edit)
            mutants.append(dict(edit, id=f"M{i:03d}", revision=_digest(raw)))
        return dict(version=1, project=self.rules["project"], source=self.name, revision=self.base.revision,
                    profile=self.rules["source"], check=self.rules["checks"][self.key],
                    template_sha256=_digest(self.template.encode()), suite=self.suite,
                    inputs=[list(args) for args in self.inputs], available=len(self.edits), mutants=mutants,
                    max_executions=2 * len(self.inputs) * (1 + len(mutants)))

    def _run(self, binary, folder, timeout, baseline=None):
        outcomes = []
        folder.mkdir()
        with binary.runner(folder, timeout, self.targets) as run:
            for index, args in enumerate(self.inputs):
                pair = [run(2 * index + 1, args, "test"), run(2 * index + 2, args, "repeat")]
                reference = baseline[index]["trigger"] if baseline is not None else None
                result = compare(pair, self.key, reference)
                if result["state"] == "survived" and self.rules["checks"][self.key]["kind"] == "silence":
                    try:
                        difference = _warning_difference(folder, pair, baseline[index]["trials"])
                    except ValueError as exc:
                        result.update(state="incomplete", finding=str(exc))
                    else:
                        if difference:
                            result.update(difference=difference, finding="Warning changed outside the checked window.")
                outcomes.append(result)
        return outcomes

    def execute(self, out, limit, timeout):
        report = self.describe(limit)
        report.update(exit_code=2, baseline=[], baseline_program_sha256=_digest(self.base.program))
        try:
            baseline = self._run(self.base, out / "baseline", timeout)
        except (ValueError, subprocess.TimeoutExpired) as exc:
            report["blocked"] = str(exc)
            return report
        report["baseline"] = baseline
        if any(o["state"] != "observed" for o in baseline):
            report["blocked"] = "The original source must pass twice on every input before testing mutations."
            return report

        mutants = report["mutants"]
        incomplete = len(mutants) < report["available"]
        for mutant in mutants:
            try:
                raw, reach = _apply(self.raw, mutant)
                binary = RustProgram(self.name, raw, locate(raw), self.rules, self.template, self.space, reach=reach)
                mutant["program_sha256"] = _digest(binary.program)
                outcomes = self._run(binary, out / mutant["id"], timeout, baseline)
            except (ValueError, subprocess.TimeoutExpired) as exc:
                mutant["error"] = str(exc)
                outcomes = [dict(state="incomplete", finding=str(exc), trials=[]) for _ in self.inputs]
            mutant.update(outcomes=outcomes, state=_verdict(outcomes))
            incomplete |= any(o["state"] == "incomplete" for o in outcomes)

        report["main_counts"] = dict(Counter(m["outcomes"][0]["state"] for m in mutants))
        report["counts"] = dict(Counter(m["state"] for m in mutants))
        report["additional"] = [m["id"] for m in mutants if m["state"] == "killed"
                                and m["outcomes"][0]["state"] in {"survived", "unreached"}]
        if not incomplete:
            report["exit_code"] = int(any(m["state"] != "killed" for m in mutants))
            if self.space and not self.suite:
                report["selection"] = _cover(self.inputs, mutants)
        return report

    def regressions(self, report):
        if report.get("selection"):
            tests = [dict(check=self.key, args=report["inputs"][i], trigger=report["baseline"][i]["trigger"])
                     for i in (case["index"] for case in report["selection"])]
            return dict(version=1, project=self.rules["project"], source_sha256=self.base.revision,
                        profile_sha256=self.rules["source"]["sha256"], check=self.key, drive=True, tests=tests)
