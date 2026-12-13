"""Identify the decisions that independently exclude previously certified designs."""

from . import state_certificate, state_product


def _mismatch(code, model):
    # Every numeric answer contributes a single linear path, with no branches.
    result = state_product.explore(model, code, len(model["transitions"]) + 1)
    if result["state"] == "closed":
        state_certificate.check_invariant(model, code, result["invariant"])
        return None
    if result["state"] != "counterexample":
        raise ValueError("could not check a single-history interview answer")
    steps = result["steps"]
    state_certificate.check_counterexample(model, code, steps, result["actual"])
    last = steps[-1]
    return dict(step=len(steps), event=last["event"], us=last["us"],
                expected=last["expect"], actual=result["actual"])


def remember(catalog, report, number):
    """Deduplicate by source bytes and retain the first certified occurrence."""
    for plan in report["synthesis"][0]["candidates"]:
        if plan["state"] == "verified" and plan["proof"]["state"] == "proved":
            identity = plan["source_sha256"]
            code = state_certificate.program(plan)
            seen = catalog.setdefault(identity, (number, plan["rank"], code))
            if seen[2] != code:
                raise ValueError("the same source has different controller descriptions")


def audit(catalog, decisions, laws):
    """Check all answers on all encountered designs, including earlier rejects.

    A design failing exactly one answer witnesses the effect of removing that
    answer alone. If these necessary answers cover every rejected design, they
    are also sufficient to reproduce the partition of this finite pool.
    """
    tests = {i: d["law"] for i, d in enumerate(decisions, 1) if "law" in d}
    if not tests:
        return None
    effects = {i: dict(round=i, law=key, rejected=0, unique=[]) for i, key in tests.items()}
    rejected, compatible = [], []
    for identity, (number, rank, code) in catalog.items():
        failures = {}
        for i, key in tests.items():
            mismatch = _mismatch(code, laws[key]["model"])
            if mismatch:
                effects[i]["rejected"] += 1
                failures[i] = mismatch
        if not failures:
            compatible.append(identity)
            continue
        rejected.append(set(failures))
        if len(failures) == 1:
            i, = failures
            effects[i]["unique"].append(dict(round=number, rank=rank, sha256=identity, **failures[i]))
    necessary = [i for i in tests if effects[i]["unique"]]
    sufficient = all(not failed.isdisjoint(necessary) for failed in rejected)
    return dict(total=len(catalog), compatible=compatible, effects=list(effects.values()),
                necessary=necessary, sufficient=sufficient)
