"""End-to-end communication analysis, with training-only plans and native evidence links."""

import csv
import json
from pathlib import Path
import subprocess
import sys

from grap_mcp.evidence import signal_capture, signal_chain


ROOT = Path(__file__).parents[2]
P = ROOT / "examples" / "task-chain"
DB = P / "cluster.dbc"
PROFILE = P / "inboxes.json"
BASELINE = P / "inbox-baseline.candump"


def _recordings(*cases):
    return signal_capture.read([BASELINE], [P / f"inbox-{case}.candump" for case in cases], DB, PROFILE)


def test_late_capture_cannot_replace_the_startup_test_or_contribute_false_support():
    late = signal_chain.analyze(_recordings("steps"))
    assert late["holdout"]["possible"] == ["C2", "C3"]
    assert late["holdout"]["observations"]["P1.1"] == []
    step = late["plan"]["experiments"][0]
    assert step["edge_us"] == [0, 0] and step["readings"][0]["sources"]["C2"] is None
    assert late["plan"]["startup_only"] == [
        dict(rules=["C2", "C3"], same_from_us=45000, last_difference_us=[5000, 44999])]
    data = _recordings("steps", "startup")
    # The high signal at time zero is enough to check C2's reset prediction.
    # It does not confirm holding the input through the read without a later sample.
    data["runs"][-1]["samples"]["dark"].pop()
    early = signal_chain.analyze(data)["holdout"]
    assert early["possible"] == ["C3"] and not early["observations"]["P1.1"]
    # A reset prediction may contradict a measurement, but can never count as a forced low.
    data = _recordings("startup")
    data["runs"][-1]["samples"]["response"][0]["level"] = 0
    early = signal_chain.analyze(data)["holdout"]
    assert early["possible"] == ["C2"] and not early["supported"]
    assert early["scores"]["C2"]["matched"] == [0, 0]


def test_rejected_new_writes_explain_a_different_capture():
    report = signal_chain.analyze(_recordings("reject"))
    assert report["holdout"]["supported"] == ["C4"]
    ref, = (r for r in report["holdout"]["scores"]["C4"]["examples"] if r["observed"])
    assert ref["age_us"] == 66000 and ref["reaction"]["latency_us"] == 65000
    assert ref["path"][-1]["inbox"] == dict(write_us=20000, latest_us=80000, behind_us=60000,
                                             offered=9, dropped=5, pending=1)


def test_periodic_loss_explains_a_missed_step_and_a_fresh_read_one_poll_later():
    result = signal_chain.analyze(_recordings("loss"))["holdout"]
    assert result["possible"] == result["supported"] == ["C5"]
    high, low = result["scores"]["C5"]["examples"]
    assert low["line"] == 12 and low["source_us"] == 30000
    missed = low["path"][-1]["inbox"]
    assert missed["latest_us"] == 40000 and missed["dropped"] == 2
    assert high["line"] == 14 and high["source_us"] == 80000
    delivery = high["reaction"]["path"][-1]
    assert delivery["skipped"] == "lost" and delivery["refresh_us"] == 40000
    assert delivery["inbox"]["behind_us"] == 0 and delivery["inbox"]["dropped"] == 3


def test_joint_search_keeps_the_gateway_and_finds_hidden_loss_on_the_original_four_task_route():
    def analyze(*captures):
        held = [P / "with-relay.candump", *(P / name for name in captures)]
        return signal_chain.analyze(signal_capture.read(
            [P / "baseline.candump"], held, DB, P / "inbox-chain.json"))

    before = analyze()
    assert len(before["rules"]) == 20 and len(before["fit"]["possible"]) == 10
    assert before["holdout"]["supported"] == ["C11", "C19"]
    rules = {rule["id"]: rule for rule in before["rules"]}
    assert [rules[key]["latency"]["range_us"] for key in ("C11", "C19")] == [
        [25000, 124999], [25000, 184999]]
    for key in ("C11", "C19"):
        assert [s["name"] for s in rules[key]["stages"]] == ["sample", "process", "publish", "render"]
        assert rules[key]["stages"][2]["transfer_us"] == [1000, 20000]
    trial = next(t for t in before["plan"]["experiments"] if t["id"] == "P4")
    read, = trial["readings"]
    assert trial["edge_us"] == [140001, 150000] and read["read_us"] == [225000, 324999]
    assert read["sources"]["C11"] == 200000 and read["sources"]["C19"] == 140000

    after = analyze("inbox-chain-loss.candump")
    assert before["plan"] == after["plan"]
    result = after["holdout"]
    assert result["possible"] == result["supported"] == ["C19"]
    assert result["observations"]["P4.1"] == [
        dict(run="H2/1", line=10, us=227000, observed=0, edge_us=[145000, 145000])]
    failure = result["scores"]["C11"]["failure"]
    assert failure["line"] == 10 and failure["source_us"] == 200000
    ref, = (r for r in result["scores"]["C19"]["examples"] if "reaction" in r)
    assert ref["line"] == 13 and ref["age_us"] == 27000
    response = ref["reaction"]
    assert response["latency_us"] == 180000 and response["previous_source_us"] == 140000
    assert [s["us"] for s in response["path"]] == [150000, 162000, 205000, 325000]
    assert [s["inbox"]["write_us"] for s in response["path"][1:]] == [160000, 202000, 305000]
    assert response["path"][-1]["skipped"] == "lost"


