"""Joint integer search for a periodic controller, its phase and a bound on execution jitter."""

from bisect import bisect_right
from collections import defaultdict

from . import clock_probe, clock_replay, signal_memory
from .state_product import MAX_US


MAX_WORK = 12_000_000
MAX_BANDS = 25_000
MAX_PERIODS = 100_000


class Budget:
    def __init__(self):
        self.remaining = MAX_WORK

    def charge(self, cost):
        self.remaining -= cost
        if self.remaining < 0:
            raise ValueError("clock search budget exhausted, narrow the period range or shorten the capture")


def _edges(captures):
    """A changed response requires at least one tick in (previous, current]."""
    for capture in captures:
        previous = None
        for row in capture.outputs:
            if row["level"] != (previous["level"] if previous else 0):
                yield dict(run=capture.run["id"], low_us=previous["us"] + 1 if previous else 0,
                           high_us=row["us"], before=previous["line"] if previous else None,
                           after=row["line"], level=row["level"])
            previous = row


def _periods(bounds, edges, jitter, budget):
    """Use a distant pair of edges to reject whole ranges of integer periods.

    Their nominal tick separation is an integer multiple nP. The two
    observations may realize opposite extremes of the deviation bound.
    """
    low, high = bounds
    if len(edges) < 2:
        return [(low, high)]
    left = min(edges, key=lambda e: e["high_us"])
    right = max(edges, key=lambda e: e["low_us"])
    lower = right["low_us"] - left["high_us"] - 2 * jitter
    upper = right["high_us"] - left["low_us"] + 2 * jitter
    if lower <= 0:
        return [(low, high)]
    first, last = (lower + high - 1) // high, upper // low
    if last - first > MAX_PERIODS:
        return [(low, high)]
    budget.charge(max(0, last - first + 1))
    result = []
    for n in range(last, first - 1, -1):
        a, b = max(low, (lower + n - 1) // n), min(high, upper // n)
        if a <= b:
            if result and result[-1][1] + 1 >= a:
                result[-1] = (result[-1][0], max(result[-1][1], b))
            else:
                result.append((a, b))
    return result


def _bound(edges, minimum_period, cap):
    """Find a pair that must share a nominal tick, without scanning all edge pairs.

    For a later interval ending at d, the earlier one must start strictly
    after d + 2J - Pmin. Among those, the earliest end gives the largest gap.
    """
    ordered = sorted(edges, key=lambda e: e["low_us"], reverse=True)
    index = 0
    earliest = best = None
    for late in sorted(edges, key=lambda e: e["high_us"], reverse=True):
        cutoff = late["high_us"] + 2 * cap - minimum_period
        while index < len(ordered) and ordered[index]["low_us"] > cutoff:
            row = ordered[index]
            if earliest is None or row["high_us"] < earliest["high_us"]:
                earliest = row
            index += 1
        if earliest is None or earliest["run"] == late["run"]:
            continue
        gap = late["low_us"] - earliest["high_us"]
        # A failed cap alone cannot certify larger bounds. Above that cap
        # the two edges might instead be explained by consecutive ticks.
        width = late["high_us"] - earliest["low_us"]
        if width + 2 * ((gap + 1) // 2 - 1) >= minimum_period:
            continue
        if gap > 0 and (best is None or gap >= best["gap_us"]):
            best = dict(early=earliest, late=late, gap_us=gap, minimum_us=(gap + 1) // 2)
    return best


def _phases(period, edges, jitter, budget):
    """Intersect circular phase intervals, keeping both sides when a residue wraps."""
    phases = [(0, period - 1)]
    for edge in edges:
        budget.charge(len(phases))
        first = max(0, edge["low_us"] - jitter)
        last = min(MAX_US, edge["high_us"] + jitter)
        if last - first + 1 >= period:
            continue
        a, b = first % period, last % period
        allowed = [(a, b)] if a <= b else [(0, b), (a, period - 1)]
        phases = [(max(x, u), min(y, v)) for x, y in phases for u, v in allowed if max(x, u) <= min(y, v)]
        if not phases:
            break
    return phases


def _cells(period, phases, points, jitter, budget):
    """Within a cell every tick window intersects exactly the same replay choices."""
    budget.charge(len(points))
    # Window endpoints cross an input change or a response boundary at b +/- jitter.
    # A nominal tick must also fit in the u64 time domain.
    cuts = {(MAX_US + 1) % period}
    for b in points:
        cuts.add((b + jitter) % period)
        if b >= jitter:
            cuts.add((b - jitter) % period)
    cuts = sorted(cuts)
    for low, high in phases:
        for i in range(bisect_right(cuts, low), bisect_right(cuts, high)):
            yield low, cuts[i] - 1
            low = cuts[i]
        yield low, high


def _matches(programs, rule, policy):
    support = {}
    for capture, schedule in programs:
        levels = clock_replay.score(capture, schedule, rule, policy)
        if levels is None:
            return None
        split = capture.run["split"]
        support[split] = support.get(split, 0) | levels
    return all(bits == 3 for bits in support.values())


def _sweep(clock, captures, edges, rules, jitter, budget, *, any_match=False):
    """An existence query may stop early. A published result always covers the entire domain."""
    phases_tested = cells = bands = 0
    kept = defaultdict(list)
    points = {b for c in captures for b in c.cuts if b}
    policies = {r["id"]: {k: signal_memory._action(r, e) for k, e in clock["events"].items()} for r in rules}
    ranges = _periods(clock["period_us"], edges, jitter, budget)
    if sum(b - a + 1 for a, b in ranges) > MAX_PERIODS:
        raise ValueError(f"more than {MAX_PERIODS} periods after edge filtering, narrow clock period_us")
    for start, stop in ranges:
        for period in range(start, stop + 1):
            phases = _phases(period, edges, jitter, budget)
            if not phases:
                continue
            phases_tested += sum(b - a + 1 for a, b in phases)
            for low, high in _cells(period, phases, points, jitter, budget):
                cells += 1
                programs = [(c, clock_replay.windows(c, period, low, jitter, budget)) for c in captures]
                work = sum(1 + sum(len(t.choices) for t in schedule) for _, schedule in programs)
                budget.charge(work * len(rules))
                for rule in rules:
                    key = rule["id"]
                    supported = _matches(programs, rule, policies[key])
                    if supported is None:
                        continue
                    if any_match:
                        return True
                    rows = kept[period, key]
                    if rows and rows[-1]["phase_us"][1] + 1 == low and rows[-1]["supported"] == supported:
                        rows[-1]["phase_us"][1] = high
                    else:
                        bands += 1
                        if bands > MAX_BANDS:
                            raise ValueError("too many compatible clock bands, add transitions or narrow period_us")
                        rows.append(dict(period_us=period, rule=key, phase_us=[low, high], supported=supported))
    if any_match:
        return False
    rows = [r for group in kept.values() for r in group]
    possible = sum(r["phase_us"][1] - r["phase_us"][0] + 1 for r in rows)
    supported = sum(r["phase_us"][1] - r["phase_us"][0] + 1 for r in rows if r["supported"])
    state = ("refuted" if not possible else "insufficient" if not supported else
             "single" if possible == 1 else "ambiguous")
    return dict(jitter_us=jitter, state=state, possible=possible, supported=supported,
                edge_clocks=phases_tested, cells=cells, periods=sorted({p for p, _ in kept}),
                rules=sorted({k for _, k in kept}, key=lambda k: int(k[1:])), bands=rows)


def _example(config, captures, rules, result, budget):
    """An illustrative compatible schedule, preferring forced evidence in both splits."""
    row = next((r for r in result["bands"] if r["supported"]), result["bands"][0])
    period, phase = row["period_us"], sum(row["phase_us"]) // 2
    rule = next(r for r in rules if r["id"] == row["rule"])
    runs = []
    for capture in captures:
        schedule = clock_replay.windows(capture, period, phase, result["jitter_us"], budget)
        runs.append(clock_replay.witness(capture, schedule, rule, config))
    return dict(period_us=period, phase_us=phase, rule=rule["id"], supported=row["supported"], runs=runs)


def _infer(config, captures, rules):
    clock = config["clock"]
    edges = list(_edges(captures))
    ordered = sorted(edges, key=lambda e: e["high_us"] - e["low_us"])
    budget = Budget()
    cap = clock["max_jitter_us"]
    envelope = _sweep(clock, captures, ordered, rules, cap, budget)
    bound = _bound(edges, clock["period_us"][0], cap)
    result = dict(state=envelope["state"], edges=edges, envelope=envelope, minimum_us=None, bound=bound)
    if not envelope["possible"]:
        return result
    # Possible histories are monotone in jitter. Forced evidence need not be.
    lo, hi = 0, cap
    while lo < hi:
        mid = (lo + hi) // 2
        if _sweep(clock, captures, ordered, rules, mid, budget, any_match=True):
            hi = mid
        else:
            lo = mid + 1
    tight = envelope if lo == cap else _sweep(clock, captures, ordered, rules, lo, budget)
    if bound and lo < bound["minimum_us"]:
        raise ValueError("the clock replay violates the transition timing bound")
    result["minimum_us"] = lo
    if lo != cap:
        result["tight"] = tight
    result["example"] = _example(config, captures, rules, tight, budget)
    return result


def analyze(recordings):
    """Keep the original training answer. The held-out check uses one common clock and controller."""
    config = recordings["config"]
    rules = signal_memory.hypotheses(config["clock"], config)
    train = [clock_replay.prepare(r, config) for r in recordings["runs"] if r["split"] == "train"]
    fit = _infer(config, train, rules)
    fit["probe"] = clock_probe.design(fit["envelope"], rules, config["clock"])
    report = dict(format="grap-signal-clock-v1", recordings=recordings, rules=rules, fit=fit, state=fit["state"])
    test = [clock_replay.prepare(r, config) for r in recordings["runs"] if r["split"] == "holdout"]
    if test and fit["envelope"]["possible"]:
        joint = _infer(config, train + test, rules)
        joint["observations"] = clock_probe.observations(fit["probe"], test)
        report.update(holdout=joint, state=joint["state"])
    return report
