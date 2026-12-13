"""Challenge state-dependent response hypotheses without changing the source laws."""

from __future__ import annotations

from collections import defaultdict
from itertools import zip_longest

from .cargo_laws import MAX_CASES
from .cargo_project import digest
from .impact_campaign import save
from .state_machine import compile_machine


_MAX_TIME = 2**64 - 1


def _word(steps):
    return tuple((s["event"], s["us"]) for s in steps)


def _visits(law, state):
    """Only prefixes with space for one more modeled input count, including startup."""
    paths = {}
    for case in law["cases"]:
        for i, row in enumerate(case["steps"]):
            if row["from"] == state:
                prefix = case["steps"][:i]
                paths[_word(prefix)] = prefix
    return paths


def _delays(model, event, seeds):
    boundaries = set(seeds)
    boundaries.update(r.get("after_us", 0) for r in model["transitions"] if r["event"] == event)
    grid = {0} | {d + delta for d in boundaries for delta in (-1, 0, 1) if 0 <= d + delta <= _MAX_TIME}
    return sorted(grid, key=lambda d: (d not in seeds, min(abs(d - s) for s in seeds), d))


def _inputs(state, event, visits, delays):
    for delay in delays:
        for history in visits:
            at = (history[-1]["us"] if history else 0) + delay
            if at <= _MAX_TIME:
                yield dict(state=state, event=event, history=history, after_us=delay, us=at)


def _targets(law, comparison, steps):
    """Questions about the same state and event share one measurement grid."""
    related = defaultdict(list)
    for question in comparison["questions"]:
        probe = comparison["probes"][question["probe"] - 1]
        related[probe["state"], probe["event"]].append(probe)
    for (state, event), seeds in sorted(related.items()):
        paths = _visits(law, state)
        focus = {_word(steps[:s["prefix"]]) for s in seeds}
        if not focus <= paths.keys():
            raise ValueError("the question is outside the expanded legal histories")
        visits = [paths[k] for k in sorted(paths, key=lambda k: (k not in focus, len(k), k))]
        delays = _delays(law["model"], event, {s["after_us"] for s in seeds})
        yield state, event, visits, delays, seeds


def plan(law, comparison, steps, limit, known):
    """Distribute a bounded number of unique executions across the open questions."""
    streams, rules = [], []
    for state, event, visits, delays, seeds in _targets(law, comparison, steps):
        streams.append(_inputs(state, event, visits, delays))
        # A different model on the same public method may already prescribe an output.
        words = {_word(history) for history in visits}
        prescribed = defaultdict(set)
        for word, values in known.items():
            if word[-1][0] == event and word[:-1] in words:
                delay = word[-1][1] - (word[-2][1] if len(word) > 1 else 0)
                prescribed[delay].update(values)
        scopes = defaultdict(list)
        for seed in seeds:
            for expected in sorted({r["actual"] for r in seed["responses"]}):
                scopes[seed["after_us"], expected].append(seed["number"])
                scopes[None, expected].append(seed["number"])
        for (fixed, expected), questions in scopes.items():
            sampled = [fixed] if fixed is not None else sorted(delays)
            conflict = sorted(d for d in sampled if prescribed.get(d, set()) - {expected})
            overflow = sum(bool(h) and h[-1]["us"] + d > _MAX_TIME for h in visits for d in sampled)
            label = law["model"].get("observations", {}).get(str(expected))
            rules.append(dict(number=len(rules) + 1, questions=questions, state=state, event=event,
                              scope="same_delay" if fixed is not None else "state", expect=expected, label=label,
                              delays_us=sampled, histories=len(visits), total=len(visits) * len(sampled),
                              overflow=overflow, conflicts=conflict))
    probes = []
    for batch in zip_longest(*streams):
        for probe in batch:
            if probe is not None:
                probes.append(probe)
                if len(probes) == limit:
                    return dict(limit=limit, probes=probes, rules=rules)
    return dict(limit=limit, probes=probes, rules=rules)


def _check_repeats(probes, comparison, steps, known):
    """Require fresh measurements to agree with earlier runs of an identical input."""
    previous = {}
    for seed in comparison["probes"]:
        key = _word(steps[:seed["prefix"]]) + ((seed["event"], seed["us"]),)
        previous[key] = {r["rank"]: r.get("actual") for r in seed["responses"]}
    for probe in probes:
        key = _word(probe["history"]) + ((probe["event"], probe["us"]),)
        for response in probe["responses"]:
            if "actual" not in response:
                continue
            actual = response["actual"]
            if ((key in previous and previous[key].get(response["rank"]) != actual)
                    or (known.get(key) and known[key] != {actual})):
                response["observed"] = response.pop("actual")
                response["reason"] = "Different or unconfirmed result on an earlier run of the same input."


