"""Rebuild a joint population from a sealed rejection and the entire accepted suite."""

from dataclasses import replace

from . import induction_models as models, model_gap, state_inference, table_agreement, timed
from .challenge import challenge
from .challenge_review import render_challenge
from .impact_campaign import save


def expansion(row):
    """Widen only a completed, unsuccessful search over consistent requirements."""
    recovery = row.get("recovery", {})
    if row["state"] == "model_gap":
        return "timed"
    if row["state"] == "no_design" and recovery.get("expanded") and not recovery.get("composed") and not recovery.get("hidden"):
        return "composed" if recovery.get("guarded") else "guarded"
    return None


def grammar(program):
    if program["family"] == "hidden":
        return "hidden"
    if program["family"] != "timed":
        return "scalar"
    count = sum(1 for _ in timed.guards(program))
    return "timed" if count == 0 else "guarded" if count == 1 else "composed"


def rejection(rounds):
    """Consecutive searches share the last rejected answer."""
    for i in range(len(rounds) - 1, 0, -1):
        if rounds[i]["state"] == "conflict":
            return rounds[i - 1], rounds[i]["decision"]
    raise ValueError("recovery requires a rejected joint answer")


def build(session, folder, timeout):
    """Reuse the interview's synthesis, counterexample refinement and paired Rust runs."""
    ctx = session.context
    search = folder / "check/search"
    stage = session.search_stage
    report = challenge(session.project, session.profile, folder / "laws.json", search, run=True,
                       timeout=timeout, synthesis_limit=ctx["limit"], proof_limit=ctx["proof_limit"],
                       interview=dict(law=ctx["law"], ask=False), **state_inference.flags(stage))
    save(search / "challenge.json", report)
    (search / "review.html").write_text(render_challenge(report), encoding="utf-8", newline="")
    return restore(session, folder)


def restore(session, folder):
    """Check the new proofs without running Cargo. Never mutate the live search during a build."""
    ctx = session.context
    suite, report = models.checked_suite(session, folder / "check/search", folder / "laws.json", 10)
    data, = report["synthesis"]
    if (suite.lock != session.lock or report["profile"]["sha256"] != ctx["profile"]
            or data["limit"] != ctx["limit"] or data["proof_limit"] != ctx["proof_limit"]):
        raise ValueError("the recovery changed the build inputs or search limits")
    if report["state"] == "incomplete" or data["state"] in ("unsupported", "incomplete"):
        raise ValueError(data.get("reason") or "incomplete recovery evidence")
    for plan in data["candidates"]:
        if plan["state"] not in ("verified", "refuted"):
            raise ValueError(plan.get("reason") or "incomplete controller verification during recovery")
    docs, tables, layout, path = models.checked_candidates(session, suite, report)
    if path != session.path or layout != session.layout:
        raise ValueError("the recovery changed the selected method")
    agreement = table_agreement.check(tables)
    if agreement["state"] == "incomplete":
        raise ValueError(agreement["reason"])
    rejected, answer = rejection(session.rounds)
    summary = dict(agreement=agreement, rejected=rejected["remaining"], answer=answer["law"],
                   fits=data.get("fits", 0), tried=len(data["candidates"]), sources=[])
    search = session.search_stage
    if search != "scalar":
        summary["expanded"] = True
        summary["truncated"] = data.get(search, {}).get("truncated", False)
    if search in ("guarded", "composed"):
        summary["guarded"] = True
    if search in ("composed", "hidden"):
        summary[search] = True
        summary["sampled"] = data.get(search, {}).get("sampled", False)
    declared = data.keys() & state_inference.FITTERS.keys()
    expected = set() if search == "scalar" else {search}
    early_conflict = data["state"] == "conflict" and not data["candidates"]
    if declared != (set() if early_conflict else expected) or any(grammar(p) != search for p in data["candidates"]):
        raise ValueError("the recovery changed the controller grammar")
    if not docs:
        state, reason = table_agreement.explain_failure(agreement, data)
        if state == "model_gap":
            summary["core"] = model_gap.reduce_cases({k: suite.laws[k] for k in tables})
        return dict(summary, state=state, reason=reason), None
    if agreement["state"] != "consistent" or data["state"] != "verified":
        raise ValueError("certified recovery contradicts the table comparison")

    # Candidate numbers belong to a single build. Keep structure numbers unique
    # across the entire transcript so a later design cannot inherit an old identity.
    by_rank = {p["rank"]: p for p in data["candidates"]}
    fresh = {}
    for rank, (candidate, doc) in enumerate(sorted(docs.items()), max(session.documents) + 1):
        fresh[rank] = doc
        proof = by_rank[candidate]["proof"]
        summary["sources"].append(dict(rank=rank, candidate=candidate, sha256=doc["source_sha256"],
                                       certificate=proof["certificate"], proof_sha256=proof["sha256"]))
    restart = replace(session, documents=fresh, tables=tables, start=len(session.rounds),
                      base_count=len(suite.laws), cases=sum(len(law["cases"]) for law in suite.laws.values()))
    return dict(summary, state="recovered"), restart


def stopped(summary, function):
    return dict(function=function, state=summary["state"], reason=summary["reason"],
                remaining=0, structures=[], designs=[])
