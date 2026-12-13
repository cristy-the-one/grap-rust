"""Independent checks for the entire depth-four restart timer interview."""

from bisect import bisect_right
from collections import defaultdict
from itertools import product
import random
import subprocess

from grap_mcp.evidence import joint_policy, joint_search, state_rust
from grap_mcp.evidence.cargo_project import CargoProject
from .test_cargo_impact import cargo
from .test_joint import _population
from .test_state_machine import METHOD, _compile, timer  # noqa: F401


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


def test_each_split_is_optimal_over_all_timer_histories():
    _, codes, _, nodes = _tree()
    patterns = set(_patterns(codes))
    exceptions = []

    def check(i):
        node = nodes[i]
        if "branches" not in node:
            family, = node["structures"]
            return [(family["rank"], family["ranges"]["sample"][0])]
        quiet, warning = (check(node["branches"][bit]) for bit in ("0", "1"))
        population = defaultdict(list)
        for rank, cutoff in quiet + warning:
            population[rank].append(cutoff)
        reachable = 0
        for pattern in patterns:
            reachable |= _warning_counts(pattern, population)
        n = len(quiet) + len(warning)
        assert reachable & (1 << len(warning))
        best = min(max(k, n - k) for k in range(n + 1) if reachable & (1 << k))
        assert max(len(quiet), len(warning)) == best
        if best > (n + 1) // 2:
            exceptions.append((n, best))
        return quiet + warning

    assert len(set(check(0))) == 539
    assert exceptions == [(34, 18), (34, 18)]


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
        while let Some((history, us, quiet, warning)) = QUESTIONS[i] {
            i = match run(unit, history)("sample", us) {
                0 => quiet,
                1 => warning,
                other => panic!("unexpected response {other}"),
            };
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
    project = CargoProject(timer)
    layout = state_rust.inspect(project, METHOD, set(codes[3]["actions"]))
    units = list(joint_policy.programs(codes, pool))
    random.Random(9672).shuffle(units)
    source = [_DRIVER, f"const COUNT: usize = {len(units)};"]
    arms = []
    for i, (_, _, code) in enumerate(units):
        raw = state_rust.implement(project, METHOD, layout, code).files["src/lib.rs"]
        (tmp_path / f"unit_{i}.rs").write_bytes(raw)
        source.append(f"mod unit_{i};")
        arms.append(f"{i} => {{ let mut dev=unit_{i}::Timer::default(); "
                    "Box::new(move |e,t| dev.step(e,t)) },")
    source.extend(["fn new_timer(i: usize) -> Step { match i {", *arms, "_ => unreachable!() }}"])
    assert len(law["cases"]) == 81
    source.append("const CASES: &[History] = &[")
    source.extend(_history(c["steps"]) + "," for c in law["cases"])
    source.append("];")
    source.append("const QUESTIONS: &[Option<(History,u64,usize,usize)>] = &[")
    for q in nodes:
        if "branches" in q:
            assert q["event"] == "sample"
            source.append(f'Some(({_history(q["history"])},{q["us"]},{q["branches"]["0"]},{q["branches"]["1"]})),')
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
    assert len(leaves) == 539
    for (rank, cutoffs, _), leaf in zip(units, leaves, strict=True):
        assert leaf["structures"] == [dict(rank=rank, ranges={"sample": [cutoffs["sample"]] * 2}, remaining=1)]
