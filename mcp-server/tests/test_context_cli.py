"""Exercise context discovery through paired recordings, exports and the native index."""

import csv
import json

from grap_mcp.evidence.verification import step
from tests.test_chain_changes_cli import _cli, ROOT


P = ROOT / "examples/context"
QUEUE = [P / "queue.csv", "--context", P / "queue.json"]
TEST = [*QUEUE, "--holdout", P / "challenge.csv"]


def test_python_report_and_file_profile_agree_on_provenance():
    import pytest
    from grap_mcp.evidence import context_search, context_review, recordings

    data = recordings.read([P / "queue.csv"], [P / "challenge.csv"])
    profile = json.loads((P / "queue.json").read_bytes())
    study = context_search.analyze(data, profile)
    assert "Only H2" in context_review.render(study)
    files = recordings.read([P / "queue.csv"], context=P / "queue.json")
    assert context_search.analyze(files)["fit"] == study["fit"]
    with pytest.raises(ValueError, match="differs"):
        context_search.analyze(files, dict(profile, max_terms=1))


def test_replay_preserves_forecasts_and_exposes_a_counterexample_in_grap(tmp_path):
    import pygrap

    before, after = tmp_path / "before", tmp_path / "after"
    first = _cli(*QUEUE, "--out", before)
    assert "value.economy" in first and "P1" in first
    second = _cli(*TEST, "--out", after, "--graph")
    assert "value.backlog" in second and "H2" in second
    assert "Reproduced" in _cli(*TEST, "--check", after)
    for artifact in ("context.json", "experiments.csv", "record.csv"):
        assert (before / artifact).read_bytes() == (after / artifact).read_bytes()
    with (before / "record.csv").open(newline="", encoding="utf-8") as file:
        trial = list(csv.DictReader(file))
    assert len(trial) == 6 and all(not row["output"] for row in trial)
    assert list(trial[0]) == ["run", "us", "event", "output"]
    with (after / "context.csv").open(newline="", encoding="utf-8") as file:
        rows = list(csv.DictReader(file))
    assert len(rows) == 10 and rows[-2]["count.retry"] == "2" and rows[-2]["value.backlog"] == "8"
    report = json.loads((after / "report.json").read_bytes())
    assert report["state"] == "matched" and report["holdout"]["experiments"]["P1"] == [0]
    assert json.loads((after / "instrumentation.json").read_bytes())["candidate"] == "H2"
    assert "test1" in (after / "review.html").read_text(encoding="utf-8")
    index = json.loads((after / "graph-index.json").read_bytes())
    graph = pygrap.IndexedKnowledgeGraph(str(after / "graph"))
    trace = graph.trace_paths(index["candidates"]["H1"], [step("refuted_at", "RecordedObservation")])
    assert trace["paths"]
    path = graph.trace_paths(index["candidates"]["H2"], [step("requires", "ContextVariable"),
                             step("necessary_for", "ContextContrast"), step("compares", "RecordedObservation")])
    assert len(path["paths"]) >= 4
    (after / "instrumentation.json").write_text("{}")
    assert "instrumentation.json differs" in _cli(*TEST, "--check", after, expected=2)


def test_persistent_startup_modes_explain_a_conflict_without_certifying_a_measurement(tmp_path):
    import pygrap

    args = [P / "reader.csv", "--context", P / "reader.json"]
    out = tmp_path / "modes"
    text = _cli(*args, "--out", out, "--graph", expected=1)
    assert "3 startup modes" in text
    assert "Reproduced" in _cli(*args, "--check", out, expected=1)
    modes = json.loads((out / "context.json").read_bytes())["latent"]
    assert modes["minimum"] == 3 and modes["bits"] == 2
    assert not (out / "record.csv").exists()
    index = json.loads((out / "graph-index.json").read_bytes())
    graph = pygrap.IndexedKnowledgeGraph(str(out / "graph"))
    paths = graph.trace_paths(index["study"], [step("needs_mode", "StartupMode"), step("assigned_to", "RecordedRun")])
    assert len(paths["paths"]) == 4
    conflicts = graph.trace_paths(index["study"], [step("conflicts_on", "TraceConflict"),
                                                   step("disagrees_at", "RecordedObservation")])
    assert len(conflicts["paths"]) == 4
    (out / "record.csv").write_text("stale")
    assert "unexpected record.csv" in _cli(*args, "--check", out, expected=2)


def test_refuse_mixed_modes_and_unbound_context_exports(tmp_path):
    assert "--context" in _cli(*QUEUE, "--depth", "1", "--out", tmp_path, expected=2)
    assert "duplicates" in _cli(*QUEUE, "--holdout", QUEUE[0], "--out", tmp_path, expected=2)
    normal = tmp_path / "normal"
    args = [ROOT / "examples/link-recordings/watcher.csv"]
    _cli(*args, "--out", normal)
    (normal / "context.json").write_text("stale")
    assert "unexpected context.json" in _cli(*args, "--check", normal, expected=2)


def test_link_watcher_counts_the_current_streak_and_recognizes_known_can_histories(tmp_path):
    profile = tmp_path / "context.json"
    profile.write_text('{"target":"miss"}', encoding="utf-8")
    p = ROOT / "examples/link-recordings"
    args = [p / "watcher.csv", "--context", profile]
    dest = tmp_path / "review"
    _cli(*args, "--can-map", p / "frames.json", "--holdout", p / "probe.candump", "--out", dest)
    review = json.loads((dest / "report.json").read_bytes())
    assert review["state"] == "repeated" and review["holdout"]["scores"][0]["matches"] == 6
    table, = review["fit"]["candidates"]
    assert table["variables"] == ["streak.miss"] and table["cost"] == 1
    assert [cell["output"] for cell in table["table"].values()] == [0, 1, 0]
    assert "2 startup modes" in _cli(*args, "--holdout", p / "disagreement.jsonl",
                                    "--out", tmp_path / "conflict", expected=1)
