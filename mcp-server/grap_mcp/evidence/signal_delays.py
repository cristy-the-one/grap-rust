"""Evaluate fixed-delay Boolean explanations on asynchronous, partially known signals."""

from bisect import bisect_left
from collections import defaultdict
from functools import lru_cache
from itertools import combinations, product

from . import adequacy_search
from .signal_capture import RESPONSE


# Bound comparisons independently of the size of the microsecond window.
MAX_OVERLAPS = 2_000_000
_NEGATE = str.maketrans("01", "10")


def _rules(names):
    for name in names:
        yield [name], "01", name
        yield [name], "10", f"NOT {name}"
    # Truth table order 00, 01, 10, 11. Only functions sensitive to both inputs.
    for a, b in combinations(names, 2):
        for table, op in (("0001", "AND"), ("0111", "OR"), ("0110", "XOR"),
                          ("0010", "AND NOT"), ("0100", "AND NOT")):
            left, right = (b, a) if table == "0100" else (a, b)
            text = f"{left} {op} {right}"
            yield [a, b], table, text
            yield [a, b], table.translate(_NEGATE), f"NOT ({text})"


@lru_cache(maxsize=256)
def _evaluate(table, levels):
    """Return a value only if every completion of the unknown bits agrees."""
    domains = [(0, 1) if x is None else (x,) for x in levels]
    values = {int(table[bits[0] if len(bits) == 1 else 2 * bits[0] + bits[1]]) for bits in product(*domains)}
    return values.pop() if len(values) == 1 else None


def _segments(samples, gap):
    """Inclusive known regions. A change does not locate the edge between samples."""
    regions = []
    previous = None
    for sample in samples:
        at, bit = sample["us"], sample["level"]
        if bit is not None:
            if previous == bit and at - regions[-1][1] <= gap:
                regions[-1][1] = at
            else:
                regions.append([at, at, bit])
        previous = bit
    return regions


def _timeline(rule, regions):
    """A truth value can stay determined while one of the inputs is unknown."""
    changes = defaultdict(dict)
    for name in rule["inputs"]:
        for low, high, value in regions[name]:
            changes[low][name] = value
            changes[high + 1][name] = None
    times = sorted(changes)
    values, spans = {}, []
    for at, until in zip(times, times[1:]):
        values.update(changes[at])
        bit = _evaluate(rule["table"], tuple(values.get(k) for k in rule["inputs"]))
        if bit is not None:
            if spans and spans[-1][2] == bit and spans[-1][1] == at - 1:
                spans[-1][1] = until - 1
            else:
                spans.append([at, until - 1, bit])
    return spans


def _append(ranges, low, high):
    if ranges and low == ranges[-1][1] + 1:
        ranges[-1][1] = high
    else:
        ranges.append([low, high])


def _intersect(left, right):
    result = []
    i = j = 0
    while i < len(left) and j < len(right):
        a, b = left[i]
        c, d = right[j]
        if max(a, c) <= min(b, d):
            _append(result, max(a, c), min(b, d))
        if b < d:
            i += 1
        else:
            j += 1
    return result


def _prepare(runs, config):
    for run in runs:
        inputs = {k: _segments(run["samples"][k], config["signals"][k]["max_gap_us"]) for k in config["inputs"]}
        outputs = [r for r in run["samples"][RESPONSE] if r["level"] is not None]
        yield run, inputs, outputs


def _sources(run, names, when, config):
    """Cite the exact sample or both endpoints bracketing the selected time."""
    refs = []
    for name in names:
        rows = run["samples"][name]
        pos = bisect_left(rows, when, key=lambda r: r["us"])
        if pos < len(rows) and rows[pos]["us"] == when:
            pair = [rows[pos]]
        elif 0 < pos < len(rows):
            pair = rows[pos - 1:pos + 1]
        else:
            pair = []
        known = (pair and pair[0]["level"] == pair[-1]["level"]
                 and pair[-1]["us"] - pair[0]["us"] <= config["signals"][name]["max_gap_us"])
        refs.append(dict(signal=name, level=pair[0]["level"] if known else None, lines=[r["line"] for r in pair]))
    return refs


