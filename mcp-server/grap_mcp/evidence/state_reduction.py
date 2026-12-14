"""Reduce a stateful failure by replaying legal histories against the real library."""

from __future__ import annotations

from .cargo_laws import SOURCE, TARGET, compile_laws, rust_source, write_suite
from .cargo_project import digest
from .cargo_runner import run_original
from .impact_campaign import save
from .law_verdict import outcome
from .state_machine import rust_body, shorter_paths


def _run(project, directory, laws, source, names, timeout):
    candidate = project.with_test_sources({SOURCE: source})
    tests = {name: candidate.tests[name] for name in names}
    write_suite(directory, project, laws, source)
    report = run_original(candidate, tests, directory, timeout)
    save(directory / "report.json", dict(report, revision=candidate.revision, source_sha256=digest(source)))
    return report


def _compare(pair, inputs, target):
    """Match the first violation, including the model state and the actual value."""
    law = dict(kind="state_machine", cases=[inputs])
    state = outcome(law, pair)
    attempt = dict(inputs=inputs, state=state, logs=law.get("logs", []))
    if state == "counterexample":
        example = law["witness"]
        actual = example["failure"]
        matches = (actual["transition"] == target["transition"] and actual["actual"] == target["actual"]
                   and actual["step"] == len(inputs["steps"]))
        attempt.update(state="matched" if matches else "different", observed=example["observed"],
                       line=example["line"], column=example["column"])
    return attempt


def _choose(law, candidates, attempts):
    example = law["witness"]
    size = example["failure"]["step"]
    chosen = dict(steps=example["inputs"]["steps"][:size])
    for attempt in attempts:
        if attempt["state"] == "matched":
            chosen = attempt["inputs"]
            break
    length = len(chosen["steps"])
    needed = sum(len(c["steps"]) < length for c in candidates)
    ruled_out = sum(len(a["inputs"]["steps"]) < length and a["state"] in ("passed", "different")
                    for a in attempts)
    return dict(original=len(example["inputs"]["steps"]), failed_at=size, available=len(candidates),
                attempts=attempts, steps=chosen["steps"], shorter=needed, ruled_out=ruled_out,
                status="shortest" if ruled_out == needed else "bounded", confirmed=False)


def reduce_failures(project, links, result, folder, timeout, limit, lock_sha256):
    """Run shorter candidates in separate libtest processes, then rebuild only the winners."""
    failed = {k: law for k, law in result["laws"].items()
              if law["kind"] == "state_machine" and "witness" in law and "replay" not in law["model"]}
    if not failed:
        return
    work = folder / "evidence" / "reduction"
    candidates, names, bodies = {}, {}, []
    for key, law in failed.items():
        candidates[key] = shorter_paths(law)
        names[key] = []
        for case in candidates[key][:limit]:
            name = f"attempt_{len(bodies) + 1}"
            names[key].append(f"{TARGET}::{name}")
            bodies.append((name, rust_body(law["driver"], [case])))
    reports = {}
    if bodies:
        reports["trials"] = _run(project, work / "trials", failed, rust_source(project.package, bodies),
                                 [n for group in names.values() for n in group], timeout)

    replay = []
    for key, law in failed.items():
        target = law["witness"]["failure"]
        attempts = []
        for name, inputs in zip(names[key], candidates[key]):
            pair = reports["trials"]["original"].get(name)
            attempts.append(dict(_compare(pair, inputs, target), test=name))
        reduction = law["reduction"] = _choose(law, candidates[key], attempts)
        inputs = [dict(event=s["event"], after_us=s["after_us"]) for s in reduction["steps"]]
        rule = dict(law["model"], replay=inputs)
        if "path" in law["driver"]:
            rule["driver_sha256"] = law["driver"]["sha256"]
        replay.append(rule)

    # Recompile from input-only replay data. Recompute every expectation and timestamp.
    confirm = work / "confirmation"
    confirm.mkdir(parents=True)
    rules = dict(version=1, project=project.package, laws=replay)
    save(confirm / "laws.json", rules)
    laws, ref, source = compile_laws(project, links, confirm / "laws.json")
    report = reports["confirmation"] = _run(project, confirm, laws, source, [v["test"] for v in laws.values()], timeout)
    issues = []
    for phase, run in reports.items():
        if "blocked" in run:
            issues.append(run["blocked"])
        elif run["lock_sha256"] != lock_sha256:
            issues.append(f"Cargo.lock changed during reduction ({phase}).")
    valid_builds = not issues
    for key, law in failed.items():
        pair = report["original"].get(law["test"])
        reduction = law["reduction"]
        checked = _compare(pair, laws[key]["cases"][0], law["witness"]["failure"])
        reduction["confirmation"] = checked
        if not valid_builds or checked["state"] != "matched" or checked["inputs"]["steps"] != reduction["steps"]:
            reduction["status"] = "unconfirmed"
            issues.append(f"{key} did not reproduce the same failure in the focused test.")
        else:
            reduction["confirmed"] = True
    result["reduction_reports"] = {name: digest((work / name / "report.json").read_bytes()) for name in reports}
    if issues:
        result.update(state="incomplete", exit_code=2, issues=issues)
        return
    output = folder / "regression"
    write_suite(output, project, laws, source)
    (output / "laws.json").write_bytes((confirm / "laws.json").read_bytes())
    result["regression"] = dict(rules="regression/laws.json", rules_sha256=ref["sha256"],
                                source=f"regression/{SOURCE}", source_sha256=digest(source))
