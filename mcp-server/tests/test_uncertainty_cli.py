"""Exercise uncertain evidence, graph links and reproducible worksheets end to end."""

import csv
import json

from grap_mcp.evidence.verification import step
from tests.test_decisions_cli import _cli, ROOT


QUESTION = ROOT / "examples/decision-checks/queue.json"


def test_repeated_measurements_replay_without_promoting_a_preview_to_a_pass(tmp_path):
    import pygrap

    start, out, supported, verified = [tmp_path / name for name in ("open", "first", "supported", "verified")]
    text = _cli(QUESTION, "--out", start, expected=1)
    assert "worst cost 3" in text
    with (start / "record.csv").open(newline="", encoding="utf-8") as file:
        entries = {row["case"]: row for row in csv.DictReader(file)}
    assert "possible" in entries["primary"]

    def capture(name, rows):
        path = tmp_path / name
        with path.open("w", newline="", encoding="utf-8") as file:
            writer = csv.DictWriter(file, fieldnames=entries["primary"].keys())
            writer.writeheader()
            for key, source, answer in rows:
                values = {"answer": answer} if isinstance(answer, str) else {"possible": json.dumps(answer)}
                writer.writerow(dict(entries[key], source=source, **values))
        return ["--observations", path]

    first = capture("first.csv", [("primary", "P1", "late"), ("primary", "P2", "late"),
                                  ("secondary", "coarse", dict(low=99990, high=100010)),
                                  ("preview", "B1", "on time")])
    result = _cli(QUESTION, *first, "--out", out, "--graph", expected=1)
    assert "preview" in result and "worst cost 2" in result
    assert "Reproduced" in _cli(QUESTION, *first, "--check", out, expected=1)
    index = json.loads((out / "graph-index.json").read_bytes())
    graph = pygrap.IndexedKnowledgeGraph(str(out / "graph"))
    assert graph.trace_paths(index["cases"]["secondary"], [step("bounded_by", "DecisionObservation")])["paths"]
    assert graph.trace_paths(index["question"], [step("measure_next", "DecisionCase", cost="1")])["paths"]
    assert graph.trace_paths(index["question"], [step("verify_next", "DecisionCase", cost="8")])["paths"]
    comparison = step("compares", "DecisionCheck", change_faults="0", hold_faults="1")
    assert graph.trace_paths(index["question"], [comparison])["paths"]
    assert "secondary first  worst cost 24" in result
    more = capture("backup.csv", [("preview", "B2", "on time")])
    _cli(QUESTION, *first, *more, "--out", supported, expected=1)
    data = json.loads((supported / "report.json").read_bytes())
    assert data["state"] == "pending" and data["survivors"] == ["isolated"]
    assert data["checks"][0]["witnesses"]["hold"]["faults"] == 2
    assert "B1" in (supported / "review.html").read_text(encoding="utf-8")
    direct = capture("line.csv", [("secondary", "S1", "on time"), ("secondary", "S2", "on time")])
    _cli(QUESTION, *first, *more, *direct, "--out", verified)
    data = json.loads((verified / "report.json").read_bytes())
    assert data["checks"][0]["verdict"] == "passed" and data["checks"][0]["basis"] == "bounded"


def test_replay_can_change_the_fault_allowance_but_cannot_move_a_boundary(tmp_path):
    base = json.loads(QUESTION.read_bytes())
    spec = tmp_path / "question.json"
    first = QUESTION.with_name("queue-first.csv")
    altered = tmp_path / "confused.csv"
    altered.write_text(first.read_text().replace(",,Coarse timer,", ",late,Coarse timer,"))
    assert "both answer and possible" in _cli(QUESTION, "--observations", altered, "--out", tmp_path, expected=2)
    base["uncertainty"]["max_faults"] = 0
    spec.write_text(json.dumps(base))
    args = [spec, "--observations", first, "--out", tmp_path / "ok"]
    assert "pending" in _cli(*args, expected=1)
    base["uncertainty"]["upper_bounds"] = [99999]
    spec.write_text(json.dumps(base))
    assert "does not match" in _cli(*args, expected=2)


def test_publication_retries_a_transient_windows_lock_but_never_overwrites_a_destination(tmp_path):
    import runpy
    from unittest.mock import Mock, patch

    import pytest

    publish = runpy.run_path(str(ROOT / "scripts/check_decisions.py"))["_publish"]
    folder, out = Mock(), tmp_path / "new"
    error = PermissionError("locked")
    error.winerror = 5
    with patch("time.sleep"):
        folder.rename.side_effect = [error, None]
        publish(folder, out)
        assert folder.rename.call_count == 2
        out.mkdir()
        folder.rename.side_effect = error
        with pytest.raises(PermissionError):
            publish(folder, out)
        assert folder.rename.call_count == 3
