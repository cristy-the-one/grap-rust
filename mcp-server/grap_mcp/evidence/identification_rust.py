"""Emit an exact event-and-gap table with reset tests for every accepted run."""


def render(proof):
    menu = proof["profile"]["inputs"]
    bound = proof["profile"]["max_states"]
    lines = [
        f"// Derived under deterministic reset and a bound of {bound} states.",
        "// Only the exact event and delay pairs below are in scope.",
        "#[derive(Default)]", "pub struct Controller {", "    state: u8,", "}", "",
        "impl Controller {",
        "    /// Delay since the previous input or reset. Unknown inputs leave the state unchanged.",
        "    pub fn step(&mut self, event: &str, after_us: u64) -> Option<i32> {",
        "        let (next, output) = match (self.state, event, after_us) {",
    ]
    for state, row in enumerate(proof["model"]):
        for key, edge in row.items():
            action = menu[key]
            lines.append(f'            ({state}, "{action["event"]}", {action["after_us"]}) => '
                         f'({edge["to"]}, {edge["output"]}),')
    lines.extend(["            _ => return None,", "        };", "        self.state = next;",
                  "        Some(output)", "    }", "}", "", "#[test]", "fn replay_from_reset() {",
                  "    let runs: &[&[(&str, u64, i32)]] = &["])
    excluded = set(proof.get("excluded_sources", ()))
    if excluded:
        lines.insert(1, f"// Excluded {len(excluded)} inconsistent acquisition(s). See certificate.json for raw evidence.")
    for trial in proof["runs"]:
        if trial["source"] in excluded:
            continue
        lines.append("        &[")
        for key, actual in zip(trial["inputs"], trial["outputs"], strict=True):
            action = menu[key]
            lines.append(f'            ("{action["event"]}", {action["after_us"]}, {actual}),')
        lines.append("        ],")
    lines.extend(["    ];", "    for run in runs {", "        let mut controller = Controller::default();",
                  "        for &(event, gap, output) in *run {",
                  "            assert_eq!(controller.step(event, gap), Some(output));",
                  "        }", "    }", "}", ""])
    return "\n".join(lines)
