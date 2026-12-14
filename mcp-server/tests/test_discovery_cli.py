"""Exercise explanation discovery from conflicting readings to independent tests."""

import csv
import json

from grap_mcp.evidence.verification import step
from tests.test_decisions_cli import _cli, ROOT


P = ROOT / "examples/decision-checks"
FIT = ["--observations", P / "diversion-fit.csv"]
FIRST = [P / "diversion.json", "--explain", *FIT]
WEST = ["--holdout", P / "diversion-cold.csv", "--holdout", P / "diversion-west.csv"]


def test_freeze_validation_and_replay_explanations_without_rewriting_the_question(tmp_path):
    import pygrap

    start, checked, wrong = [tmp_path / name for name in ("fit", "tested", "rejected")]
    output = _cli(*FIRST, "--out", start, "--graph", expected=1)
    assert "3 distinct predictions" in output and "cold" in output and "worst cost 3" in output
    report = json.loads((start / "report.json").read_bytes())
    assert report["state"] == "conflict" and not report["survivors"]
    graph = pygrap.IndexedKnowledgeGraph(str(start / "graph"))
    index = json.loads((start / "graph-index.json").read_bytes())
    assert len(index["proposals"]) == 3
    assert graph.trace_paths(index["question"], [step("distinguish_next", "DecisionCase")])["paths"]
    path = graph.trace_paths(index["question"], [step("proposes", "DecisionProposal"),
                                                 step("revises", "DecisionModel")])
    assert len(path["paths"]) == 3
    assert "Reproduced" in _cli(*FIRST, "--check", start, expected=1)

    _cli(*FIRST, *WEST, "--out", checked, "--graph", expected=1)
    updated = json.loads((checked / "report.json").read_bytes())
    assert updated["state"] == "conflict" and updated["discovery"]["state"] == "proposed"
    assert updated["discovery"]["challenge"]["case"] == "oversize"
    assert "Trial D" in (checked / "review.html").read_text(encoding="utf-8")
    proposals = (start / "hypotheses.json").read_bytes()
    assert proposals == (checked / "hypotheses.json").read_bytes()
    assert (start / "record.csv").read_bytes() == (checked / "record.csv").read_bytes()
    # Opt in to evaluating the new tables as a separate question, using the same worksheet.
    tested = _cli(checked / "hypotheses.json", *FIT, "--observations", P / "diversion-cold.csv",
                  "--observations", P / "diversion-west.csv", "--out", tmp_path / "replay", expected=1)
    assert "pending" in tested and "Direct checks still need  wide" in tested

    args = [*FIRST, *WEST, "--holdout", P / "diversion-challenge.csv"]
    _cli(*args, "--out", wrong, "--graph", expected=1)
    assert (wrong / "hypotheses.json").read_bytes() == proposals
    rejected = json.loads((wrong / "report.json").read_bytes())
    assert rejected["discovery"]["state"] == "refuted"
    assert "Reproduced" in _cli(*args, "--check", wrong, expected=1)
    (wrong / "hypotheses.json").write_text("{}")
    assert "hypotheses.json differs" in _cli(*args, "--check", wrong, expected=2)


def test_release_conflict_forecasts_a_new_preview_that_can_disprove_the_rule(tmp_path):
    args = [P / "release.json", "--explain", "--observations", P / "observations.csv",
            "--observations", P / "exception.csv"]
    out = tmp_path / "start"
    _cli(*args, "--out", out, expected=1)
    report = json.loads((out / "report.json").read_bytes())
    discovery = report["discovery"]
    assert discovery["challenge"]["case"] == "preview"
    assert discovery["challenge"]["answer"] == "block"
    assert discovery["candidates"][0]["rules"][0]["model"] == "signature"
    with (out / "record.csv").open(newline="", encoding="utf-8") as file:
        preview = next(r for r in csv.DictReader(file) if r["case"] == "preview")
    with (tmp_path / "test.csv").open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=preview)
        writer.writeheader()
        writer.writerow(dict(preview, source="Fresh preview", answer="admit"))
    out = tmp_path / "after"
    _cli(*args, "--holdout", tmp_path / "test.csv", "--out", out, expected=1)
    assert json.loads((out / "report.json").read_bytes())["discovery"]["state"] == "refuted"


def test_reject_leaking_sources_and_stale_hypotheses(tmp_path):
    assert "fresh sources" in _cli(*FIRST, "--holdout", FIT[1], "--out", tmp_path, expected=2)
    assert "--explain" in _cli(FIRST[0], "--holdout", FIT[1], "--out", tmp_path, expected=2)
    out = tmp_path / "same"
    _cli(FIRST[0], "--out", out, expected=1)
    (out / "hypotheses.json").write_text("{}")
    assert "unexpected hypotheses.json" in _cli(FIRST[0], "--check", out, expected=2)


def test_new_round_can_learn_a_boundary_and_verify_it_on_untouched_cases(tmp_path):
    extra = [P / f"diversion-{key}.csv" for key in ("cold", "west", "challenge")]
    train = [*FIT, *(v for f in extra for v in ("--observations", f))]
    args = [FIRST[0], "--explain", *train]
    revised, final = tmp_path / "round2", tmp_path / "validated"
    _cli(*args, "--out", revised, expected=1)
    forecast = json.loads((revised / "report.json").read_bytes())["discovery"]
    assert forecast["challenge"]["case"] == "boundary" and forecast["challenge"]["answer"] == "manual"
    rule, = forecast["candidates"][0]["rules"]
    assert rule["conditions"] == [dict(field="station", op="==", value="west"),
                                  dict(field="width_mm", op="<=", value=401)]
    test = P / "diversion-check.csv"
    _cli(*args, "--holdout", test, "--out", final, expected=1)
    checked = json.loads((final / "report.json").read_bytes())
    assert checked["state"] == "conflict" and checked["checks"][0]["verdict"] == "passed"
    assert checked["discovery"]["candidates"][0]["holdout"]["matched"] == [1, 2]
    assert (final / "hypotheses.json").read_bytes() == (revised / "hypotheses.json").read_bytes()
    outcome = _cli(revised / "hypotheses.json", *train, "--observations", test, "--out", tmp_path / "separate")
    assert "resolved" in outcome


def test_html_and_graph_keep_the_fresh_refutation_separate_from_fitting(tmp_path):
    import pygrap

    out = tmp_path / "out"
    fresh = tmp_path / "fresh.csv"
    # Hostile labels and source names are data even if they first appear during validation.
    raw = (P / "diversion-west.csv").read_text()
    fresh.write_text(raw.replace("manual,Trial D", "<script>unknown</script>,<b>new</b>"))
    _cli(*FIRST, "--holdout", fresh, "--graph", "--out", out, expected=1)
    html = (out / "review.html").read_text(encoding="utf-8")
    assert "&lt;script&gt;unknown" in html and "<script>" not in html and "<b>new</b>" not in html
    assert b"unknown" not in (out / "hypotheses.json").read_bytes()
    index = json.loads((out / "graph-index.json").read_bytes())
    graph = pygrap.IndexedKnowledgeGraph(str(out / "graph"))
    results = graph.trace_paths(index["question"], [step("proposes", "DecisionProposal"),
                                step("holdout_example", "DecisionObservation", outcome="contradicted")])
    assert len(results["paths"]) == 3
    assert all(p[-1]["to"] == index["observations"]["V1/2"] for p in results["paths"])