def _witness(rule, run, sample, delay, predicted, config):
    when = sample["us"] - delay
    refs = _sources(run, rule["inputs"], when, config)
    if _evaluate(rule["table"], tuple(ref["level"] for ref in refs)) != predicted:
        raise ValueError("the cited samples do not reproduce the prediction")
    return dict(run=run["id"], line=sample["line"], us=sample["us"], delay_us=delay,
                predicted=predicted, observed=sample["level"], inputs=refs)


def _collect(rule, prepared, window, budget):
    """Each known input region [a,b] gives the exact delay band [t-b,t-a] at output t."""
    start, stop = window
    changes = defaultdict(lambda: [0, 0, 0])
    changes[start] = [0, 0, 0]
    changes[stop + 1] = [0, 0, 0]
    exclusions = {}
    for run, regions, outputs in prepared:
        spans = _timeline(rule, regions)
        ends = [s[1] for s in spans]
        for sample in outputs:
            t, bit = sample["us"], sample["level"]
            i = bisect_left(ends, t - stop)
            while i < len(spans) and spans[i][0] <= t - start:
                budget[0] -= 1
                if budget[0] < 0:
                    raise ValueError("too many overlapping signal regions, narrow the delay range or capture")
                a, b, predicted = spans[i]
                lo, hi = max(start, t - b), min(stop, t - a)
                column = bit if predicted == bit else 2
                changes[lo][column] += 1
                changes[hi + 1][column] -= 1
                if column == 2 and (lo not in exclusions or exclusions[lo][0] < hi):
                    exclusions[lo] = (hi, run, sample, predicted)
                i += 1
    return changes, exclusions


def _counterexamples(rule, exclusions, domain, config):
    """Cover the excluded delays with observed disagreements, preferring the longest reach."""
    candidates = sorted(exclusions.items())
    i = 0
    best_end, best = -1, None
    refs = []
    for start, stop in domain:
        cursor = start
        while cursor <= stop:
            while i < len(candidates) and candidates[i][0] <= cursor:
                _, entry = candidates[i]
                if entry[0] > best_end:
                    best_end, best = entry[0], entry
                i += 1
            if best_end < cursor:
                if i == len(candidates) or candidates[i][0] > stop:
                    break
                cursor = candidates[i][0]
                continue
            end, run, sample, predicted = best
            ref = _witness(rule, run, sample, cursor, predicted, config)
            ref["excluded_us"] = [cursor, min(stop, end)]
            refs.append(ref)
            cursor = end + 1
    return refs


def _score(rule, prepared, config, budget, training=None):
    window = config["delay_us"]
    domain = training["possible_us"] if training else [window]
    changes, exclusions = _collect(rule, prepared, window, budget)
    possible, supported = [], []
    coverage = []
    counts = [0, 0, 0]
    positions = sorted(changes)
    for low, end in zip(positions, positions[1:]):
        counts = [n + delta for n, delta in zip(counts, changes[low])]
        if counts[2] == 0:
            coverage.append((low, end - 1, counts[0] + counts[1]))
            _append(possible, low, end - 1)
            if counts[0] and counts[1]:
                _append(supported, low, end - 1)
    possible = _intersect(possible, domain)
    supported = _intersect(supported, training["supported_us"] if training else domain)
    state = "supported" if supported else "unresolved" if possible else "refuted"
    result = dict(state=state, possible_us=possible, supported_us=supported,
                  counterexamples=_counterexamples(rule, exclusions, domain, config))
    if possible:
        # Illustrate one surviving delay with the most comparable samples.
        # This tie-break never removes any alternatives.
        allowed = supported or possible
        i = 0
        most = -1
        for low, high, matched in coverage:
            while i < len(allowed) and allowed[i][1] < low:
                i += 1
            if i < len(allowed) and allowed[i][0] <= high and matched > most:
                delay, most = max(low, allowed[i][0]), matched
        hits, missing, examples = [0, 0], 0, []
        for run, _, outputs in prepared:
            for sample in outputs:
                at = sample["us"] - delay
                refs = _sources(run, rule["inputs"], at, config)
                level = _evaluate(rule["table"], tuple(ref["level"] for ref in refs))
                if level is None:
                    missing += 1
                    continue
                if level != sample["level"]:
                    raise ValueError("delay sweep disagrees with concrete replay")
                if not hits[level]:
                    examples.append(_witness(rule, run, sample, delay, level, config))
                hits[level] += 1
        if sum(hits) != most:
            raise ValueError("coverage disagrees with source replay")
        result["replay"] = dict(delay_us=delay, matched=hits, unknown=missing, examples=examples)
    return result


