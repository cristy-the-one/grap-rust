"""Reduce a grammar failure to histories that cannot all be fitted."""

from . import state_inference


def reduce_cases(laws, *, budget=96):
    """Delete large groups first, then test each remaining case individually.

    Removing more constraints cannot turn a fit into a failure. A successful
    fit after dropping one history therefore stays a fit as the set shrinks.
    Keep the shorter histories in preference to longer ones.
    """
    cases = []
    for key, law in sorted(laws.items()):
        for i, case in enumerate(law["cases"], 1):
            steps = [{k: row[k] for k in ("event", "us", "expect")} for row in case["steps"]]
            cases.append(dict(law=key, case=i, steps=steps))
    cases.sort(key=lambda c: (-len(c["steps"]), -c["steps"][-1]["us"]))

    def fails(indices):
        if not indices:
            return False
        selected = [cases[i] for i in sorted(indices)]
        return state_inference.infer([dict(cases=selected)], 1)["state"] == "no_fit"

    kept = set(range(len(cases)))
    if not fails(kept):
        raise ValueError("the supplied examples do not reproduce the model gap")
    pending = [list(range(len(cases)))]
    attempts = 0
    while pending and attempts < budget:
        group = pending.pop()
        rest = kept.difference(group)
        attempts += 1
        if fails(rest):
            kept = rest
        elif len(group) > 1:
            mid = len(group) // 2
            pending.extend((group[mid:], group[:mid]))
    return dict(total=len(cases), attempts=attempts, irreducible=not pending,
                histories=[cases[i] for i in sorted(kept, reverse=True)])
