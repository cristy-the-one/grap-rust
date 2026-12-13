"""Connect unbounded model checks to the candidate builds and confirmed training examples."""

from . import hidden, state_certificate
from .cargo_laws import rust_source
from .cargo_project import digest
from .impact_campaign import save
from .law_verdict import outcome
from .state_machine import rust_body
from .state_product import explore


def _replay(suite, candidate, law, folder, plan, example):
    """Run a single legal trace as its own test, even when it exceeds the model's training depth."""
    name = f'grap_history_{plan["rank"]}'
    path = f"tests/{name}.rs"
    if path in candidate.files:
        raise ValueError(f"{path} already exists")
    cases = [dict(steps=example["steps"])]
    source = rust_source(candidate.package, [("history", rust_body(law["driver"], cases))])
    build = candidate.with_test_sources({path: source})
    dest = folder / path
    dest.parent.mkdir(parents=True)
    dest.write_bytes(source)
    test = f"{name}::history"
    example.update(test=test, source=dest.relative_to(suite.evidence).as_posix(), source_sha256=digest(source))
    run = example["run"] = {}
    pair = suite.run(build, [test], folder / "replay", run)[test]
    probe = dict(kind="state_machine", cases=cases)
    if outcome(probe, pair) != "counterexample":
        raise ValueError("the generated Rust did not reproduce the predicted mismatch twice")
    failure = probe["witness"]["failure"]
    if failure["step"] != len(example["steps"]) or failure["actual"] != example["actual"]:
        raise ValueError("the observed failure differs from the predicted mismatch")
    example["logs"] = [(folder / "replay" / log).relative_to(suite.evidence).as_posix() for log in probe["logs"]]
    return {path: source}


def prove(suite, project, result, data, plan, candidate, patch, folder):
    """Either certify every applicable law, reproduce a violation, or withhold the patch."""
    proof = plan["proof"] = dict(state="incomplete", models={})
    remaining = data["proof_limit"]
    invariants = {}
    code = state_certificate.program(plan)
    for key in data["laws"]:
        if remaining == 0:
            raise ValueError("proof state budget exhausted before checking all laws")
        law = suite.laws[key]
        search = explore(law["model"], code, remaining)
        rows = search.pop("invariant", None)
        steps = search.pop("steps", None)
        proof["models"][key] = search
        remaining -= search["states"]
        if search["state"] == "incomplete":
            raise ValueError("proof state budget exhausted before closure")
        if steps:
            state_certificate.check_counterexample(law["model"], code, steps, search["actual"])
            example = proof["counterexample"] = dict(law=key, depth=law["model"]["depth"],
                                                     steps=steps, actual=search["actual"])
            extra = _replay(suite, candidate, law, folder, plan, example)
            proof["state"] = "counterexample"
            plan.update(state="refuted", reason=f"Confirmed mismatch after {len(steps)} events in {key}.")
            return extra
        invariants[key] = rows

    doc = dict(format=state_certificate.format_for(code), revision=project.revision, function=data["function"],
               profile_sha256=result["profile"]["sha256"], rules_sha256=result["rules"]["sha256"],
               source_sha256=plan["source_sha256"], patch_sha256=digest(patch),
               controller=code, invariants=invariants)
    if code["family"] == "hidden":
        doc.update(lower_bound=plan["lower_bound"], distinctions=plan["distinctions"])
        proof["separation"] = {}
    counts = state_certificate.check(doc, project, suite.laws, result["rules"], result["profile"],
                                     candidate.files[data["path"]], patch, details=proof.get("separation"))
    if any(proof["models"][key] != dict(stats, state="closed") for key, stats in counts.items()):
        raise ValueError("the independent invariant check disagreed with the search")
    dest = folder / "certificate.json"
    save(dest, doc)
    proof.update(state="proved", certificate=dest.relative_to(suite.evidence).as_posix(),
                 sha256=digest(dest.read_bytes()))


def record_proof(graph, result, plan):
    proof = plan.get("proof", {})
    if proof.get("state") == "proved":
        node = proof["node"] = graph.add_node(proof["sha256"], "VerificationCertificate")
        graph.add_edge(plan["node"], node, 1.0, dict(role="certified_by", file=proof["certificate"],
                                                    source_sha256=plan["source_sha256"]))
        if plan["family"] == "hidden":
            hidden.record(graph, node, proof["sha256"], plan, plan["distinctions"])
        for key, counts in proof["models"].items():
            graph.add_edge(node, result["laws"][key]["node"], 1.0,
                           dict(role="covers", states=counts["states"], checks=counts["checks"]))
    if proof.get("state") == "counterexample":
        ex = proof["counterexample"]
        node = ex["node"] = graph.add_node(ex["test"], "Counterexample")
        graph.add_edge(plan["node"], node, 1.0, dict(role="violated_by", events=len(ex["steps"]),
                                                    expected=ex["steps"][-1]["expect"], actual=ex["actual"],
                                                    log=ex["logs"][0], repeat=ex["logs"][1]))
        graph.add_edge(node, result["laws"][ex["law"]]["node"], 1.0,
                       dict(role="violates", source=ex["source"], source_sha256=ex["source_sha256"]))
