"""Measure executable laws on the original program and optionally on isolated edits."""

from __future__ import annotations

from collections import defaultdict
import json

import pygrap

from .cargo_impact import ImpactGraph, load_links
from .cargo_laws import SOURCE, TARGET, compile_laws, write_suite
from .cargo_project import digest
from .cargo_runner import run_original
from .diagnosis import diagnose as diagnose_failures, record_diagnosis
from .impact_archive import read_campaign
from .impact_campaign import campaign, save
from .law_verdict import outcome as _outcome
from .state_inference import select as select_grammar
from .state_reduction import reduce_failures
from .state_product import MAX_STATES
from .synthesis import record_synthesis, synthesize as synthesize_states


def _measure(report, generated):
    """Keep distinct callers separate. An empty set of earlier tests is not a measured miss."""
    groups = defaultdict(list)
    for row in report["comparisons"]:
        groups[row["route"], row["edit"]].append(row)
    for (route, edit), rows in sorted(groups.items()):
        prior = [r for r in rows if r["test"] not in generated]
        existing = [r["test"] for r in prior if r["state"] == "detected"]
        detected = [r for r in rows if r["test"] in generated and r["state"] == "detected"]
        if not detected:
            state = "existing" if existing else "missed"
        else:
            state = "shared" if existing else ("additional" if prior else "first")
        mutation = report["edits"][edit - 1]
        yield dict(requirement=rows[0]["requirement"], route=route, chain=report["routes"][route - 1]["chain"],
                   edit=edit, before=mutation["before"], after=mutation["after"], state=state,
                   earlier_tests=len(prior), earlier_detectors=existing,
                   detections=[dict(law=generated[r["test"]], assessment=r["node"],
                                    logs=[t["log"] for t in r["trials"]]) for r in detected])


def _record(result, nodes, folder):
    graph = pygrap.IndexedKnowledgeGraph(str(folder))
    for key, law in result["laws"].items():
        node = law["node"] = graph.add_node(key, "VerificationLaw")
        graph.add_edge(nodes["requirements"][law["requirement"]], node, 1.0,
                       {"role": "law", "state": law["state"], "kind": law["kind"]})
        graph.add_edge(node, nodes["tests"][law["test"]], 1.0, {"role": "generated"})
        if example := law.get("witness"):
            witness = graph.add_node(json.dumps(example["inputs"], sort_keys=True), "Counterexample")
            graph.add_edge(node, witness, 1.0, {"role": "violated_by", "observation": example["observed"],
                                              "line": example["line"]})
            reduced = law.get("reduction")
            parent = witness
            if reduced and reduced["confirmed"]:
                trace = reduced["node"] = graph.add_node(key, "RegressionTrace")
                parent = trace
                graph.add_edge(witness, trace, 1.0, {"role": "reproduced_by", "status": reduced["status"]})
                previous = trace
                for i, event in enumerate(reduced["steps"], 1):
                    step = graph.add_node(event["event"], "EventStep")
                    graph.add_edge(previous, step, 1.0, {"role": "first" if i == 1 else "next",
                                                        "us": str(event["us"]), "state": event["from"],
                                                        "expected": event["expect"]})
                    previous = step
            record_diagnosis(graph, parent, law.get("diagnosis"))
    for row in result["measurements"]:
        for detection in row["detections"]:
            node = result["laws"][detection["law"]]["node"]
            graph.add_edge(node, detection["assessment"], 1.0, {"role": "detects", "coverage": row["state"]})
    record_synthesis(graph, result, nodes["tests"])
    graph.save()


def _status(result, report, generated, checks):
    states = set()
    for law in result["laws"].values():
        law["state"] = _outcome(law, report["original"].get(law["test"]))
        states.add(law["state"])
    prior = sorted(set(checks) - generated.keys())
    result["existing"] = {name: report["original"].get(name, {}).get("state", "unmeasured") for name in prior}
    issues = list(report.get("gaps", []))
    if report.get("blocked") and report.get("failed_phase") != "original":
        issues.append(report["blocked"])
    if "incomplete" in states:
        issues.append("A generated test did not produce two matching observations.")
    for name, status in result["existing"].items():
        if status != "passed":
            issues.append(f"Existing test {name} did not pass twice on the original build.")
    if issues:
        result["issues"] = issues
        return "incomplete", 2
    if "counterexample" in states:
        return "counterexample", 1
    if report.get("exit_code") == 2:
        result["issues"] = ["Incomplete mutation evidence."]
        return "incomplete", 2
    if any(row["state"] == "missed" for row in result["measurements"]):
        return "gaps", 1
    return "passed", 0