def _experiments(config, survivors):
    """Minimum set of constant input assignments distinguishing every remaining Boolean rule."""
    names = config["inputs"]
    pairs = list(combinations(range(len(survivors)), 2))
    if not pairs:
        return []
    choices, masks = [], []
    for assignment in product((0, 1), repeat=len(names)):
        values = dict(zip(names, assignment))
        outputs = [_evaluate(r["table"], tuple(values[k] for k in r["inputs"])) for r in survivors]
        split = sum(1 << i for i, (a, b) in enumerate(pairs) if outputs[a] != outputs[b])
        if split and split not in masks:
            masks.append(split)
            predictions = {r["id"]: out for r, out in zip(survivors, outputs)}
            choices.append(dict(levels=values, hold_us=config["delay_us"][1], predicted=predictions))
    selected = adequacy_search._minimum(masks, (1 << len(pairs)) - 1)
    return [dict(choices[index], id=f"P{i}") for i, index in enumerate(selected, 1)]


def _observations(trials, prepared, config):
    """A held-out sample realizes a trial only when every input is known over the entire window."""
    names = config["inputs"]
    keys = {tuple(t["levels"][k] for k in names): t["id"] for t in trials}
    results = {t["id"]: [] for t in trials}
    low, high = config["delay_us"]
    for run, regions, outputs in prepared:
        ends = {k: [r[1] for r in regions[k]] for k in names}
        for sample in outputs:
            values = []
            for name in names:
                i = bisect_left(ends[name], sample["us"] - low)
                spans = regions[name]
                if i == len(spans) or spans[i][0] > sample["us"] - high:
                    break
                values.append(spans[i][2])
            if key := keys.get(tuple(values)):
                results[key].append(dict(run=run["id"], line=sample["line"],
                                         us=sample["us"], observed=sample["level"]))
    return results


def _summary(scores):
    supported = [k for k, s in scores.items() if s["state"] == "supported"]
    possible = [k for k, s in scores.items() if s["possible_us"]]
    state = ("refuted" if not possible else "insufficient" if not supported else
             "ambiguous" if len(possible) > 1 else "single")
    return dict(state=state, supported=supported, possible=possible, scores=scores)


def analyze(recordings):
    """Freeze rules, compatible delays and separating assignments before holdout evaluation."""
    config = recordings["config"]
    training = list(_prepare([r for r in recordings["runs"] if r["split"] == "train"], config))
    rules = [dict(id=f"H{i}", inputs=names, table=table, expression=expr)
             for i, (names, table, expr) in enumerate(_rules(config["inputs"]), 1)]
    budget = [MAX_OVERLAPS]
    scores = {r["id"]: _score(r, training, config, budget) for r in rules}
    fit = _summary(scores)
    survivors = [r for r in rules if r["id"] in fit["possible"]]
    trials = _experiments(config, survivors)
    report = dict(format="grap-signal-delays-v1", recordings=recordings, rules=rules,
                  fit=fit, experiments=trials, state=fit["state"])
    test = [r for r in recordings["runs"] if r["split"] == "holdout"]
    if test and survivors:
        validation = list(_prepare(test, config))
        budget = [MAX_OVERLAPS]
        narrowed = {r["id"]: _score(r, validation, config, budget, scores[r["id"]]) for r in survivors}
        result = _summary(narrowed)
        result["observations"] = _observations(trials, validation, config)
        report.update(holdout=result, state=result["state"])
    return report
