"""Propose smaller controllers from declared laws. Earn every patch on fresh Rust builds."""

from __future__ import annotations

from collections import defaultdict

from . import state_inference, state_rust
from .cargo_laws import SOURCE, TARGET, compile_laws, rust_source, write_suite
from .cargo_project import digest, source_patch
from .diagnosis import CheckedSuite
from .distinguish import alternatives, observe_candidates
from .state_machine import rust_body


_FOCUS = "tests/grap_witness.rs"


def _prepare(suite, project, result, folder, data):
    """Expand all replays and additionally exercise the confirmed failures in separate processes."""
    bodies = []
    for key, law in result["laws"].items():
        if "witness" not in law or law["kind"] != "state_machine":
            continue
        if reduced := law.get("reduction"):
            if not reduced["confirmed"]:
                raise ValueError(f"unconfirmed replay for {key}")
            steps = reduced["steps"]
        else:
            example = law["witness"]
            steps = example["inputs"]["steps"][:example["failure"]["step"]]
        bodies.append((f"replay_{key}", rust_body(law["driver"], [dict(steps=steps)])))
    tests = {SOURCE: suite.source}
    if bodies:
        if _FOCUS in project.files:
            raise ValueError(f"{_FOCUS} already exists")
        tests[_FOCUS] = rust_source(project.package, bodies)
    base = project.with_test_sources(tests)
    names = [*(f"grap_witness::{name}" for name, _ in bodies), *suite.checks]
    if not set(names) <= base.tests.keys():
        raise ValueError("unresolved synthesis tests")
    write_suite(folder, project, suite.laws, suite.source)
    if bodies:
        (folder / _FOCUS).write_bytes(tests[_FOCUS])
    data.update(checks=names, cases=sum(len(law["cases"]) for law in suite.laws.values()),
                sources={(folder / path).relative_to(suite.evidence).as_posix(): digest(raw)
                         for path, raw in tests.items()})
    return base


def _verify(suite, base, data, layout, plan, folder):
    path = data["path"]
    candidate = state_rust.implement(base, data["function"], layout, plan)
    plan["source_sha256"] = candidate.hashes[path]
    run = plan["suite"] = {}
    pairs = suite.run(candidate, data["checks"], folder, run)
    plan["tests"] = []
    for name, pair in pairs.items():
        a, b = pair["trials"]
        state = "incomplete"
        if not a["hits"] and not b["hits"]:
            if pair["state"] == "passed":
                state = "passed"
            elif (a["state"] == b["state"] == "assertion" and len(a["message"]) < 300
                  and all(a[k] == b[k] for k in ("line", "column", "message"))):
                state = "failed"
        logs = [(folder / r["log"]).relative_to(suite.evidence).as_posix() for r in (a, b)]
        plan["tests"].append(dict(name=name, state=state, logs=logs,
                                  test_sha256=candidate.hashes[candidate.tests[name]["path"]]))
    failed = [t for t in plan["tests"] if t["state"] != "passed"]
    if failed:
        plan.update(state="incomplete" if any(t["state"] == "incomplete" for t in failed) else "refuted",
                    reason="Checks did not pass twice. " + ", ".join(t["name"] for t in failed))
        return
    patch = source_patch(base, {path: candidate.files[path]})
    if not patch:
        raise ValueError("the candidate does not change this source")
    dest = folder / "verified.patch"
    dest.write_bytes(patch)
    source = folder / "implementation.rs"
    source.write_bytes(candidate.files[path])
    plan.update(state="verified", source=source.relative_to(suite.evidence).as_posix(),
                patch=dest.relative_to(suite.evidence).as_posix(), patch_sha256=digest(patch))


def _compare(suite, project, laws, data, layout, plans, folder):
    probe = state_inference.separate(laws, plans)
    if not probe:
        data["comparison"] = dict(state="unresolved")
        return
    trial = data["comparison"] = dict(state="incomplete", probes=[probe])
    try:
        observe_candidates(suite, project, laws[0], data["path"], [], plans, folder, trial,
                           lambda base, plan: state_rust.implement(base, data["function"], layout, plan))
        if [r.get("actual") for r in probe["responses"]] != probe["predicted"]:
            raise ValueError("the Rust observations did not confirm the predicted difference")
        word = " -> ".join(f'{r["event"]}@{r["us"]}' for r in [*probe["history"], probe])
        prompt = f"Starting from a fresh controller, is {word} (us) permitted? What outputs are required?"
        trial["question"] = alternatives(suite, project, laws[0], probe["history"], probe, folder, prompt)
        trial["state"] = "distinguished"
    except ValueError as exc:
        trial["reason"] = str(exc)


