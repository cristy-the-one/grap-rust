"""Independent checks for the entire depth-four restart timer interview."""

from bisect import bisect_right
from collections import defaultdict
from itertools import product
import json
import random
import subprocess

from grap_mcp.evidence import joint_policy, joint_search, state_certificate, state_inference, state_product, state_rust
from grap_mcp.evidence.cargo_project import CargoProject
from .test_cargo_impact import cargo
from .test_joint import _population
from .test_state_machine import METHOD, _cli, _compile, timer  # noqa: F401


def _tree():
    laws, codes, pool = _population()
    first = joint_search.search(laws, codes, pool, [], 4, {})
    _, nodes = joint_policy.build(first, laws, laws[0], codes, [], 4, 31)
    return laws[0]["model"], codes, pool, nodes


def _patterns(codes):
    # A previous sample can be dropped. It never writes the register.
    assert all(c["actions"]["sample"] == "keep" for c in codes.values())
    for n in range(4):
        for prefix in product(("arm", "pulse", "disarm"), repeat=n):
            clocks = {}
            for rank, code in codes.items():
                ref = 0 if code["family"] == "u64" else None
                for i, event in enumerate(prefix, 1):
                    action = code["actions"][event]
                    if action == "stamp" or (action == "refresh" and ref is not None):
                        ref = i
                    elif action == "clear":
                        ref = None
                clocks[rank] = ref
            yield tuple(clocks.items())


def _warning_counts(pattern, population):
    """Bit k means k programs can warn for the same input word.

    Ages of successive writes are nonincreasing. At age a, extend any
    assignment where the preceding write was at least that old. Ages above
    100 are equivalent to 100 for these six timers.
    """
    stamps = defaultdict(list)
    for rank, ref in pattern:
        if ref is not None:
            stamps[ref].extend(population[rank])
    counts = [1] * 101
    for _, cutoffs in sorted(stamps.items()):
        cutoffs.sort()
        possible = 0
        for age in range(100, -1, -1):
            possible |= counts[age]
            counts[age] = possible << bisect_right(cutoffs, age)
    result = 0
    for mask in counts:
        result |= mask
    return result


def _check_splits(codes, nodes):
    """Compare every question to all reachable quiet, warning and idle counts."""
    patterns = set(_patterns(codes))
    exceptions = []

    def check(i):
        node = nodes[i]
        if "branches" not in node:
            family, = node["structures"]
            return [(family["rank"], family["ranges"]["sample"][0])]
        groups = {int(value): check(child) for value, child in node["branches"].items()}
        programs = [program for group in groups.values() for program in group]
        population = defaultdict(list)
        for rank, cutoff in programs:
            population[rank].append(cutoff)
        reachable = defaultdict(int)
        for pattern in patterns:
            idle = sum(len(population[rank]) for rank, ref in pattern
                       if ref is None and codes[rank]["outputs"]["sample"]["absent"] == -7)
            reachable[idle] |= _warning_counts(pattern, population)
        n = len(programs)
        assert reachable[len(groups.get(-7, []))] & (1 << len(groups.get(1, [])))
        best = min(max(idle, k, n - idle - k) for idle, mask in reachable.items()
                   for k in range(n - idle + 1) if mask & (1 << k))
        assert max(map(len, groups.values())) == best
        if best > (n + 1) // 2:
            exceptions.append((n, best))
        return programs

    assert len(set(check(0))) == nodes[0]["remaining"]
    return exceptions


def test_each_split_is_optimal_over_all_timer_histories():
    _, codes, _, nodes = _tree()
    assert _check_splits(codes, nodes) == [(34, 18), (34, 18)]


