"""Exercise the whole measurement loop from a fresh worksheet to a replay."""

import csv
import json
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).parents[2]
RELEASE = ROOT / "examples/decision-checks/release.json"


def _cli(*args, expected=0):
    run = subprocess.run([sys.executable, ROOT / "scripts/check_decisions.py", *args], cwd=ROOT, timeout=30,
                         capture_output=True, text=True)
    assert run.returncode == expected, run.stderr
    return run.stdout + run.stderr


def test_decision_review_blind_measurement_and_replay(tmp_path):
    out, after = tmp_path / "before", tmp_path / "after"
    first = _cli(RELEASE, "--out", out, expected=1)
    assert "try_unsigned" in first and "worst cost 3" in first
    assert "Reproduced" in _cli(RELEASE, "--check", out, expected=1)
    with (out / "record.csv").open(newline="", encoding="utf-8") as file:
        rows = list(csv.DictReader(file))
    assert len(rows) == 8 and all(not r["answer"] and not r["source"] for r in rows)
    # The preview identifies the policy. Only the two explicit expectations need direct evidence.
    observed = tmp_path / "results.csv"
    with observed.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=rows[0].keys())
        writer.writeheader()
        for row in rows:
            if row["case"] in {"ready", "renamed", "broken", "try_unsigned"}:
                row.update(answer="block" if row["case"] == "broken" else "admit", source="trace <42>")
            writer.writerow(row)
    args = [RELEASE, "--observations", observed]
    text = _cli(*args, "--out", after)
    assert "resolved" in text and "Reproduced" in _cli(*args, "--check", after)
    report = json.loads((after / "report.json").read_bytes())
    assert report["survivors"] == ["review"] and report["checks"][2]["effect"] == "hold"
    assert [r["basis"] for r in report["checks"]] == ["observed", "observed", "models", "models"]
    assert report["checks"][2]["support"] == ["try_unsigned"]
    html = (after / "review.html").read_text(encoding="utf-8")
    assert "trace &lt;42&gt;" in html and "<script" not in html and 'href="record.csv"' in html
    (after / "review.html").write_text("stale")
    assert "review.html differs" in _cli(*args, "--check", after, expected=2)


def test_selected_design_and_its_neighbors_reveal_when_graphics_phase_matters(tmp_path):
    from tests.test_chain_changes_cli import _cli as learn, BASE, P
    from tests.test_chain_resources import LOAD

    search, out = tmp_path / "synthesis", tmp_path / "analysis"
    learn(*BASE, *LOAD, "--synthesize", P / "synthesize.json", "--out", search)
    args = ["--designs", search / "report.json"]
    _cli(*args, "--out", out)
    assert "Reproduced" in _cli(*args, "--check", out)
    report = json.loads((out / "report.json").read_bytes())
    assert len(report["spec"]["cases"]) == 51 and len(report["checks"]) == 90
    assert sum(r["effect"] == "change" for r in report["checks"]) == 26
    assert all(r["basis"] == "models" and r["observed"] is None for r in report["checks"])
    witness, = [r for r in report["interactions"] if r["field"] == "background.graphics.phase_us"
                and r["context"] == "tasks.render.priority"]
    assert witness["change"] == ["D166", "D165"] and witness["hold"] == ["D168", "D167"]
    assert "render late by 1600 us" in (out / "review.html").read_text(encoding="utf-8")


def test_graph_separates_model_support_from_the_actual_reading(tmp_path):
    import pygrap
    from grap_mcp.evidence.verification import step

    start, out = tmp_path / "initial", tmp_path / "measured"
    _cli(RELEASE, "--out", start, expected=1)
    observations = tmp_path / "results.csv"
    worksheet = (start / "record.csv").read_text(encoding="utf-8").splitlines()
    line = next(r for r in worksheet if r.startswith("try_unsigned,"))
    observations.write_text(worksheet[0] + "\n" + line[:-1] + "admit,preview 42\n")
    args = [RELEASE, "--observations", observations, "--out", out, "--graph"]
    assert "pending" in _cli(*args, expected=1)
    index = json.loads((out / "graph-index.json").read_bytes())
    graph = pygrap.IndexedKnowledgeGraph(str(out / "graph"))
    check = index["checks"]["3"]
    support = step("supported_by", "DecisionCase", name="try_unsigned")
    reading = step("measured_by", "DecisionObservation", answer="admit")
    assert graph.trace_paths(check, [support, reading])["paths"]
    assert not graph.trace_paths(check, [step("edits_to", "DecisionCase"), reading])["paths"]
    assert graph.trace_paths(index["models"]["signature"], [step("contradicted_by", "DecisionObservation")])["paths"]


def test_measurements_bind_to_the_exact_case_but_survive_a_prediction_change(tmp_path):
    out = tmp_path / "base"
    _cli(RELEASE, "--out", out, expected=1)
    variant = tmp_path / "changed.json"
    changed = json.loads(RELEASE.read_bytes())
    changed["models"]["legacy"]["preview"] = "admit"
    variant.write_text(json.dumps(changed))
    args = [variant, "--observations", out / "record.csv"]
    _cli(*args, "--out", tmp_path / "reconsider", expected=1)
    changed["cases"]["ready"]["inputs"]["tag"] = "v2"
    for case in changed["cases"].values():
        if case["inputs"]["tag"] == "alpha":
            case["inputs"]["tag"] = "v2"
    variant.write_text(json.dumps(changed))
    stale = tmp_path / "stale"
    assert "does not match" in _cli(*args, "--out", stale, expected=2)
    assert not stale.exists()
    assert "new directory" in _cli(RELEASE, "--out", out, expected=2)