def _run(*args):
    return subprocess.run([sys.executable, ROOT / "scripts/learn_traces.py", BASELINE, "--dbc", DB,
                           "--signals", PROFILE, *args], cwd=ROOT, timeout=40, capture_output=True,
                          text=True, check=True).stdout


def test_policy_reports_freeze_worksheets_and_link_inferred_drops_to_measurements(tmp_path):
    import pygrap
    from grap_mcp.evidence.verification import step

    train, dest = tmp_path / "training", tmp_path / "validated"
    assert "5 task chains remain" in _run("--out", train)
    held = ["--holdout", P / "inbox-steps.candump", "--holdout", P / "inbox-startup.candump"]
    summary = _run(*held, "--out", dest, "--graph")
    assert "FIFO 2, evict oldest" in summary and "from 45 ms onward" in summary
    assert "Reproduced" in _run(*held, "--check", dest)
    for f in ("experiments.csv", "record.csv"):
        assert (dest / f).read_bytes() == (train / f).read_bytes()
    report = json.loads((dest / "report.json").read_bytes())
    original = json.loads((train / "report.json").read_bytes())
    for key in ("rules", "plan", "fit"):
        assert report[key] == original[key]
    assert report["holdout"]["possible"] == ["C3"]
    assert report["holdout"]["scores"]["C2"]["reason"] == "reset"
    assert [r["latency"]["range_us"] for r in report["rules"]] == [
        [5000, 44999], [15000, 54999], [5000, 54999], [5000, 114999], [5000, 54999]]
    with (dest / "record.csv").open(newline="") as stream:
        first = next(csv.DictReader(stream))
    assert first["before"] == first["after"] == "50.0" and first["change_from_us"] == "0"
    assert not any(key.startswith(("predicted_", "source_us_")) for key in first)
    with (dest / "experiments.csv").open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert rows[0]["source_us_C2"] == "reset" and rows[0]["source_us_C3"] == "0"
    assert all(None not in row and None not in row.values() for row in rows)
    with (dest / "task-chains.csv").open(newline="") as stream:
        queue, = [r for r in csv.DictReader(stream) if r["chain"] == "C3" and r["stage"] == "publish"]
    assert queue["delivery_overflow"] == "drop_oldest" and queue["delivery_capacity"] == "2"
    page = (dest / "review.html").read_text(encoding="utf-8")
    assert "Start high" in page and "was evicted" in page and "Behind latest" in page
    assert "C2<small>Reset value" in page and "C2, C3<small>Input at 70 ms" in page
    assert "Periodic tasks read the latest delivered value" not in page
    graph = pygrap.IndexedKnowledgeGraph(str(dest / "graph"))
    index = json.loads((dest / "graph-index.json").read_bytes())
    c3 = index["rules"]["C3"]
    c2 = index["rules"]["C2"]
    reset = step("contradicted_by", "ChainComparison", split="holdout", source_us="reset")
    assert graph.trace_paths(c2, [reset, step("observed_at", "SignalSample")])["paths"]
    assert graph.trace_paths(c2, [step("predicts", "SignalExperiment", source_us="reset")])["paths"]

    def paths(*steps):
        return graph.trace_paths(c3, list(steps))["paths"]

    assert paths(step("includes", "PeriodicTask"), step("delivers_to", "PeriodicTask", kind="fifo",
                                                        overflow="drop_oldest", capacity="2"))
    assert paths(step("same_after_startup", "SteadyEndpointEquivalence", from_us="45000"))
    match = step("supported_by", "ChainComparison", split="holdout", source_us="110000")
    assert paths(match, step("observed_at", "SignalSample"))
    assert paths(match, step("sample_path", "TaskTiming"),
                 step("executes", "PeriodicTask", write_us="110000", dropped="8", pending="1"))
    assert paths(match, step("step_response", "TaskTiming"),
                 step("executes", "PeriodicTask", skipped="evicted", refresh_us="30000"))
