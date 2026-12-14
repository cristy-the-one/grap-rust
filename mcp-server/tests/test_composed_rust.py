"""Run inferred Rust against independent deadline and phase models."""

import subprocess

from grap_mcp.evidence import state_inference, state_rust
from grap_mcp.evidence.cargo_project import CargoProject
from .test_cargo_impact import ROOT, cargo
from .test_composed import _laws


_DRIVER = """
// Use an absolute u128 deadline and one pending direction. No paired clocks.
fn monitor<T: Default>(step: fn(&mut T, &str, u64) -> i32, rise: u128, fall: u128) {
    for base in [0, u64::MAX - 32] {
        for seq in 0..35usize.pow(4) {
            let mut device = T::default();
            let (mut active, mut pending) = (false, None);
            let (mut now, mut word) = (base, seq);
            for _ in 0..4 {
                let event = ["fail", "pass", "qualify", "recover", "inhibit"][word % 5];
                now += [0, 3, 4, 5, 6, 7, 8][word / 5 % 7];
                word /= 35;
                let at = u128::from(now);
                match event {
                    "fail" => pending = Some((true, at + rise)),
                    "pass" => pending = Some((false, at + fall)),
                    "inhibit" => pending = None,
                    _ => if let Some((direction, due)) = pending {
                        if direction == (event == "qualify") && at >= due {
                            active = direction;
                            pending = None;
                        }
                    }
                }
                assert_eq!(step(&mut device, event, now), 0);
                assert_eq!(step(&mut device, "status", now), i32::from(active),
                           "word {seq} at {now} rise {rise} fall {fall}");
            }
        }
    }
}

fn relay<T: Default>(step: fn(&mut T, &str, u64) -> i32) {
    use Phase::*;
    enum Phase { Idle, Off(u128), On(u128) }
    for base in [0, u64::MAX - 25] {
        for seq in 0..15usize.pow(5) {
            let mut device = T::default();
            let (mut now, mut word, mut state) = (base, seq, Idle);
            for _ in 0..5 {
                let event = ["arm", "energize", "release"][word % 3];
                now += [0, 2, 3, 4, 5][word / 3 % 5];
                word /= 15;
                let at = u128::from(now);
                state = match (event, state) {
                    ("arm", Idle | Off(_)) => Off(at + 3),
                    ("energize", Off(due)) if at >= due => On(at + 5),
                    ("release", On(due)) if at >= due => Off(at + 3),
                    (_, other) => other,
                };
                assert_eq!(step(&mut device, event, now), 0);
                assert_eq!(step(&mut device, "status", now), i32::from(matches!(state, On(_))),
                           "word {seq} at {now}");
            }
        }
    }
}
"""


@cargo
def test_emitted_rust_matches_deadlines_through_ties_and_u64_limit(tmp_path):
    modules, calls = [], []
    for name in ("fault-monitor", "relay-cycle"):
        project = CargoProject(ROOT / "examples" / name)
        laws = _laws(name)
        method = laws[0]["function"]
        plans = state_inference.infer(laws, 8, composed=True)["candidates"]
        assert len(plans) == (6 if name == "fault-monitor" else 1)
        layout = state_rust.inspect(project, method, set(plans[0]["actions"]))
        for plan in plans:
            module = f"model_{len(modules)}"
            candidate = state_rust.implement(project, method, layout, plan)
            (tmp_path / f"{module}.rs").write_bytes(candidate.files["src/lib.rs"])
            modules.append(f"mod {module};")
            if name == "fault-monitor":
                rise, fall = (plan["actions"][e]["guard"]["us"] for e in ("qualify", "recover"))
                calls.append(f"monitor({module}::Monitor::step, {rise}, {fall});")
            else:
                calls.append(f"relay({module}::Relay::step);")
    source = "\n".join([*modules, _DRIVER, "fn main() {", *calls, "}"])
    (tmp_path / "main.rs").write_text(source, encoding="utf-8")
    exe = tmp_path / "compare.exe"
    subprocess.run(["rustc", "--edition=2021", "-O", "-Dwarnings", "main.rs", "-o", exe],
                   check=True, cwd=tmp_path, timeout=120)
    subprocess.run([exe], check=True, cwd=tmp_path, timeout=60)
