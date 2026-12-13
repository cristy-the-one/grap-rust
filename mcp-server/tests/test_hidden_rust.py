"""Cross-check all three generated Rust watchers with a counter-based model."""

import subprocess

from grap_mcp.evidence import state_inference, state_rust
from grap_mcp.evidence.cargo_project import CargoProject
from .test_cargo_impact import cargo
from .test_hidden import EXAMPLE, _laws


_ORACLE = """
fn verify<T: Default>(step: fn(&mut T, &str, u64) -> i32, minimum: u64) {
    for base in [0, u64::MAX - 35] {
        for sequence in 0..8usize.pow(7) {
            let mut device = T::default();
            let (mut now, mut word) = (base, sequence);
            let mut misses = 0;
            let mut offline = false;
            let mut preceding_good = None;
            for i in 0..7 {
                let symbol = word % 8;
                word /= 8;
                let event = if symbol < 2 { "miss" } else { "good" };
                now += [0, 5, 0, 1, 2, 3, 4, 5][symbol];
                let mut expected = 0;
                if event == "miss" {
                    preceding_good = None;
                    misses += 1;
                    if misses == 3 && !offline {
                        offline = true;
                        expected = 1;
                    }
                } else {
                    misses = 0;
                    if offline && preceding_good.is_some_and(|at: u64| now - at >= minimum) {
                        offline = false;
                        expected = -1;
                    }
                    preceding_good = Some(now);
                }
                assert_eq!(step(&mut device, event, now), expected, "{sequence} {i} {event}@{now}");
            }
        }
    }
}
"""


@cargo
def test_generated_tables_match_a_separate_counter_and_link_model(tmp_path):
    project, laws = CargoProject(EXAMPLE), _laws()
    method = laws[0]["function"]
    layout = state_rust.inspect(project, method, {"good", "miss"})
    plans = state_inference.infer(laws, 8, hidden=True)["candidates"]
    assert len(plans) == 3
    source = [_ORACLE, "fn main() {"]
    for i, plan in enumerate(plans):
        rust = state_rust.implement(project, method, layout, plan).files["src/lib.rs"]
        (tmp_path / f"case{i}.rs").write_bytes(rust)
        source.insert(0, f"mod case{i};")
        source.append(f"verify(case{i}::Watcher::step, {i+2});")
    source.append("}")
    (tmp_path / "main.rs").write_text("\n".join(source), encoding="utf-8")
    exe = tmp_path / "compare.exe"
    subprocess.run(["rustc", "--edition=2021", "-O", "-Dwarnings", "main.rs", "-o", exe],
                   check=True, cwd=tmp_path, timeout=120)
    subprocess.run([exe], check=True, cwd=tmp_path, timeout=60)
