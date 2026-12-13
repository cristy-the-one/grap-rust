"""Recheck interview certificates and challenge the inferred timing choices."""

from copy import deepcopy
from dataclasses import replace
import json

from . import adequacy, state_certificate, state_product, state_rust, timed
from .cargo_impact import load_links
from .cargo_laws import SOURCE, compile_laws, write_suite
from .cargo_project import digest, source_patch
from .diagnosis import CheckedSuite
from .impact_campaign import save
from .induction_search import earliest_cutoffs
from .replay import _unique


def load_suite(session, rules, evidence, timeout, lock):
    links, profile_ref = load_links(session.project, session.profile)
    laws, ref, source = compile_laws(session.project, links, rules, expand_replays=True)
    checks = {name for law in laws.values() for name in links[law["requirement"]]["tests"]}
    checks.update(law["test"] for law in laws.values())
    return CheckedSuite(evidence, timeout, lock, sorted(checks), laws, source), dict(profile=profile_ref, rules=ref)


def snapshot(session, number, timeout):
    """Reconstruct the original verification inputs without executing Cargo."""
    row = session.rounds[number - 1]
    folder = session.root / row["folder"]
    return checked_suite(session, folder / "check", folder / "laws.json", timeout)


def checked_suite(session, root, rules, timeout):
    """Bind a saved synthesis report to the project, profile, laws and test source."""
    report = json.loads((root / "challenge.json").read_bytes(), object_pairs_hook=_unique)
    raw = (root / "evidence/report.json").read_bytes()
    if digest(raw) != report["evidence_sha256"]:
        raise ValueError("the original build report changed")
    lock = json.loads(raw)["lock_sha256"]
    suite, refs = load_suite(session, rules, root / "evidence", timeout, lock)
    if (report["revision"] != session.project.revision or report["profile"]["sha256"] != refs["profile"]["sha256"]
            or report["rules"] != refs["rules"] or report["source_sha256"] != digest(suite.source)):
        raise ValueError("the interview snapshot differs from the selected inputs")
    return suite, report


def inputs(session, number, out, timeout):
    """Use only the original project and inputs available at the selected round."""
    origin, report = snapshot(session, number, timeout)
    rules = session.root / session.rounds[number - 1]["folder"] / "laws.json"
    raw = rules.read_bytes()
    if digest(raw) != report["rules"]["sha256"]:
        raise ValueError("the original laws changed")
    (out / "laws.json").write_bytes(raw)
    suite = replace(origin, evidence=out / "evidence")
    write_suite(suite.evidence / "suite", session.project, suite.laws, suite.source)
    answers = []
    for item in session.rounds[1:number]:
        decision = item["decision"]
        if "law" in decision:
            answers.append((item["number"] - 1, suite.laws[decision["law"]]["model"]["transitions"]))
    return suite, report, origin.evidence, answers


def with_cutoffs(code, cutoffs):
    alt = deepcopy(code)
    if code["family"] == "timed":
        pending = dict(cutoffs)
        for key, rule, index, value in timed.cutoffs(alt):
            rule["cuts"][index] = pending.pop(key, value)
        if pending:
            raise ValueError("unrecognized timed cutoff")
        return alt
    for event, cutoff in cutoffs.items():
        alt["outputs"][event]["cutoff"] = cutoff
    return alt


def prove(doc, models, cutoffs, limit):
    """Check all modeled histories again for a new combination of cutoffs."""
    alt = with_cutoffs(doc["controller"], cutoffs)
    invariants = {}
    for key, model in models.items():
        if limit < 1:
            raise ValueError("proof budget exhausted validating the new thresholds")
        result = state_product.explore(model, alt, limit)
        if result["state"] != "closed":
            raise ValueError(f'new thresholds did not close on {key} ({result["state"]})')
        invariants[key] = result["invariant"]
        limit -= result["states"]
    return dict(doc, controller=alt, invariants=invariants)


def archive(project, suite, report, doc, layout, path, rank, parent=None):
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


def library_models(suite, method):
    return {k: v["model"] for k, v in suite.laws.items() if v["function"] == method
            and v["kind"] == "state_machine" and v["model"]["driver"] == "library"}


def certified(session, number, suite, report):
    documents, models, layout, path = checked_candidates(session, suite, report)
    expected = {d["rank"]: d["sha256"] for d in session.rounds[number - 1]["designs"]}
    if not expected or expected != {rank: doc["source_sha256"] for rank, doc in documents.items()}:
        raise ValueError("missing or changed certified designs")
    return documents, models, layout, path


def checked_candidates(session, suite, report):
    """Recheck every published implementation before using it as a new search space."""
    data, = report["synthesis"]
    project = session.project
    key = session.context["law"]
    method = suite.laws[key]["function"]
    models = library_models(suite, method)
    events = {e["event"] for model in models.values() for e in model["transitions"]}
    layout = state_rust.inspect(project, method, events)
    path = project.functions[method]["path"]
    if data["function"] != method or data["path"] != path or set(models) != set(data["laws"]):
        raise ValueError("different method or law set in the selected round")
    documents = {}
    for plan in data["candidates"]:
        if plan["state"] != "verified":
            continue
        rank = plan["rank"]
        # Published evidence must be next to the corresponding build, inside this round.
        base = f'synthesis/{data["laws"][0]}/candidate-{rank}/'
        if (plan["source"], plan["patch"], plan["proof"]["certificate"]) != (
                base + "implementation.rs", base + "verified.patch", base + "certificate.json"):
            raise ValueError("unexpected path in interview certificate")
        documents[rank] = adequacy._recheck(suite, project, report, data, plan)
    return documents, models, layout, path


def controllers(session, number, suite, report, origin):
    project, key = session.project, session.context["law"]
    documents, models, layout, path = certified(session, number, replace(suite, evidence=origin), report)
    plans, variants = [], []
    for rank, doc in documents.items():
        if doc["controller"]["family"] == "hidden":
            raise ValueError("use --joint to investigate hidden states")
        if doc["controller"]["family"] == "timed":
            raise ValueError("use --joint to investigate multi-region timing")
        original = archive(project, suite, report, doc, layout, path, rank)
        original["regions"] = doc["invariants"][key]
        plans.append(original)
        earlier = earliest_cutoffs(doc["controller"], models, doc["invariants"])
        if earlier:
            alt = prove(doc, models, earlier, session.context["proof_limit"])
            variant = archive(project, suite, report, alt, layout, path, 9 + len(variants), rank)
            variant["regions"] = alt["invariants"][key]
            variants.append(variant)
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