# One offline build. The driver receives no cutoff, rank or expected leaf.
# Recreate the timer on every question and follow only its observed response.
_DRIVER = """
type Step = Box<dyn FnMut(&str, u64) -> i32>;
type History = &'static [(&'static str, u64, i32)];
fn run(unit: usize, history: History) -> Step {
    let mut step = new_timer(unit);
    for &(event, us, expected) in history {
        assert_eq!(step(event, us), expected);
    }
    step
}
fn main() {
    for unit in 0..COUNT {
        for &case in CASES {
            drop(run(unit, case));
        }
        let mut i = 0;
        while let Some((history, us, branches)) = QUESTIONS[i] {
            let actual = run(unit, history)("sample", us);
            i = branches.iter().find(|(value, _)| *value == actual).expect("unknown response").1;
        }
        println!("{i}");
    }
}
"""


def _history(steps):
    return "&[" + ",".join(f'("{s["event"]}",{s["us"]},{s["expect"]})' for s in steps) + "]"


@cargo
def test_rust_identifies_all_timers_twice(timer, tmp_path):
    model, codes, pool, nodes = _tree()
    law, _ = _compile(timer, model)
    assert len(law["cases"]) == 81 and nodes[0]["remaining"] == 539
    _identify(timer, tmp_path, law["cases"], codes, pool, nodes)


@cargo
def test_rust_identifies_all_recovered_timers_after_a_third_output(timer, tmp_path):
    laws, codes, pool = _population()
    q = joint_search.search(laws, codes, pool, [], 4, {})["question"]
    assert not joint_search.narrow(pool, q, -7)
    laws = joint_policy.extend(laws, laws[0], q, -7)
    examples = [_compile(timer, law["model"])[0] for law in laws]
    proposed = state_inference.infer(examples, 8)
    assert proposed["fits"] == 12
    # One of the eight attempts is spent discovering the delayed failure.
    first = state_product.explore(laws[0]["model"], proposed["candidates"][0], 4096)
    assert first["state"] == "counterexample" and len(first["steps"]) == 92
    extra = dict(cases=[dict(steps=first["steps"])])
    refined = state_inference.infer([*examples, extra], 8)
    tables = {law["model"]["id"]: law["model"] for law in laws}
    docs = {}
    for rank, plan in enumerate(refined["candidates"][:7], 9):
        code = state_certificate.program(plan)
        proofs = {k: state_product.explore(model, code, 4096)["invariant"] for k, model in tables.items()}
        docs[rank] = dict(controller=code, invariants=proofs)
    codes = {k: d["controller"] for k, d in docs.items()}
    pool = joint_search.families(docs, tables)
    first = joint_search.search(laws, codes, pool, [], 4, {})
    assert first["remaining"] == 630
    assert [(c["value"], c["remaining"]) for c in first["question"]["choices"]] == [(-7, 180), (0, 225), (1, 225)]
    report, nodes = joint_policy.build(first, laws, laws[0], codes, [], 4, 30)
    assert report["histogram"] == {"6": 6, "7": 96, "8": 320, "9": 208}
    assert report["state"] == "complete" and not report["optimal"]
    _check_splits(codes, nodes)
    cases = [case for law in examples for case in law["cases"]]
    assert len(cases) == 82
    _identify(timer, tmp_path, [*cases, *extra["cases"]], codes, pool, nodes)