def challenge(project, profile, rules, folder, *, run=False, mutate=(), template=None, limit=16, timeout=10,
              shrink_limit=32, diagnose=False, diagnosis_limit=8, distinguish=False, probe_limit=32,
              generalize=False, generalize_limit=128, synthesize=False, synthesis_limit=None,
              prove=False, proof_limit=4096, adequacy=False, adequacy_depth=4, interview=None,
              expanded=False, guarded=False, composed=False, hidden=False):
    """Build a test-only candidate and keep its observations separate from injected edits."""
    if type(shrink_limit) is not int or not 1 <= shrink_limit <= 512:
        raise ValueError("shrink limit must be between 1 and 512")
    if type(diagnosis_limit) is not int or not 1 <= diagnosis_limit <= 32:
        raise ValueError("diagnosis limit must be between 1 and 32")
    if type(probe_limit) is not int or not 1 <= probe_limit <= 128:
        raise ValueError("probe limit must be between 1 and 128")
    if type(generalize_limit) is not int or not 1 <= generalize_limit <= 512:
        raise ValueError("generalization limit must be between 1 and 512")
    if type(adequacy_depth) is not int or not 1 <= adequacy_depth <= 5:
        raise ValueError("adequacy depth must be between 1 and 5")
    if interview is not None:
        # A joint recovery needs the same scoped proofs. Its own selector
        # considers all compatible timings and measures the next question.
        prove = True
        adequacy = interview.get("ask", True)
    stage = select_grammar(expanded, guarded, composed, hidden)
    if stage != "scalar":
        prove = True
    if synthesis_limit is None:
        synthesis_limit = 8 if adequacy or stage != "scalar" else 2
    if type(synthesis_limit) is not int or not 1 <= synthesis_limit <= 8:
        raise ValueError("synthesis limit must be between 1 and 8")
    if type(proof_limit) is not int or not 1 <= proof_limit <= MAX_STATES:
        raise ValueError(f"proof limit must be between 1 and {MAX_STATES}")
    links, profile_ref = load_links(project, profile)
    laws, law_ref, rust = compile_laws(project, links, rules)
    if interview is not None:
        selected = laws.get(interview["law"], {})
        if selected.get("kind") != "state_machine" or selected["model"]["driver"] != "library":
            raise ValueError("the interview needs a library state machine law")
    generated = {law["test"]: key for key, law in laws.items()}
    if SOURCE in project.files and project.files[SOURCE].replace(b"\r\n", b"\n") != rust:
        raise ValueError(f"{SOURCE} already exists with different contents")
    if any(name.startswith(TARGET + "::") and name not in generated for name in project.tests):
        raise ValueError(f"test target {TARGET} is already in use")
    candidate = project if SOURCE in project.files else project.with_test_sources({SOURCE: rust})
    if not generated.keys() <= candidate.tests.keys():
        raise ValueError("the generated test names did not resolve")
    mutate = sorted(set(mutate))
    for function in mutate:
        if function not in project.functions:
            raise ValueError(f"unknown or ambiguous mutation function {function}")
    if mutate and run and not template:
        raise ValueError("mutation execution requires the local probe template")
    for law in laws.values():
        tests = links[law["requirement"]]["tests"]
        if law["test"] not in tests:
            tests.append(law["test"])
        law["state"] = "planned"
    requirements = sorted({law["requirement"] for law in laws.values()})
    active = {key: links[key] for key in requirements}
    checks = sorted({t for req in active.values() for t in req["tests"]})
    result = dict(version=1, project=project.package, revision=project.revision, candidate_revision=candidate.revision,
                  profile=profile_ref, rules=law_ref, source=SOURCE, source_sha256=digest(candidate.files[SOURCE]),
                  laws=laws, claims={k: v["claim"] for k, v in active.items()}, measurements=[],
                  state="preview", exit_code=0)

    folder.mkdir(parents=True, exist_ok=False)
    write_suite(folder, project, laws, candidate.files[SOURCE])
    full = dict(version=1, project=project.package, requirements=list(links.values()))
    save(folder / "profile.json", full)
    evidence = folder / "evidence"
    if mutate:
        scoped = folder / "profile.json"
        if len(active) != len(links):
            scoped = folder / "measured-profile.json"
            save(scoped, dict(full, requirements=list(active.values())))
        changes = dict(functions=dict.fromkeys(mutate, "selected"), gaps=[],
                       control_requirements=requirements, locations=mutate)
        report = campaign(candidate, scoped, changes, evidence, limit=limit, timeout=timeout,
                          template=template if run else None, select=False)
        nodes = report["nodes"]
        result["impact"] = "evidence/review.html"
        if run and report["exit_code"] != 2:
            report = read_campaign(evidence)
            result["measurements"] = list(_measure(report, generated))
    else:
        evidence.mkdir()
        graph = ImpactGraph(candidate, active, evidence / "graph")
        nodes = dict(requirements=graph.reqs, tests={name: graph.tests[name] for name in checks})
        if run:
            report = run_original(candidate, {name: candidate.tests[name] for name in checks}, evidence, timeout)
            save(evidence / "report.json", dict(report, revision=candidate.revision, nodes=nodes))
    if run:
        result["evidence_sha256"] = digest((evidence / "report.json").read_bytes())
        result["state"], result["exit_code"] = _status(result, report, generated, checks)
        if result["state"] == "counterexample":
            reduce_failures(project, links, result, folder, timeout, shrink_limit, report["lock_sha256"])
    if diagnose or distinguish or generalize:
        lock = report.get("lock_sha256") if run else None
        diagnose_failures(project, links, rules, result, checks, evidence, timeout, lock, diagnosis_limit,
                          probe_limit=probe_limit if distinguish or generalize else None,
                          generalize_limit=generalize_limit if generalize else None)
    if synthesize or prove or adequacy:
        synthesize_states(project, links, rules, result, checks, evidence, timeout,
                          report.get("lock_sha256") if run else None, synthesis_limit, distinguish or generalize,
                          proof_limit=proof_limit if prove or adequacy else None,
                          adequacy_depth=adequacy_depth if adequacy else None, interview=interview,
                          stage=stage)
    _record(result, nodes, evidence / "graph")
    return result