def synthesize(project, links, rules, result, checks, evidence, timeout, lock, limit, compare):
    """Infer once per method across all its library laws. Never adopt an exploratory answer."""
    groups = defaultdict(list)
    for key, law in result["laws"].items():
        if law["kind"] == "state_machine":
            groups[law["function"], law["model"]["driver"]].append(key)
    reports = result["synthesis"] = []
    suite = None
    for (function, driver), keys in sorted(groups.items()):
        data = dict(function=function, laws=keys, limit=limit, candidates=[])
        reports.append(data)
        if driver != "library":
            data.update(state="unsupported", reason="state synthesis requires the library driver")
            continue
        if result["state"] == "incomplete":
            data.update(state="incomplete", reason="original verification incomplete")
            continue
        try:
            if suite is None:
                full, ref, source = compile_laws(project, links, rules, expand_replays=True)
                if ref != result["rules"]:
                    raise ValueError("law definitions changed during synthesis")
                suite = CheckedSuite(evidence, timeout, lock, checks, full, source)
            laws = [suite.laws[k] for k in keys]
            events = {r["event"] for law in laws for r in law["model"]["transitions"]}
            try:
                layout = state_rust.inspect(project, function, events)
            except ValueError as exc:
                data.update(state="unsupported", reason=str(exc))
                continue
            path = project.functions[function]["path"]
            data.update(path=path, original_sha256=project.hashes[path], fields=layout["fields"],
                        histories=sum(len(law["cases"]) for law in laws))
            data.update(state_inference.infer(laws, limit))
            if not data["candidates"] or result["state"] == "preview":
                continue
            folder = evidence / "synthesis" / keys[0]
            base = _prepare(suite, project, result, folder, data)
            for plan in data["candidates"]:
                try:
                    _verify(suite, base, data, layout, plan, folder / f'candidate-{plan["rank"]}')
                except ValueError as exc:
                    plan.update(state="incomplete", reason=str(exc))
            verified = [p for p in data["candidates"] if p["state"] == "verified"]
            incomplete = any(p["state"] == "incomplete" for p in data["candidates"])
            data.update(verified=len(verified), state="verified" if verified else "incomplete" if incomplete else "refuted")
            if compare and len(verified) > 1:
                _compare(suite, project, laws, data, layout, verified, folder / "comparison")
        except ValueError as exc:
            data.update(state="incomplete", reason=str(exc))


def record_synthesis(graph, result, tests):
    additional = {}
    for data in result.get("synthesis", []):
        for plan in data["candidates"]:
            label = f'{data["function"]} / {plan["family"]} / {plan["rank"]}'
            node = plan["node"] = graph.add_node(label, "StateCandidate")
            for key in data["laws"]:
                graph.add_edge(result["laws"][key]["node"], node, 1.0,
                               dict(role="synthesized", state=plan["state"], family=plan["family"],
                                    rank=plan["rank"], prefixes=data["prefixes"]))
            for case in plan.get("tests", []):
                name = case["name"]
                # Expanded replays retain the Rust test name but have a different body.
                expanded = name.startswith(TARGET + "::") and case["test_sha256"] != result["source_sha256"]
                target = None if expanded else tests.get(name)
                if target is None:
                    key = (name, case["test_sha256"])
                    if key not in additional:
                        label = f"{name} (expanded)" if expanded else name
                        additional[key] = graph.add_node(label, "TestDefinition")
                    target = additional[key]
                graph.add_edge(node, target, 1.0, dict(role="checked_by", state=case["state"],
                                                      source_sha256=plan["source_sha256"],
                                                      test_sha256=case["test_sha256"],
                                                      log=case["logs"][0], repeat=case["logs"][1]))
        comparison = data.get("comparison", {})
        if comparison.get("state") == "distinguished":
            probe = comparison["probes"][0]
            label = " -> ".join(f'{r["event"]}@{r["us"]}' for r in [*probe["history"], probe])
            question = probe["node"] = graph.add_node(label, "RequirementQuestion")
            for row in probe["responses"]:
                target = data["candidates"][row["rank"] - 1]["node"]
                graph.add_edge(question, target, 1.0, dict(role="observed_on", actual=row["actual"],
                                                           log=row["logs"][0], repeat=row["logs"][1]))
