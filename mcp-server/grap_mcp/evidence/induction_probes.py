"""Choose fresh challenges, replay them twice and export only measured examples."""

from __future__ import annotations

from . import adequacy_search, state_rust
from .cargo_laws import MAX_CASES, MAX_LAWS, compile_laws
from .cargo_project import digest
from .distinguish import alternatives, answer_law, observe_candidates, observe_original
from .impact_campaign import save
from .induction_search import _applies, _table
from .state_product import MAX_US


def _known(tables, rows):
    """Include legal words beyond the training depth."""
    for state, edges in tables:
        for row in rows:
            edge = edges.get((state, row["event"], row["after_us"]))
            if edge is None:
                break
            state = edge["to"]
        else:
            return True
    return False


def _visits(law, rule):
    visits = {}
    for case in law["cases"]:
        history, entry = [], None
        for row in case["steps"]:
            if _applies(rule["scope"], row["from"], entry):
                key = tuple((s["event"], s["us"]) for s in history)
                visits[key] = history.copy()
            entry = row["from"], row["event"], row["after_us"]
            history.append({k: row[k] for k in ("event", "us", "after_us", "expect")})
    return [visits[k] for k in sorted(visits, key=lambda x: (len(x), x))]


def _fresh(law, rule, tables, seeds):
    """Try both interval edges and neighboring times on short and long histories."""
    visits = _visits(law, rule)
    if not visits:
        return
    lo, hi = rule["lo"], rule["hi"]
    delays = [lo, hi]
    for d in seeds:
        delays.extend([d + 1, d - 1, d])
    delays.append((lo + hi) // 2)
    selected = set()
    for i, delay in enumerate(dict.fromkeys(delays)):
        if not lo <= delay <= hi:
            continue
        for prefix in visits if i % 2 == 0 else reversed(visits):
            history = prefix.copy()
            now = history[-1]["us"] if history else 0
            for event, delta, expected in rule["lead"]:
                now += delta
                history.append(dict(event=event, after_us=delta, us=now, expect=expected))
            if now + delay > MAX_US or len(history) >= 16:
                continue
            probe = dict(history=history, event=rule["event"], after_us=delay, us=now + delay)
            rows = [*history, probe]
            key = tuple((r["event"], r["us"]) for r in rows)
            if key in selected or _known(tables, rows):
                continue
            selected.add(key)
            yield probe
            if len(selected) == 4:
                return
            break


def _last_delay(probe, excluded):
    """Keep the prefix fixed and stop before the first excluded later input."""
    events = [r["event"] for r in probe["history"]] + [probe["event"]]
    delays = [r["after_us"] for r in probe["history"]]
    end = probe["interval_us"][1]
    for cut in excluded:
        if cut["events"] == events and cut["delays"][:-1] == delays:
            delay = cut["delays"][-1]
            if delay is None or delay == probe["after_us"]:
                raise ValueError("the timing question overlaps an exclusion")
            if delay > probe["after_us"]:
                end = min(end, delay - 1)
    return end


def boundaries(comparison):
    if "probe" in comparison:
        yield comparison["probe"]
    if "last_probe" in comparison:
        yield comparison["last_probe"]


def challenges(result, law, laws, plans, answers, excluded, depth):
    """Coalesce identical Rust probes without merging their interpretation."""
    probes = result["probes"] = []
    ids = {}

    def add(probe):
        key = tuple((s["event"], s["us"], s.get("expect")) for s in [*probe["history"], probe])
        if key not in ids:
            ids[key] = len(probes) + 1
            probes.append({k: probe[k] for k in ("history", "event", "us", "after_us")})
            probes[-1].update(prefix=len(probe["history"]), number=ids[key])
        return ids[key]

    for claim in result["claims"]:
        if w := claim.get("witness"):
            w["probe"] = add(w)
    delays = {n: rows[-1].get("after_us", 0) for n, rows in answers}
    tables = [(l["model"]["initial"], _table(l["model"])) for l in laws]
    for rule in result["rules"]:
        seeds = [delays[n] for n in rule["rounds"]]
        rule["probes"] = [add(p) for p in _fresh(law, rule, tables, seeds)]
        rule["state"] = "modeled" if rule["probes"] else "no_fresh_case"

    # A successful guard can coexist with an entirely different unanswered deadline.
    by_rank = {p["rank"]: p for p in plans}
    comparisons = result["comparisons"] = []
    for plan in plans:
        if "variant_of" not in plan:
            continue
        pair = [by_rank[plan["variant_of"]], plan]
        record = dict(ranks=[p["rank"] for p in pair])
        comparison = adequacy_search.search(laws, pair, depth, interview=dict(excluded=excluded))
        record.update(state=comparison["state"], cells=comparison["cells"])
        if comparison["probes"]:
            probe, = comparison["probes"]
            start = probe["after_us"]
            end = _last_delay(probe, excluded)
            record.update(probe=add(probe), predicted=probe["predicted"], interval_us=[start, end])
            if end > start:
                record["last_probe"] = add(dict(probe, after_us=end, us=probe["us"] + end - start))
        comparisons.append(record)


def _require(probe, rank, value):
    actual = next((r.get("actual") for r in probe["responses"] if r["rank"] == rank), None)
    if actual != value:
        raise ValueError(f'Rust did not confirm probe {probe["number"]} twice on design #{rank}')


def _export(project, suite, links, law, result, folder):
    """Offer finite held-out examples separately from the symbolic rule."""
    for rule in result["rules"]:
        if not rule["probes"]:
            continue
        probes = [result["probes"][n - 1] for n in rule["probes"]]
        definitions = [l["definition"] for l in suite.laws.values()]
        total = sum(len(l["cases"]) for l in suite.laws.values()) + len(probes)
        if total > MAX_CASES or len(definitions) + len(probes) > MAX_LAWS:
            rule["export_issue"] = "The new cases would exceed the suite limits."
            continue
        for probe in probes:
            definitions.append(answer_law(law, probe["history"], probe, rule["expect"], suite.laws))
        path = folder / f'cases-{rule["number"]}.json'
        save(path, dict(version=1, project=project.package, laws=definitions))
        compile_laws(project, links, path)
        rule.update(examples=path.relative_to(suite.evidence).as_posix(), sha256=digest(path.read_bytes()),
                    cases=total)


def confirm(project, suite, links, law, plans, layout, path, result):
    """Withhold review recommendations on any missing or unstable required observation."""
    if not result["probes"]:
        return
    folder = suite.evidence / "experiments"
    observe_candidates(suite, project, law, path, [], plans, folder, result,
                       lambda base, plan: state_rust.implement(base, law["function"], layout, plan))
    probes = result["probes"]
    for claim in result["claims"]:
        if w := claim.get("witness"):
            _require(probes[w["probe"] - 1], w["rank"], w["actual"])
    for rule in result["rules"]:
        for n in rule["probes"]:
            for plan in plans:
                _require(probes[n - 1], plan["rank"], rule["expect"])
    for comparison in result["comparisons"]:
        for n in boundaries(comparison):
            probe = probes[n - 1]
            for rank, value in zip(comparison["ranks"], comparison["predicted"], strict=True):
                _require(probe, rank, value)
    observe_original(suite, project, folder / "original", result)
    original = result["original"].get("responses", [])
    for rule in result["rules"]:
        rule["original_disagrees"] = [n for n in rule["probes"] if original
                                      and original[n - 1].get("actual", rule["expect"]) != rule["expect"]]
        rule["original_unknown"] = [n for n in rule["probes"] if not original or "actual" not in original[n - 1]]
    _export(project, suite, links, law, result, folder)
    for n in sorted({n for c in result["comparisons"] for n in boundaries(c)}):
        probe = probes[n - 1]
        measured = [r for r in probe["responses"] if "actual" in r]
        option = dict(probe, responses=measured)
        prompt = f'What should {probe["event"]} return after {probe["after_us"]} us on this history?'
        probe["question"] = alternatives(suite, project, law, probe["history"], option, folder, prompt)
    for rule in result["rules"]:
        if rule["probes"]:
            rule["state"] = "review"
    for comparison in result["comparisons"]:
        if "probe" in comparison:
            comparison["state"] = "confirmed"