@cargo
def test_rust_identifies_all_multi_region_timers_after_a_model_gap(timer, tmp_path):
    laws, codes, pool = _population()
    for answer in (0, -7):
        q = joint_search.search(laws, codes, pool, [], 4, {})["question"]
        pool = joint_search.narrow(pool, q, answer)
        laws = joint_policy.extend(laws, laws[0], q, answer)
    assert pool == []
    rules = dict(version=1, project="timer", laws=[law["model"] for law in laws])
    (timer / "rules.json").write_text(json.dumps(rules))
    out = tmp_path / "search"
    report = _cli(timer, out, "--timed", code=1)
    assert state_inference.infer(list(report["laws"].values()), 8)["state"] == "no_fit"
    plans = report["synthesis"][0]["candidates"]
    docs = {p["rank"]: json.loads((out / "evidence" / p["proof"]["certificate"]).read_bytes())
            for p in plans if p["state"] == "verified"}
    failures = [p["proof"]["counterexample"] for p in plans if p["state"] == "refuted"]
    assert [len(ex["steps"]) for ex in failures] == [32, 47, 33, 33, 63, 92]
    codes = {k: doc["controller"] for k, doc in docs.items()}
    pool = joint_search.families(docs, {m["id"]: m for m in rules["laws"]})
    assert [f["remaining"] for f in pool] == [2025, 2025]
    first = joint_search.search(laws, codes, pool, [], 4, {})
    assert first["question"]["worst_case"] == 2025
    policy, nodes = joint_policy.build(first, laws, laws[0], codes, [], 4, 29)
    assert policy["optimal"] and policy["worst_case"] == policy["lower_bound"] == 13
    assert policy["timing_bound"] == dict(rank=7, intervals=12, rival=3, depth=13)
    assert policy["histogram"] == {"11": 722, "12": 1976, "13": 1352}
    for _, _, program in joint_policy.programs(codes, pool):
        for model in rules["laws"]:
            proof = state_product.explore(model, program, 4096)
            state_certificate.check_invariant(model, program, proof["invariant"])
    cases = [case for law in report["laws"].values() for case in law["cases"]]
    assert len(cases) == 83
    _identify(timer, tmp_path, [*cases, *failures], codes, pool, nodes)


def _identify(timer, tmp_path, cases, codes, pool, nodes):
    project = CargoProject(timer)
    layout = state_rust.inspect(project, METHOD, set(next(iter(codes.values()))["actions"]))
    units = list(joint_policy.programs(codes, pool))
    random.Random(9672).shuffle(units)
    assert len(units) == nodes[0]["remaining"]
    # Bound rustc's peak memory independently of the size of the population.
    for offset in range(0, len(units), 675):
        _batch(project, layout, tmp_path, cases, nodes, units[offset:offset + 675])


def _batch(project, layout, tmp_path, cases, nodes, units):
    source = [_DRIVER, f"const COUNT: usize = {len(units)};"]
    arms = []
    for i, (_, _, code) in enumerate(units):
        raw = state_rust.implement(project, METHOD, layout, code).files["src/lib.rs"]
        (tmp_path / f"unit_{i}.rs").write_bytes(raw)
        source.append(f"mod unit_{i};")
        arms.append(f"{i} => {{ let mut dev=unit_{i}::Timer::default(); "
                    "Box::new(move |e,t| dev.step(e,t)) },")
    source.extend(["fn new_timer(i: usize) -> Step { match i {", *arms, "_ => unreachable!() }}"])
    source.append("const CASES: &[History] = &[")
    source.extend(_history(c["steps"]) + "," for c in cases)
    source.append("];")
    source.append("const QUESTIONS: &[Option<(History,u64,&[(i32,usize)])>] = &[")
    for q in nodes:
        if "branches" in q:
            assert q["event"] == "sample"
            branches = ",".join(f"({v},{i})" for v, i in q["branches"].items())
            source.append(f'Some(({_history(q["history"])},{q["us"]},&[{branches}])),')
        else:
            source.append("None,")
    source.append("];")
    (tmp_path / "main.rs").write_text("\n".join(source), encoding="utf-8")
    exe = tmp_path / "timers.exe"
    subprocess.run(["rustc", "--edition=2021", "-Dwarnings", "main.rs", "-o", exe], cwd=tmp_path, check=True,
                   timeout=120)
    runs = [subprocess.check_output([exe], cwd=tmp_path, timeout=30) for _ in range(2)]
    assert runs[0] == runs[1]
    leaves = [nodes[int(line)] for line in runs[0].splitlines()]
    assert len(leaves) == len(units)
    for (rank, cutoffs, _), leaf in zip(units, leaves, strict=True):
        assert leaf["structures"] == [dict(rank=rank, ranges={k: [v, v] for k, v in cutoffs.items()}, remaining=1)]
