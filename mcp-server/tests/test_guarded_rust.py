"""Compare emitted Rust to a separate register-level oracle, including tied clocks."""

import subprocess

from grap_mcp.evidence import state_certificate, state_rust
from grap_mcp.evidence.cargo_project import CargoProject
from .test_cargo_impact import cargo
from .test_guarded import EXAMPLE, _guard
from .test_state_machine import METHOD
from .test_timed import _op


# Independent expressions for all ten guard variants. Both clocks must
# exist for an order comparison, even if one of them was just cleared.
_CASES = [
    (_guard("mode", 0), "!mode"),
    (_guard("mode", 1), "mode"),
    (_guard(slot=0, cutoff=3), "a.is_some_and(|t| now - t >= 3)"),
    (_guard(slot=1, cutoff=3), "b.is_some_and(|t| now - t >= 3)"),
    (_guard(slot=0, op="lt", cutoff=3), "a.is_some_and(|t| now - t < 3)"),
    (_guard(slot=1, op="lt", cutoff=3), "b.is_some_and(|t| now - t < 3)"),
    (_guard("order", 0, "gt"), "a.zip(b).is_some_and(|(x,y)| x > y)"),
    (_guard("order", 0, "ge"), "a.zip(b).is_some_and(|(x,y)| x >= y)"),
    (_guard("order", 1, "gt"), "a.zip(b).is_some_and(|(x,y)| y > x)"),
    (_guard("order", 1, "ge"), "a.zip(b).is_some_and(|(x,y)| y >= x)"),
]


_DRIVER = """
type Predicate = fn(bool, Option<u64>, Option<u64>, u64) -> bool;

fn check<T: Default>(step: fn(&mut T, &str, u64) -> i32, accept: Predicate) {
    for base in [0, u64::MAX - 16] {
        for sequence in 0..65536usize {
            let mut timer = T::default();
            let (mut a, mut b) = (None, None);
            let mut mode = false;
            let mut now = base;
            for i in 0..4 {
                let symbol = (sequence >> (4 * i)) & 15;
                now += [0, 1, 3, 4][symbol / 4];
                let event = ["arm", "mark", "feed", "sample"][symbol % 4];
                let response = if mode {
                    b.map_or(-3, |t| if now - t < 4 { 2 } else { 3 })
                } else {
                    a.map_or(-2, |t| if now - t < 3 { 0 } else { 1 })
                };
                let expected = match event {
                    "arm" => { a = Some(now); 0 }
                    "mark" => { b = Some(now); mode = !mode; 0 }
                    "feed" => {
                        if accept(mode, a, b, now) {
                            a = Some(now);
                            b = None;
                            mode = !mode;
                        }
                        response
                    }
                    _ => response
                };
                assert_eq!(step(&mut timer, event, now), expected, "{sequence} {i} {event}@{now}");
            }
        }
    }
}
"""


@cargo
def test_all_guard_variants_against_rust_oracle(tmp_path):
    project = CargoProject(EXAMPLE)
    layout = state_rust.inspect(project, METHOD, {"arm", "mark", "feed", "sample"})
    response = dict(kind="regions", branches=[
        dict(clock=0, cuts=[3], values=[0, 1], absent=-2),
        dict(clock=1, cuts=[4], values=[2, 3], absent=-3)])
    zero = dict(kind="constant", value=0)
    outputs = dict(arm=zero, mark=zero, feed=response, sample=response)
    source = [_DRIVER, "fn main() {"]
    for i, (guard, predicate) in enumerate(_CASES):
        actions = dict(arm=_op("stamp"), mark=_op("keep", "stamp", "toggle"),
                       feed=dict(_op("stamp", "clear", "toggle"), guard=guard), sample=_op())
        program = dict(family="timed", actions=actions, outputs=outputs)
        state_certificate._validate_program(program, actions)
        rust = state_rust.implement(project, METHOD, layout, program).files["src/lib.rs"]
        (tmp_path / f"case_{i}.rs").write_bytes(rust)
        source.insert(0, f"mod case_{i};")
        source.append(f"check(case_{i}::Timer::step, |mode, a, b, now| {{")
        source.append(f"let _ = (mode, a, b, now); {predicate} }});")
    source.append("}")
    (tmp_path / "main.rs").write_text("\n".join(source), encoding="utf-8")
    exe = tmp_path / "compare.exe"
    subprocess.run(["rustc", "--edition=2021", "-Dwarnings", "main.rs", "-o", exe],
                   check=True, cwd=tmp_path, timeout=120)
    for _ in range(2):
        subprocess.run([exe], check=True, cwd=tmp_path, timeout=30)
