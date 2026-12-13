"""Find small, out-of-model observations that separate otherwise successful resets."""

from __future__ import annotations

from collections import defaultdict
from itertools import combinations
import re

from . import generalize
from .cargo_laws import MAX_CASES, MAX_LAWS, rust_source
from .cargo_project import digest
from .impact_campaign import save
from .state_machine import compile_machine
from .state_trace import intervene


_SOURCE = "tests/grap_questions.rs"
_MARKER = "__grap_observation"


def _groups(values):
    groups = defaultdict(list)
    for rank, value in values:
        groups[value].append(rank)
    return [{"value": value, "ranks": ranks} for value, ranks in sorted(groups.items())]


def _splits(plans, steps):
    """Compare only aligned, already confirmed runs of the same legal input."""
    traces = {p["rank"]: p["correction"]["rows"] for p in plans}
    if any(len(rows) != len(steps) for rows in traces.values()):
        raise ValueError("candidate histories differ in length")
    for i, step in enumerate(steps):
        states = {}
        for rank, rows in traces.items():
            row = rows[i]
            if (row["event"], row["us"], row["actual"]) != (step["event"], step["us"], step["expect"]):
                raise ValueError("candidate observation does not match the confirmed replay")
            states[rank] = row["after"]
        first = next(iter(states.values()))
        if any(state.keys() != first.keys() for state in states.values()):
            raise ValueError("candidate fields changed")
        fields = {}
        for field in sorted(first):
            groups = _groups((rank, state[field]) for rank, state in states.items())
            if len(groups) > 1:
                fields[field] = groups
        if fields:
            yield dict(step=i + 1, us=step["us"], state=step["to"], fields=fields)


def _covered(laws, function):
    """Another supplied law on this method may already constrain this exact input."""
    known = defaultdict(set)
    for law in laws:
        if law["kind"] == "state_machine" and law["function"] == function and law["model"]["driver"] == "library":
            for case in law["cases"]:
                word = ()
                for row in case["steps"]:
                    word += ((row["event"], row["us"]),)
                    # Coverage alone excludes an input from discovery. Only a
                    # declared output can conflict with a proposed rule.
                    outputs = known[word]
                    if "expect" in row:
                        outputs.add(row["expect"])
    return known


def _probes(law, steps, splits, layout, known):
    """Borrow event/delay pairs and align their clocks to earlier input events."""
    model = law["model"]
    vocabulary = {(r["event"], r.get("after_us", 0)) for r in model["transitions"]}
    edges = {(r["from"], r["event"], r.get("after_us", 0)) for r in model["transitions"]}
    pending = []
    for split in splits:
        length, state, now = split["step"], split["state"], split["us"]
        if length >= model["depth"] or state in model["terminal"]:
            continue
        prefix = tuple((s["event"], s["us"]) for s in steps[:length])
        anchors = defaultdict(list)
        for event, delay in sorted(vocabulary):
            for i, (_, clock) in enumerate(prefix, 1):
                at = clock + delay
                if not now <= at < 2**64 or (state, event, at - now) in edges:
                    continue
                if prefix + ((event, at),) not in known:
                    anchors[event, at].append(dict(step=i, delay_us=delay))
        for (event, at), origins in anchors.items():
            reads = {r["field"] for r in layout["arms"][event]["reads"]}
            fields = sorted(reads & split["fields"].keys())
            # Prefer a direct reader and boundaries supported by several clock origins.
            order = (not fields, length, -len(origins), at, event)
            pending.append((order, dict(prefix=length, state=state, event=event, us=at,
                                        after_us=at - now, fields=fields, anchors=origins)))
    return [item for _, item in sorted(pending, key=lambda pair: pair[0])]


def _body(driver, steps, probe):
    """Check the supplied prefix. The final output has no oracle."""
    method = driver["method"]
    lines = [f'    let mut device = {driver["receiver"]}::default();']
    for row in steps:
        lines.append(f'    assert_eq!(device.{method}("{row["event"]}", {row["us"]}), {row["expect"]});')
    lines.append(f'    let actual: i32 = device.{method}("{probe["event"]}", {probe["us"]});')
    lines.append(f'    println!("{_MARKER} {probe["number"]} {probe["event"]} {probe["us"]} {{actual}}");')
    return "\n".join(lines) + "\n"


def _observation(raw, probe):
    lines = [s for s in raw.decode("utf-8", "replace").splitlines() if s.startswith(_MARKER)]
    prefix = f'{_MARKER} {probe["number"]} {probe["event"]} {probe["us"]} '
    if len(lines) != 1 or not lines[0].startswith(prefix):
        return None
    value = lines[0][len(prefix):]
    if re.fullmatch(r"0|-?[1-9][0-9]{0,9}", value) and -(2**31) <= int(value) < 2**31:
        return int(value)
    return None


