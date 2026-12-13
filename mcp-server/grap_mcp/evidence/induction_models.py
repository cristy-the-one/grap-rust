"""Recheck interview certificates and challenge the inferred timing choices."""

from copy import deepcopy
from dataclasses import replace
import json

from . import adequacy, state_certificate, state_product, state_rust
from .cargo_impact import load_links
from .cargo_laws import SOURCE, compile_laws, write_suite
from .cargo_project import digest, source_patch
from .diagnosis import CheckedSuite
from .impact_campaign import save
from .induction_search import earliest_cutoffs
from .replay import _unique


def inputs(session, number, out, timeout):
    """Use only the original project and inputs available at the selected round."""
    row = session.rounds[number - 1]
    folder = session.root / row["folder"]
    root = folder / "check"
    report = json.loads((root / "challenge.json").read_bytes(), object_pairs_hook=_unique)
    links, profile_ref = load_links(session.project, session.profile)
    rules = out / "laws.json"
    rules.write_bytes((folder / "laws.json").read_bytes())
    laws, ref, source = compile_laws(session.project, links, rules, expand_replays=True)
    if (report["revision"] != session.project.revision or report["profile"]["sha256"] != profile_ref["sha256"]
            or report["rules"] != ref or report["source_sha256"] != digest(source)):
        raise ValueError("the interview snapshot differs from the selected inputs")
    raw = (root / "evidence/report.json").read_bytes()
    if digest(raw) != report["evidence_sha256"]:
        raise ValueError("the original build report changed")
    lock = json.loads(raw)["lock_sha256"]
    checks = {name for law in laws.values() for name in links[law["requirement"]]["tests"]}
    checks.update(law["test"] for law in laws.values())
    suite = CheckedSuite(out / "evidence", timeout, lock, sorted(checks), laws, source)
    write_suite(suite.evidence / "suite", session.project, laws, source)
    answers = []
    for item in session.rounds[1:number]:
        decision = item["decision"]
        if "law" in decision:
            answers.append((item["number"] - 1, laws[decision["law"]]["model"]["transitions"]))
    return suite, report, root / "evidence", answers


def _variant(doc, models, lower, limit):
    """Lower all independent thresholds together and prove the modified program anew."""
    alt = deepcopy(doc["controller"])
    for event, cutoff in lower.items():
        alt["outputs"][event]["cutoff"] = cutoff
    invariants = {}
    for key, model in models.items():
        if limit < 1:
            raise ValueError("proof budget exhausted validating the earlier thresholds")
        result = state_product.explore(model, alt, limit)
        if result["state"] != "closed":
            raise ValueError(f'earlier thresholds did not close on {key} ({result["state"]})')
        invariants[key] = result["invariant"]
        limit -= result["states"]
    return dict(doc, controller=alt, invariants=invariants)


def _archive(project, suite, report, doc, layout, path, rank, parent=None):
    program = doc["controller"]
    candidate = state_rust.implement(project, doc["function"], layout, program)
    source = candidate.files[path]
    patch = source_patch(project, {path: source})
    doc = dict(doc, source_sha256=digest(source), patch_sha256=digest(patch))
    state_certificate.check(doc, project, suite.laws, report["rules"], report["profile"], source, patch)
    folder = suite.evidence / f"design-{rank}"
    folder.mkdir()
    (folder / "implementation.rs").write_bytes(source)
    (folder / "verified.patch").write_bytes(patch)
    save(folder / "certificate.json", doc)
    plan = dict(program, rank=rank, source_sha256=doc["source_sha256"],
                certificate=f"design-{rank}/certificate.json",
                proof_sha256=digest((folder / "certificate.json").read_bytes()))
    if parent is not None:
        plan["variant_of"] = parent
    return plan


def controllers(session, number, suite, report, origin):
    data, = report["synthesis"]
    project = session.project
    key = session.context["law"]
    method = suite.laws[key]["function"]
    models = {k: v["model"] for k, v in suite.laws.items() if v["function"] == method
              and v["kind"] == "state_machine" and v["model"]["driver"] == "library"}
    events = {e["event"] for model in models.values() for e in model["transitions"]}
    layout = state_rust.inspect(project, method, events)
    path = project.functions[method]["path"]
    if data["function"] != method or data["path"] != path or set(models) != set(data["laws"]):
        raise ValueError("different method or law set in the selected round")
    checked = replace(suite, evidence=origin)
    expected = {d["rank"]: d["sha256"] for d in session.rounds[number - 1]["designs"]}
    plans, variants = [], []
    for plan in data["candidates"]:
        if plan["state"] != "verified":
            continue
        rank = plan["rank"]
        # Published evidence must be next to the corresponding build, inside this round.
        base = f'synthesis/{data["laws"][0]}/candidate-{rank}/'
        if (plan["source"], plan["patch"], plan["proof"]["certificate"]) != (
                base + "implementation.rs", base + "verified.patch", base + "certificate.json"):
            raise ValueError("unexpected path in interview certificate")
        doc = adequacy._recheck(checked, project, report, data, plan)
        original = _archive(project, suite, report, doc, layout, path, rank)
        original["regions"] = doc["invariants"][key]
        plans.append(original)
        earlier = earliest_cutoffs(doc["controller"], models, doc["invariants"])
        if earlier:
            alt = _variant(doc, models, earlier, session.context["proof_limit"])
            variant = _archive(project, suite, report, alt, layout, path, 9 + len(variants), rank)
            variant["regions"] = alt["invariants"][key]
            variants.append(variant)
    if not expected or expected != {p["rank"]: p["source_sha256"] for p in plans}:
        raise ValueError("missing or changed certified designs")
    return plans + variants, layout, path, [suite.laws[k] for k in models]


def verify_builds(project, suite, method, layout, path, plans):
    """The new cutoff variants also have to pass the linked Rust tests."""
    base = project.with_test_sources({SOURCE: suite.source})
    for plan in plans:
        candidate = state_rust.implement(base, method, layout, plan)
        if candidate.hashes[path] != plan["source_sha256"]:
            raise ValueError("a controller changed before Rust verification")
        folder = suite.evidence / f'design-{plan["rank"]}' / "verification"
        run = plan["suite"] = {}
        pairs = suite.run(candidate, suite.checks, folder, run)
        if any(pair["state"] != "passed" for pair in pairs.values()):
            raise ValueError(f'Design #{plan["rank"]} did not pass every supplied check twice')
