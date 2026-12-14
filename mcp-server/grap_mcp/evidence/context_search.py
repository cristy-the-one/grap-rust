"""Identify small sets of measurements needed to distinguish different answers to one input."""

from collections import Counter, defaultdict

from . import context_features, context_instruments, context_modes, context_probes
from .context_features import predict, signature


MAX_WORK = 250_000
MAX_TERMS = 2048
MAX_CANDIDATES = 64


class _Limit(Exception):
    pass


def _index(mask):
    return (mask & -mask).bit_length() - 1


def _terms(config, rows):
    """Keep the unsampled space between neighboring numeric values explicit."""
    catalog, terms, masks = {}, [], []
    for name, cost in config["costs"].items():
        bins = defaultdict(int)
        for i, row in enumerate(rows):
            bins[row["values"][name]] |= 1 << i
        missing = bins.pop(None, 0)
        state = ("disabled" if cost is None else "missing" if missing else
                 "constant" if len(bins) == 1 else "available")
        catalog[name] = dict(state=state, distinct=len(bins), missing=missing.bit_count())
        if state != "available":
            continue
        keys = sorted(bins)
        if isinstance(keys[0], str):
            # Two complementary equalities represent one question.
            for value in keys[:1] if len(keys) == 2 else keys:
                terms.append(dict(variable=name, equals=value, known=keys))
                masks.append(bins[value])
        else:
            mask = (1 << len(rows)) - 1
            for low, high in zip(keys, keys[1:]):
                mask ^= bins[low]
                terms.append(dict(variable=name, low=low, high=high))
                masks.append(mask)
    return catalog, terms, masks


def _conflict(groups, same):
    for group in groups:
        left = _index(group)
        if other := group & ~same[left]:
            return [left, _index(other)]


def _split(groups, mask):
    return [part for group in groups for part in (group & mask, group & ~mask) if part]


def _search(rows, masks, width, budget, info):
    """Branch only on tests that separate a still-conflicting pair of observations."""
    outputs = defaultdict(int)
    for i, row in enumerate(rows):
        outputs[row["output"]] |= 1 << i
    same = [outputs[row["output"]] for row in rows]
    root = [(1 << len(rows)) - 1]
    visited, found = set(), {}

    def visit(selected, groups):
        if selected in visited:
            return
        visited.add(selected)
        pair = _conflict(groups, same)
        if pair is None:
            witnesses = []
            for drop in selected:
                reduced = root
                for i in selected:
                    if i != drop:
                        reduced = _split(reduced, masks[i])
                witness = _conflict(reduced, same)
                if witness is None:
                    return  # A redundant measurement. Its smaller subset is also reachable.
                witnesses.append(witness)
            found[selected] = witnesses
            if len(found) > MAX_CANDIDATES:
                raise _Limit("Too many explanations. Narrow the variables or reduce max_terms.")
        elif len(selected) < width:
            left, right = pair
            for i, mask in enumerate(masks):
                info["work"] += 1
                if info["work"] > budget:
                    raise _Limit("Context search reached its work limit.")
                if ((mask >> left) ^ (mask >> right)) & 1:
                    visit(tuple(sorted((*selected, i))), _split(groups, mask))

    visit((), root)
    return found


def _candidate(config, rows, terms, witnesses):
    variables = sorted({t["variable"] for t in terms})
    candidate = dict(terms=terms, variables=variables, witnesses=witnesses,
                     cost=sum(config["costs"][v] for v in variables))
    groups = defaultdict(list)
    for i, row in enumerate(rows):
        groups[signature(candidate, row["values"])].append(i)
    candidate["table"] = {key: dict(output=rows[ids[0]]["output"], rows=ids,
                                    runs=len({rows[i]["run"] for i in ids}))
                          for key, ids in sorted(groups.items())}
    return candidate