def _response(probe, rank, pair, folder, evidence):
    logs = [(folder / t["log"]).relative_to(evidence).as_posix() for t in pair["trials"]]
    result = dict(logs=logs)
    if rank is not None:
        result["rank"] = rank
    if pair["state"] != "passed":
        return dict(result, reason="Probe or prefix did not pass twice.")
    a, b = [_observation((evidence / log).read_bytes(), probe) for log in logs]
    if a is None or a != b:
        return dict(result, reason="Missing, invalid or unstable observation.")
    return dict(result, actual=a)


def _select(probes, ranks):
    """Greedily separate the most remaining pairs, breaking ties by length and time."""
    unresolved = set(combinations(ranks, 2))
    choices = []
    for probe in probes:
        outputs = {r["rank"]: r["actual"] for r in probe["responses"] if "actual" in r}
        if outputs.keys() != set(ranks):
            continue
        separates = {(a, b) for a, b in unresolved if outputs[a] != outputs[b]}
        if separates:
            choices.append((probe, separates))
    selected = []
    while unresolved and choices:
        probe, pairs = min(choices, key=lambda c: (-len(c[1] & unresolved), c[0]["prefix"],
                                                   c[0]["us"], c[0]["number"]))
        if pairs.isdisjoint(unresolved):
            break
        unresolved -= pairs
        selected.append(probe)
    return selected, [list(pair) for pair in sorted(unresolved)]


def answer_law(law, steps, probe, expected, names):
    """A separate, single-history hypothesis. Never widen the original transition table."""
    rows = steps[:probe["prefix"]] + [dict(probe, expect=expected)]
    transitions = [{"from": f"s{i}", "to": f"s{i+1}", "event": row["event"],
                    "after_us": row["after_us"], "expect": row["expect"]} for i, row in enumerate(rows)]
    key = f'question_{probe["number"]}'
    while key in names:
        key += "_"
    return dict(id=key, kind="state_machine", requirement=law["requirement"],
                driver="library", depth=len(rows), initial="s0", terminal=[f"s{len(rows)}"],
                observations=law["model"].get("observations", {}), transitions=transitions)


def _question(suite, project, law, steps, probe, folder):
    prefix = " -> ".join(f'{r["event"]}@{r["us"]}' for r in steps[:probe["prefix"]])
    prompt = (f'After {prefix} (us), may {probe["event"]} occur {probe["after_us"]} us later '
              f'in state {probe["state"]}? If permitted, what must it return?')
    return alternatives(suite, project, law, steps, probe, folder, prompt)


def alternatives(suite, project, law, steps, probe, folder, prompt):
    """Keep each measured answer in a separate, optional input file."""
    groups = _groups((row["rank"], row["actual"]) for row in probe["responses"])
    definitions = [v["definition"] for v in suite.laws.values()]
    cases = sum(len(v["cases"]) for v in suite.laws.values())
    combined = len(definitions) < MAX_LAWS and cases < MAX_CASES
    names = {rule["id"] for rule in definitions}
    dest = folder / f'probe-{probe["number"]}'
    dest.mkdir()
    for group in groups:
        value = group["value"]
        option = answer_law(law, steps, probe, value, names)
        compile_machine(project, [law["function"]], option)
        path = dest / f"if-{value}.json"
        rules = [*definitions, option] if combined else [option]
        save(path, dict(version=1, project=project.package, laws=rules))
        group.update(law=path.relative_to(suite.evidence).as_posix(), sha256=digest(path.read_bytes()),
                     label=option["observations"].get(str(value)))
    return dict(probe=probe["number"], prompt=prompt, alternatives=groups, includes_suite=combined,
                cases=cases + 1 if combined else 1)


def observe_candidates(suite, project, law, path, steps, plans, folder, data, build):
    """Replay questions against exactly the source bytes previously checked for each plan."""
    if _SOURCE in project.files:
        raise ValueError(f"{_SOURCE} already exists")
    bodies = []
    for i, probe in enumerate(data["probes"], 1):
        probe.update(number=i, responses=[], test=f"grap_questions::probe_{i}")
        history = probe["history"] if "history" in probe else steps[:probe["prefix"]]
        bodies.append((f"probe_{i}", _body(law["driver"], history, probe)))
    source = rust_source(project.package, bodies)
    tests = [p["test"] for p in data["probes"]]
    base = project.with_test_sources({_SOURCE: source})
    if not set(tests) <= base.tests.keys():
        raise ValueError("unresolved observation test")
    dest = folder / _SOURCE
    dest.parent.mkdir(parents=True)
    dest.write_bytes(source)
    data.update(source=dest.relative_to(suite.evidence).as_posix(), source_sha256=digest(source), runs=[])
    for plan in plans:
        plain = build(base, plan)
        if plain.hashes[path] != plan["source_sha256"]:
            raise ValueError("the implementation changed since verification")
        run = dict(rank=plan["rank"], source_sha256=plan["source_sha256"])
        data["runs"].append(run)
        output = folder / f'rank-{plan["rank"]}'
        pairs = suite.run(plain, tests, output, run, observe=True)
        for probe in data["probes"]:
            response = _response(probe, plan["rank"], pairs[probe["test"]], output, suite.evidence)
            probe["responses"].append(response)


