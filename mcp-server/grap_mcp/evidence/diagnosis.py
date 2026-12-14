"""Replay a retained-state failure and challenge one reset at a time in fresh builds."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .cargo_laws import SOURCE, compile_laws, rust_source, write_suite
from .cargo_project import digest, source_patch
from .cargo_runner import pair_state, run_original
from .distinguish import distinguish, record_questions
from .impact_campaign import save
from .law_verdict import outcome
from .state_machine import rust_body
from .state_reduction import _compare
from .state_trace import instrument, intervene, proposals, sites, trace


_PROBE = "tests/grap_diagnosis.rs"
_FOCUS = "grap_diagnosis::reproduce"
_CONTROL = "grap_diagnosis::contrast"


def _histories(law):
    """Select the confirmed prefix and the passing attempt with the closest suffix."""
    witness = law["witness"]
    reduced = law.get("reduction")
    if reduced:
        if not reduced["confirmed"]:
            raise ValueError("the reduced failure was not confirmed")
        steps = reduced["steps"]
    else:
        steps = witness["inputs"]["steps"][:witness["failure"]["step"]]
    histories = {_FOCUS: dict(steps=steps)}

    def score(case):
        shared = 0
        for a, b in zip(reversed(steps), reversed(case["steps"])):
            if (a["event"], a["after_us"]) != (b["event"], b["after_us"]):
                break
            shared += 1
        return shared, -abs(len(steps) - len(case["steps"]))

    if reduced:
        passing = [a["inputs"] for a in reduced["attempts"] if a["state"] == "passed"]
        if passing:
            histories[_CONTROL] = max(passing, key=score)
    return histories


def _judge(pairs, histories, failure, laws):
    """An arbitrary panic, changed failure or missed test never counts as a correction."""
    focus = _compare(pairs[_FOCUS], histories[_FOCUS], failure)
    if focus["state"] == "matched":
        return dict(state="ineffective")
    if focus["state"] != "passed":
        return dict(state="incomplete", reason="The focused test did not pass or repeat the original failure.")
    refutations = []
    for name, pair in pairs.items():
        if pair["state"] == "passed":
            continue
        if name in laws or name in histories:
            law = dict(laws[name]) if name in laws else dict(kind="state_machine", cases=[histories[name]])
            if outcome(law, pair) != "counterexample":
                return dict(state="incomplete", reason=f"Unstable or unexpected failure in {name}.")
            refutations.append(dict(test=name, **law["witness"]))
        else:
            a, b = pair["trials"]
            if (a["state"] != "assertion" or a["hits"] or b["hits"] or len(a["message"]) >= 300
                    or any(a[k] != b[k] for k in ("state", "line", "column", "message"))):
                return dict(state="incomplete", reason=f"Earlier test {name} has no stable observation.")
            refutations.append(dict(test=name, observed=a["message"], line=a["line"]))
    if refutations:
        return dict(state="replay_only", refutations=refutations)
    return dict(state="passed")


def _difference(before, after, plan):
    """Locate the first measured divergence, never infer an internal state from an output."""
    if len(before) != len(after):
        raise ValueError("the replays have different lengths")
    for original, corrected in zip(before, after):
        if original["before"] != corrected["before"]:
            raise ValueError("state differed before the intervention")
        if original["after"] != corrected["after"]:
            field = plan["field"]
            expected = {**original["after"], field: plan["initial"]}
            if (original["event"] != plan["event"] or original["step"] != plan["step"]
                    or corrected["after"] != expected):
                raise ValueError("first difference cannot be attributed to the proposed reset")
            return original["step"]
    raise ValueError("the proposed reset did not change any observed state")


@dataclass(frozen=True)
class CheckedSuite:
    """Keep the same tests, lock and paired evidence for independent source experiments."""

    evidence: Path
    timeout: float
    lock: str
    checks: list[str]
    laws: dict
    source: bytes

    def run(self, project, names, folder, record, *, observe=False):
        """Keep the original paired runner, build integrity checks and per-test transcripts."""
        tests = {name: dict(project.tests[name], show_output=observe) for name in names}
        folder.mkdir(parents=True)
        report = run_original(project, tests, folder, self.timeout)
        path = folder / "report.json"
        save(path, dict(report, revision=project.revision, inputs=project.hashes))
        record.update(report=path.relative_to(self.evidence).as_posix(), sha256=digest(path.read_bytes()))
        if "blocked" in report:
            raise ValueError(report["blocked"])
        if report["lock_sha256"] != self.lock:
            raise ValueError("Cargo.lock changed during diagnosis")
        pairs = report["original"]
        if pairs.keys() != tests.keys():
            raise ValueError("diagnostic build did not execute every requested test")
        for pair in pairs.values():
            runs = pair["trials"]
            if len(runs) != 2 or pair_state(runs, "") != pair["state"]:
                raise ValueError("invalid paired diagnostic results")
            for t in runs:
                if "log" not in t or digest((folder / t["log"]).read_bytes()) != t["sha256"]:
                    raise ValueError("missing or changed diagnostic log")
        return pairs


class _Suite(CheckedSuite):
    def observe(self, project, layout, histories, folder, record, failure=None):
        observed = instrument(project, layout)
        pairs = self.run(observed, histories, folder, record, observe=True)
        traces = {}
        for name, case in histories.items():
            pair = pairs[name]
            outputs = [s["expect"] for s in case["steps"]]
            if name == _FOCUS and failure:
                if _compare(pair, case, failure)["state"] != "matched":
                    raise ValueError("the instrumented library did not reproduce the same failure")
                outputs[-1] = failure["actual"]
            elif pair["state"] != "passed":
                raise ValueError(f"{name} did not pass twice with instrumentation")
            a, b = [trace((folder / t["log"]).read_bytes(), layout, case["steps"], outputs) for t in pair["trials"]]
            if a != b:
                raise ValueError("the two executions disagree about the state history")
            traces[name] = a
        record["rows"] = traces[_FOCUS]
        record["logs"] = [(folder / t["log"]).relative_to(self.evidence).as_posix() for t in pairs[_FOCUS]["trials"]]
        if _CONTROL in traces:
            record["contrast"] = traces[_CONTROL]

    def _try_reset(self, project, layout, law, histories, folder, original, plan):
        plain, plan["after"] = intervene(project, layout, plan)
        path = layout["path"]
        plan["source_sha256"] = plain.hashes[path]
        runs = plan["suite"] = {}
        pairs = self.run(plain, [*histories, *self.checks], folder, runs)
        verdict = _judge(pairs, histories, law["witness"]["failure"], self.laws)
        if verdict["state"] != "passed":
            plan.update(verdict)
            return
        corrected = plan["correction"] = {}
        self.observe(plain, sites(plain, law), {_FOCUS: histories[_FOCUS]}, folder / "trace", corrected)
        plan["first_difference"] = _difference(original, corrected["rows"], plan)
        patch = source_patch(project, {path: plain.files[path]})
        dest = folder / "verified.patch"
        dest.write_bytes(patch)
        plan.update(state="verified", patch=dest.relative_to(self.evidence).as_posix(), patch_sha256=digest(patch))

    def investigate(self, project, law, layout, key, result):
        work = self.evidence / "diagnosis" / key
        histories = _histories(law)
        bodies = [(name.split("::")[1], rust_body(law["driver"], [case])) for name, case in histories.items()]
        focus = rust_source(project.package, bodies)
        base = project.with_test_sources({SOURCE: self.source, _PROBE: focus})
        if not (set(self.checks) | histories.keys()) <= base.tests.keys():
            raise ValueError("some diagnostic checks could not be resolved")
        write_suite(work, project, self.laws, self.source)
        (work / _PROBE).write_bytes(focus)
        result.update(cases=sum(len(item["cases"]) for item in self.laws.values()), checks=self.checks,
                      source=(work / SOURCE).relative_to(self.evidence).as_posix(), source_sha256=digest(self.source),
                      focus=(work / _PROBE).relative_to(self.evidence).as_posix(), focus_sha256=digest(focus))
        original = result["baseline"] = {}
        self.observe(base, layout, histories, work / "baseline", original, law["witness"]["failure"])
        result["arms"] = {r["event"]: layout["arms"][r["event"]]["body"] for r in original["rows"]}
        choices = proposals(layout, original["rows"])
        plans = result["candidates"] = choices[:result["limit"]]
        result["available"] = len(choices)
        for n, plan in enumerate(plans, 1):
            try:
                self._try_reset(base, layout, law, histories, work / f"candidate-{n}", original["rows"], plan)
            except ValueError as exc:
                plan.update(state="incomplete", reason=str(exc))
        # Preserve the static order (empty arm first, then earliest event) inside a verdict.
        order = ("verified", "replay_only", "ineffective", "incomplete")
        plans.sort(key=lambda plan: order.index(plan["state"]))
        for rank, plan in enumerate(plans, 1):
            plan["rank"] = rank
        verified = sum(p["state"] == "verified" for p in plans)
        incomplete = any(p["state"] == "incomplete" for p in plans)
        state = "incomplete" if incomplete else "unresolved"
        result.update(state="verified" if verified else state, verified=verified)
        if "comparison" in result:
            distinguish(self, base, law, layout, histories[_FOCUS]["steps"], result, work,
                        generalize_limit=result["comparison"].get("generalize_limit"))


def diagnose(project, links, rules, result, checks, evidence, timeout, lock, limit, *,
             probe_limit=None, generalize_limit=None):
    """Additional evidence only. Never change the verdict on the unmodified program."""
    suite = None
    for key, law in result["laws"].items():
        if law["kind"] != "state_machine" or law["state"] == "passed":
            continue
        data = law["diagnosis"] = {}
        if result["state"] not in ("counterexample", "preview"):
            data.update(state="incomplete", reason="Original verification or reduction incomplete.")
            continue
        try:
            layout = sites(project, law)
            if _PROBE in project.files:
                raise ValueError(f"{_PROBE} already exists")
        except ValueError as exc:
            data.update(state="unsupported", reason=str(exc))
            continue
        data.update(state="planned", path=layout["path"], fields=layout["fields"],
                    original_sha256=project.hashes[layout["path"]], limit=limit)
        if probe_limit:
            data["comparison"] = dict(state="planned", limit=probe_limit)
            if generalize_limit:
                data["comparison"]["generalize_limit"] = generalize_limit
        if result["state"] == "preview":
            continue
        try:
            if suite is None:
                # A focused replay is a valid reproducer, never a sufficient acceptance suite.
                full, ref, source = compile_laws(project, links, rules, expand_replays=True)
                if ref != result["rules"]:
                    raise ValueError("law definitions changed during diagnosis")
                suite = _Suite(evidence, timeout, lock, checks, {v["test"]: v for v in full.values()}, source)
            suite.investigate(project, law, layout, key, data)
        except ValueError as exc:
            data.update(state="incomplete", reason=str(exc))
            data.pop("comparison", None)


def record_diagnosis(graph, parent, data):
    """Link the failing history to observed changes, source references and experiments."""
    if not data or not data.get("candidates"):
        return
    rows = data["baseline"]["rows"]
    for plan in data["candidates"]:
        node = plan["node"] = graph.add_node(f'{plan["event"]} / {plan["field"]}', "ResetCandidate")
        meta = dict(role="tested_reset", rank=plan["rank"], state=plan["state"], line=plan["line"],
                    path=data["path"], retained=plan["retained"], initial=plan["initial"])
        if plan["state"] == "verified":
            meta.update(step=plan["first_difference"], patch_sha256=plan["patch_sha256"])
        graph.add_edge(parent, node, 1.0, meta)
        for role, row, refs in (("last_change", rows[plan["writer"] - 1], plan["writes"]),
                                ("referenced_at_failure", rows[-1], plan["reads"])):
            for site in refs or [dict(line=row["line"])]:
                ref = graph.add_node(f'{data["path"]}:{site["line"]}', "SourceStatement")
                graph.add_edge(node, ref, 1.0, dict(role=role, event=row["event"], step=row["step"], **site))
    record_questions(graph, parent, data)