def _evaluate(rule, probes, ranks, comparison, steps):
    """One stable mismatch refutes a rule. Support requires every cell in its grid."""
    delays = set(rule["delays_us"])
    trials = [p for p in probes if p["state"] == rule["state"] and p["event"] == rule["event"]
              and p["after_us"] in delays]
    rule.update(tested=len(trials), evaluations=[])
    if rule["conflicts"]:
        rule["verdict"] = "conflict"
        return
    seeds = [comparison["probes"][i - 1] for i in rule["questions"]]
    anchors = [(_word(steps[:s["prefix"]]), s["after_us"]) for s in seeds]

    def distance(probe):
        word = _word(probe["history"])
        return min((word != anchor, abs(probe["after_us"] - delay), len(word), probe["us"], probe["number"])
                   for anchor, delay in anchors)

    ordered = sorted(trials, key=distance)
    failures = {rank: [] for rank in ranks}
    matches = dict.fromkeys(ranks, 0)
    for probe in ordered:
        mismatches = set()
        for row in probe["responses"]:
            rank = row["rank"]
            if "actual" not in row:
                continue
            if row["actual"] == rule["expect"]:
                matches[rank] += 1
            else:
                mismatches.add(rank)
                failures[rank].append(probe["number"])
        if mismatches == set(ranks):
            rule.setdefault("common_witness", probe["number"])
    for rank in ranks:
        failed = failures[rank]
        unknown = rule["total"] - matches[rank] - len(failed)
        assessment = dict(rank=rank, matched=matches[rank], mismatched=len(failed), unknown=unknown)
        if failed:
            assessment.update(state="refuted", witness=failed[0])
        else:
            assessment["state"] = "inconclusive" if unknown else "fits"
        rule["evaluations"].append(assessment)
    states = {v["state"] for v in rule["evaluations"]}
    if states == {"refuted"}:
        rule["verdict"] = "none_fit"
    else:
        rule["verdict"] = "supported" if "fits" in states else "inconclusive"


def _extend(model, rule):
    """Allow a final observation from this state, retaining every existing continuation."""
    states = {model["initial"], *(r["to"] for r in model["transitions"])}
    end = next(f"observed_{i}" for i in range(len(states) + 1) if f"observed_{i}" not in states)
    transitions = list(model["transitions"])
    existing = {r.get("after_us", 0): r["expect"] for r in transitions
                if r["from"] == rule["state"] and r["event"] == rule["event"]}
    for delay in rule["delays_us"]:
        if delay in existing:
            if existing[delay] != rule["expect"]:
                raise ValueError("candidate conflicts with an existing transition")
            continue
        transitions.append({"from": rule["state"], "event": rule["event"], "after_us": delay,
                            "to": end, "expect": rule["expect"]})
    return dict(model, transitions=transitions, terminal=[*model["terminal"], end])


def _export(suite, project, law, rule, folder):
    try:
        model = _extend(law["model"], rule)
        cases, _ = compile_machine(project, [law["function"]], model)
        total = len(cases) + sum(len(v["cases"]) for k, v in suite.laws.items() if k != law["test"])
        if total > MAX_CASES:
            raise ValueError(f"expanded suite exceeds {MAX_CASES} cases")
    except ValueError as exc:
        rule["export_issue"] = str(exc)
        return
    definitions = [model if k == law["test"] else v["definition"] for k, v in suite.laws.items()]
    path = folder / f'rule-{rule["number"]}.json'
    save(path, dict(version=1, project=project.package, laws=definitions))
    rule.update(law=path.relative_to(suite.evidence).as_posix(), sha256=digest(path.read_bytes()), cases=total)


def assess(suite, project, law, comparison, steps, known, folder):
    data = comparison["generalization"]
    probes = data["probes"]
    _check_repeats(probes, comparison, steps, known)
    ranks = [r["rank"] for r in data["runs"]]
    for rule in data["rules"]:
        _evaluate(rule, probes, ranks, comparison, steps)
        if not rule["conflicts"]:
            _export(suite, project, law, rule, folder)
    incomplete = any(r["tested"] < r["total"] for r in data["rules"])
    inconclusive = sum(any("actual" not in r for r in p["responses"]) for p in probes)
    data.update(state="incomplete" if incomplete or inconclusive else "complete", inconclusive=inconclusive)


def record_rules(graph, data):
    comparison = data.get("comparison", {})
    questions = {q["probe"]: q["node"] for q in comparison.get("questions", [])}
    trial = comparison.get("generalization", {})
    observations = {}
    for rule in trial.get("rules", []):
        if "verdict" not in rule:
            continue
        label = f'{rule["state"]} / {rule["event"]} = {rule["expect"]} / {rule["scope"]}'
        node = rule["node"] = graph.add_node(label, "CandidateRule")
        for number in rule["questions"]:
            graph.add_edge(questions[number], node, 1.0, dict(role="generalizes", scope=rule["scope"],
                                                            verdict=rule["verdict"], tested=rule["tested"],
                                                            total=rule["total"], expected=rule["expect"]))
        for result in rule["evaluations"]:
            rank = result["rank"]
            target = data["candidates"][rank - 1]["node"]
            graph.add_edge(node, target, 1.0, dict(role="assesses", **result))
            for number in sorted({rule.get("common_witness"), result.get("witness")} - {None}):
                key = number, rank
                if key not in observations:
                    p = trial["probes"][number - 1]
                    response = next(r for r in p["responses"] if r["rank"] == rank)
                    word = " -> ".join(f'{r["event"]}@{r["us"]}' for r in [*p["history"], p])
                    obs = observations[key] = response["node"] = graph.add_node(word, "ProbeObservation")
                    graph.add_edge(obs, target, 1.0, dict(role="observed_on", actual=response["actual"], rank=rank,
                                                         log=response["logs"][0], repeat=response["logs"][1]))
                graph.add_edge(node, observations[key], 1.0, dict(role="refuted_by", probe=number,
                                                                shared=number == rule.get("common_witness")))