def observe_original(suite, project, folder, trial):
    """Compare the original build separately, without treating it as a certified design."""
    run = trial["original"] = dict(state="incomplete")
    try:
        source = (suite.evidence / trial["source"]).read_bytes()
        if digest(source) != trial["source_sha256"]:
            raise ValueError("the observation test changed before the original build")
        base = project.with_test_sources({_SOURCE: source})
        probes = trial["probes"]
        pairs = suite.run(base, [p["test"] for p in probes], folder, run, observe=True)
        rows = run["responses"] = [_response(p, None, pairs[p["test"]], folder, suite.evidence) for p in probes]
        if any("actual" not in row for row in rows):
            raise ValueError("the original build did not reproduce every prefix and observation twice")
        values = [row["actual"] for row in rows]
        run.update(state="measured", values=values,
                   matches=[rank for a in trial["answers"] if a["values"] == values for rank in a["ranks"]])
    except (ValueError, OSError) as exc:
        run["reason"] = str(exc)


def _execute(suite, project, law, layout, steps, plans, folder, data):
    observe_candidates(suite, project, law, layout["path"], steps, plans, folder, data,
                       lambda base, plan: intervene(base, layout, plan)[0])


def distinguish(suite, project, law, layout, steps, result, work, *, generalize_limit=None):
    """Look outside the model only on request, leaving every original verdict intact."""
    data = result["comparison"]
    plans = [p for p in result["candidates"] if p["state"] == "verified"]
    if len(plans) < 2:
        data.update(state="insufficient", reason="At least two verified resets are needed.")
        return
    try:
        folder = work / "comparison"
        splits = list(_splits(plans, steps))
        known = _covered(suite.laws.values(), law["function"])
        available = _probes(law, steps, splits, layout, known)
        probes = available[:data["limit"]]
        data.update(splits=splits, available=len(available), probes=probes, questions=[])
        if probes:
            _execute(suite, project, law, layout, steps, plans, folder, data)
        selected, tied = _select(probes, [p["rank"] for p in plans])
        data["questions"] = [_question(suite, project, law, steps, p, folder) for p in selected]
        failed = sum(any("actual" not in row for row in p["responses"]) for p in probes)
        data.update(unseparated=tied, inconclusive=failed)
        if not tied:
            data["state"] = "distinguished"
        elif selected:
            data["state"] = "partial"
        else:
            data["state"] = "incomplete" if failed else "unresolved"
        if tied:
            data["clarification"] = _clarification(splits, tied)
    except ValueError as exc:
        data.update(state="incomplete", reason=str(exc))
        return
    if generalize_limit and data["questions"]:
        full = suite.laws[law["test"]]
        folder = work / "generalization"
        try:
            trial = data["generalization"] = generalize.plan(full, data, steps, generalize_limit, known)
            _execute(suite, project, full, layout, steps, plans, folder, trial)
            generalize.assess(suite, project, full, data, steps, known, folder)
        except ValueError as exc:
            data.setdefault("generalization", {}).update(state="incomplete", reason=str(exc))


def _clarification(splits, tied):
    for split in splits:
        for field, groups in split["fields"].items():
            values = {rank: group["value"] for group in groups for rank in group["ranks"]}
            for a, b in tied:
                if values[a] != values[b]:
                    return (f'After step {split["step"]} in state {split["state"]}, does {field} need a specific '
                            f'value ({values[a]} or {values[b]})? If so, which public observation should expose it?')
    return "Which additional event or public observation should distinguish these implementations?"


def record_questions(graph, parent, data):
    comparison = data.get("comparison", {})
    for question in comparison.get("questions", []):
        probe = comparison["probes"][question["probe"] - 1]
        node = question["node"] = graph.add_node(question["prompt"], "RequirementQuestion")
        graph.add_edge(parent, node, 1.0, dict(role="asks", event=probe["event"], state=probe["state"],
                                               us=str(probe["us"]), probe=probe["number"]))
        for group in question["alternatives"]:
            for rank in group["ranks"]:
                plan = data["candidates"][rank - 1]
                graph.add_edge(plan["node"], node, 1.0, dict(role="predicts", actual=group["value"],
                                                           rank=rank, hypothesis_sha256=group["sha256"]))
    generalize.record_rules(graph, data)