def _fit(config, rows, budget):
    catalog, terms, masks = _terms(config, rows)
    counts = Counter(row["output"] for row in rows)
    pairs = (len(rows)**2 - sum(n*n for n in counts.values())) // 2
    fit = dict(catalog=catalog, pairs=pairs, terms=len(terms), candidates=[], work=0)
    available = [k for k, v in catalog.items() if v["state"] == "available"]
    seen = {}
    for i, row in enumerate(rows):
        vector = tuple(row["values"][k] for k in available)
        other = seen.setdefault(vector, i)
        if row["output"] != rows[other]["output"]:
            return dict(fit, state="conflict", witness=[other, i])
    if len(terms) > MAX_TERMS and pairs:
        return dict(fit, state="limited", reason=f"More than {MAX_TERMS} candidate tests.")
    try:
        found = _search(rows, masks, config["max_terms"], budget, fit)
    except _Limit as exc:
        return dict(fit, state="limited", reason=str(exc))
    if not found:
        return dict(fit, state="no_fit")
    candidates = [_candidate(config, rows, [terms[i] for i in group], found[group]) for group in sorted(found)]
    candidates.sort(key=lambda c: (c["cost"], len(c["terms"])))
    for i, candidate in enumerate(candidates, 1):
        candidate["id"] = f"H{i}"
    return dict(fit, state="ambiguous" if len(candidates) > 1 else "single", candidates=candidates,
                minimum_cost=candidates[0]["cost"])


def _score(candidate, rows):
    failures, unknown = [], []
    for i, row in enumerate(rows):
        predicted = predict(candidate, row["values"])
        if predicted is None:
            unknown.append(i)
        elif predicted != row["output"]:
            failures.append(dict(row=i, predicted=predicted))
    return dict(id=candidate["id"], state="refuted" if failures else "unmodeled" if unknown else "matched",
                failures=failures, unknown=unknown, matches=len(rows) - len(failures) - len(unknown))


def _collisions(rows):
    groups = defaultdict(dict)
    for i, row in enumerate(rows):
        groups[row["history"]].setdefault(row["output"], i)
    return [list(values.values()) for values in groups.values() if len(values) > 1]


def analyze(data, profile=None, *, budget=MAX_WORK):
    """Fit on the training split, then score the same hypotheses on held-out runs."""
    if context := data.get("context"):
        if profile is not None and context["config"] != profile:
            raise ValueError("context profile differs from the recorded source")
        profile = context["config"]
    train = [r for r in data["runs"] if r["split"] == "train"]
    test = [r for r in data["runs"] if r["split"] == "holdout"]
    config = context_features.prepare(profile, train)
    rows = context_features.samples(config, train, 512)
    fit = _fit(config, rows, budget)
    if len(fit["candidates"]) > 1:
        fit["plan"] = context_probes.plan(config, rows, train, fit["candidates"], budget)
    if _collisions(rows):
        fit["latent"] = context_modes.certificate(rows)
    report = dict(format="grap-context-v1", recordings=data, config=config, training=rows, fit=fit, state=fit["state"])
    validation = context_features.samples(config, test, 4096)
    if test and not validation:
        raise ValueError("no target event in holdout")
    if test and fit["candidates"]:
        scores = [_score(c, validation) for c in fit["candidates"]]
        matches = [s["id"] for s in scores if s["state"] == "matched"]
        histories = {r["history"] for r in rows}
        fresh = {r["history"] for r in validation} - histories
        experiments = {}
        for probe in fit.get("plan", {}).get("probes", []):
            digest = context_features.fingerprint(config, probe["steps"])
            experiments[probe["id"]] = [i for i, row in enumerate(validation) if row["history"] == digest]
        report["holdout"] = dict(scores=scores, recommendation=matches[0] if matches else None,
                                 experiments=experiments, new_histories=len(fresh))
        if matches:
            report["state"] = "matched" if fresh else "repeated"
        else:
            report["state"] = "unmodeled" if any(s["state"] == "unmodeled" for s in scores) else "refuted"
    report["validation"] = validation
    report["collisions"] = _collisions(rows + validation)
    if report["collisions"]:
        report["state"] = "conflict"
        if test:
            report["observed_modes"] = context_modes.certificate(rows + validation)
    report["instrumentation"] = context_instruments.recommend(report)
    return report
