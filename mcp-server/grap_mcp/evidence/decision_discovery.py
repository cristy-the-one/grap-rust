"""Find small conditional exceptions to failed decision models over a finite case table."""

from itertools import combinations

from . import discovery_probes
from .decision_uncertainty import Evidence, World, allowed


MAX_RULES = 1024
MAX_PREDICTIONS = 64


class _Limit(Exception):
    pass


class _Work:
    def __init__(self, budget):
        self.budget = budget
        self.used = 0

    def charge(self, n=1):
        self.used += n
        if self.used > self.budget:
            raise _Limit("Search budget exhausted. Narrow the cases, fields or models.")


def _atoms(cases, work):
    """Use ordered cuts on single-type numeric fields and typed equality otherwise."""
    for name in sorted(next(iter(cases.values()))["inputs"]):
        bins = {}
        for i, case in enumerate(cases.values()):
            value = case["inputs"][name]
            key = type(value), value
            bins[key] = bins.get(key, 0) | 1 << i
        if len(bins) < 2:
            continue
        work.charge(len(bins))
        types = {t for t, _ in bins}
        if types in ({int}, {float}):
            prefix, full = 0, (1 << len(cases)) - 1
            for key in sorted(bins, key=lambda x: x[1])[:-1]:
                prefix |= bins[key]
                yield prefix, dict(field=name, op="<=", value=key[1])
                yield full ^ prefix, dict(field=name, op=">", value=key[1])
        else:
            for (_, value), mask in bins.items():
                yield mask, dict(field=name, op="==", value=value)


def _consistent(data, work, ignored=0):
    """Can any fixed answer per case explain the readings, even without a model?"""
    for options in data.bad.values():
        if any(mask & ~ignored == 0 for mask in options.values()):
            continue
        # Every branch spends at least one more source. Depth is bounded by max_faults.
        for mask in dict.fromkeys(options.values()):
            work.charge()
            if (mask | ignored).bit_count() <= data.limit and _consistent(data, work, mask | ignored):
                return True
        return False
    return True


def _edits(world, data, work):
    """A useful change must recover a reading rejected by the original assignment."""
    mismatches = {}
    mandatory = 0
    before_masks = {}
    for i, (key, value) in enumerate(world.answers.items()):
        before_masks[value] = before_masks.get(value, 0) | 1 << i
        if rejected := data.bad[key][value]:
            if rejected.bit_count() > data.limit:
                mandatory |= 1 << i
            work.charge(len(data.labels))
            for after in data.labels:
                if rejected & ~data.bad[key][after]:
                    step = value, after
                    mismatches[step] = mismatches.get(step, 0) | 1 << i
    for (before, after), rescued in mismatches.items():
        if not mandatory & ~rescued:
            yield before, after, before_masks[before], rescued, mandatory


def _fit(spec, worlds, data, work):
    keys = list(spec["cases"])
    atoms = list(_atoms(spec["cases"], work))
    edits = [(world, *edit) for world in worlds for edit in _edits(world, data, work)]
    best, groups, count = (data.limit + 1, 0), {}, 0
    # Search by guard length. Once zero faults suffice, longer conditions cannot win.
    for width in range(3):
        for world, before, after, domain, rescued, mandatory in edits:
            cache = {}
            for terms in combinations(atoms, width):
                work.charge()
                mask = domain
                for selected, _ in terms:
                    mask &= selected
                if not mask & rescued or mandatory & ~mask:
                    continue
                if mask not in cache:
                    work.charge(len(keys))
                    values = tuple(after if mask & (1 << i) else world.answers[k] for i, k in enumerate(keys))
                    faults = data.faults(dict(zip(keys, values, strict=True)))
                    cache[mask] = values, faults
                values, faults = cache[mask]
                cost = faults.bit_count()
                score = cost, width
                if cost > data.limit or score > best:
                    continue
                if score < best:
                    best, groups, count = score, {}, 0
                rule = dict(model=world.model, before=before, after=after,
                            conditions=[term for _, term in terms],
                            changed=[k for i, k in enumerate(keys) if mask & (1 << i)],
                            corrected=[k for i, k in enumerate(keys)
                                       if mask & (1 << i) and data.bad[k][before] & ~faults])
                groups.setdefault(values, []).append(rule)
                count += 1
                if count > MAX_RULES or len(groups) > MAX_PREDICTIONS:
                    raise _Limit("Too many tied explanations. Add evidence or narrow the alternatives.")
        if best[0] == 0:
            break
    return [dict(id=f"H{i}", answers=dict(zip(keys, values, strict=True)), rules=groups[values],
                 fit_faults=best[0]) for i, values in enumerate(sorted(groups), 1)]


def _score(answers, holdout, settings):
    score = dict(matched=[], contradicted=[], inconclusive=[])
    for i, row in enumerate(holdout, 1):
        labels = allowed(row["answer"], settings)
        if answers[row["case"]] not in labels:
            score["contradicted"].append(i)
        elif len(labels) != 1:
            score["inconclusive"].append(i)
        else:
            score["matched"].append(i)
    return score


def _discover(spec, rows, holdout, work, plan):
    if not spec.get("models"):
        return dict(state="no_models")
    if "uncertainty" not in spec:
        labels = {v for row in spec["models"].values() for v in row.values()}
        labels.update(r["answer"] for r in rows if r["answer"] is not None)
        if len(labels) > 64:
            raise _Limit("Use at most 64 distinct labels for discovery.")
        spec = dict(spec, uncertainty=dict(outcomes=sorted(labels)))
    fit = Evidence(spec, rows)
    worlds = list(fit.worlds(spec))
    if any(w.cost <= fit.limit for w in worlds):
        return dict(state="unneeded")
    if not _consistent(fit, work):
        return dict(state="inconsistent")
    candidates = _fit(spec, worlds, fit, work)
    if not candidates:
        return dict(state="no_match")

    # Only after freezing every forecast do we let the challenge readings enter.
    data = Evidence(spec, rows + holdout) if holdout else fit
    live = []
    for candidate in candidates:
        answers = candidate["answers"]
        faults = data.faults(answers)
        candidate.update(data.reasons(faults), survives=faults.bit_count() <= data.limit,
                         holdout=_score(answers, holdout, spec["uncertainty"]))
        if candidate["survives"]:
            live.append(World(candidate["id"], answers, faults))
    result = dict(state="refuted" if not live else "proposed" if len(live) == 1 else "ambiguous",
                  candidates=candidates, survivors=[w.model for w in live])
    if plan:
        result.update(discovery_probes.propose(spec["cases"], candidates, live, data, work.budget))
    return result


def search(spec, rows, holdout, budget, *, plan=True):
    if {r["source"] for r in rows}.intersection(r["source"] for r in holdout):
        raise ValueError("use fresh sources for holdout readings")
    work = _Work(budget)
    try:
        result = _discover(spec, rows, holdout, work, plan)
    except _Limit as exc:
        result = dict(state="limited", reason=str(exc))
    return dict(result, fit_count=len(rows), holdout_count=len(holdout), work=work.used)
