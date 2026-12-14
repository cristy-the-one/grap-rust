"""Asynchronous DBC captures. Only recorded messages and explicit timing assumptions supply evidence."""

import csv
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys

import pytest

from grap_mcp.evidence import recordings, signal_capture, signal_delays, signal_review


ROOT = Path(__file__).parents[2]
EXAMPLE = ROOT / "examples/display-signals"
DBC = EXAMPLE / "display.dbc"
PROFILE = EXAMPLE / "signals.json"
TOGETHER = EXAMPLE / "together.candump"
APART = EXAMPLE / "apart.candump"
GAP = EXAMPLE / "gap.candump"
CLI = ROOT / "scripts/learn_traces.py"


def _read(test=()):
    return signal_capture.read([TOGETHER], test, DBC, PROFILE)


def test_shared_frame_reader_preserves_existing_paired_report_bytes():
    paired = ROOT / "examples/link-recordings"
    data = recordings.read([paired / "watcher.csv"], [paired / "probe.candump"], paired / "frames.json")
    assert list(data["sources"][1]) == [
        "id", "name", "bytes", "sha256", "ignored_frames", "resets", "split", "runs", "samples"]


def test_separate_recording_disambiguates_rules_and_narrows_one_common_delay():
    recordings = _read([APART])
    assert recordings["dbc"]["sha256"] == sha256(DBC.read_bytes()).hexdigest()
    assert recordings["sources"][0]["ignored_frames"] == 1
    assert [r["id"] for r in recordings["runs"]] == ["T1/1", "H1/1", "H1/2", "H1/3"]
    a = recordings["runs"][0]["samples"]
    assert a["dark"][0] == dict(line=2, us=0, raw=400, value="200.0", level=0)
    assert a["dark"][5]["raw"] == 40 and a["dark"][5]["level"] == 1
    assert a["lamps"][5]["level"] == a["response"][6]["level"] == 1
    assert [a[k][0]["us"] for k in ("dark", "lamps", "response")] == [0, 2000, 4000]
    training = signal_delays.analyze(_read())
    result = signal_delays.analyze(recordings)
    assert result["fit"] == training["fit"]
    assert result["experiments"] == training["experiments"]
    fit, final = result["fit"], result["holdout"]
    assert fit["possible"] == fit["supported"] == ["H1", "H3", "H5", "H7"]
    assert [p["levels"] for p in training["experiments"]] == [dict(dark=0, lamps=1), dict(dark=1, lamps=0)]
    assert final["observations"]["P1"] == [dict(run="H1/1", line=13, us=34000, observed=0)]
    assert final["observations"]["P2"][0]["line"] == 28
    assert final["possible"] == final["supported"] == ["H5"]
    assert fit["scores"]["H5"]["possible_us"] == [[2001, 21999]]
    selected = final["scores"]["H5"]
    assert selected["possible_us"] == selected["supported_us"] == [[14001, 15999]]
    assert [(ref["line"], ref["excluded_us"]) for ref in selected["counterexamples"]] == [
        (53, [2001, 14000]), (54, [16000, 21999])]
    assert selected["replay"]["matched"] == [9, 3] and selected["replay"]["unknown"] == 6
    assert selected["replay"]["delay_us"] == 15000
    assert selected["replay"]["examples"][1]["inputs"] == [
        dict(signal="dark", level=1, lines=[48]), dict(signal="lamps", level=1, lines=[49])]


def test_missing_frames_do_not_fill_a_gap_or_count_as_a_trial():
    data = _read([GAP])
    result = signal_delays.analyze(data)
    run = data["runs"][-1]
    assert run["gaps"] == [dict(signal="dark", duration_us=60000, lines=[2, 10])]
    assert result["state"] == "insufficient"
    assert result["holdout"]["possible"] == result["fit"]["possible"]
    assert result["holdout"]["observations"] == {"P1": [], "P2": []}
    assert result["holdout"]["scores"]["H1"]["replay"]["unknown"] == 1
    assert result["holdout"]["scores"]["H5"]["replay"]["unknown"] == 0
    assert "60,000 µs gap" in signal_review.render(result)


def _file(tmp_path, name, content):
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    return path


def test_signed_multiplexed_signal_extended_id_fd_and_inactive_branch(tmp_path):
    dbc = _file(tmp_path, "mux.dbc", '''
VERSION ""
NS_ :
BS_:
BU_: Sender Monitor
BO_ 2147484161 Muxed: 2 Sender
 SG_ Mode M : 0|4@1+ (1,0) [0|15] "" Monitor
 SG_ Value m1 : 8|8@1- (0.1,-1) [-14|12] "V" Monitor
 SG_ Other m2 : 8|8@1+ (1,0) [0|255] "" Monitor
BO_ 513 Display: 1 Monitor
 SG_ Night : 0|1@1+ (1,0) [0|1] "" Sender
''')
    profile = json.loads(PROFILE.read_bytes())
    profile.pop("reset_id")
    profile["inputs"] = {"low": dict(signal="Muxed.Value", op="le", value=-1.1, max_gap_us=30)}
    selection = _file(tmp_path, "mux.json", json.dumps(profile))
    log = _file(tmp_path, "capture.log", """(8.998000) can1 201#FF
(8.999990) can0 00000201##101FF
(9.000000) can0 00000201##10200
(9.000001) can0 201#01
(9.000010) can0 00000201##101FF
""")
    capture = signal_capture.read([log], [], dbc, selection)
    assert capture["sources"][0]["ignored_frames"] == 1
    assert capture["config"]["signals"]["low"]["identifier"] == "00000201"
    run, = capture["runs"]
    assert run["origin_us"] == 8999990 and run["reset_line"] is None
    samples = run["samples"]["low"]
    assert samples[0] == dict(us=0, raw=-1, value="-1.1", level=1, line=2)
    assert samples[1] == dict(us=10, raw=None, value=None, level=None, line=3)
    assert signal_delays._segments(samples, 30) == [[0, 0, 1], [20, 20, 1]]
    assert run["samples"]["response"][0]["us"] == 11


@pytest.mark.parametrize("text, reason", [
    ("(1.0) can0 201#8002", "before first reset"),
    ("(1.0) can0 700#\n(1.1) can0 201#00", "expects 2 bytes"),
    ("(1.0) can0 700#\n(1.1) can0 201#800200", "expects 2 bytes"),
    ("(1.0) can0 700#\n(1.1) can0 201#8002\n(1.1) can0 201#0019", "same timestamp"),
    ("(1.0) can0 700#\n(1.1) can0 201#8002\n(1.05) can0 215#00", "backwards"),
    ("(1.0) can0 700#\n(1.2) can0 700#", "empty run"),
    ("(1.0) can0 700#\n(1.1) can1 215#00", "empty final run"),
])
def test_bad_frame_timing_and_length_are_rejected(tmp_path, text, reason):
    path = _file(tmp_path, "test.log", text)
    with pytest.raises(ValueError, match=reason):
        signal_capture.read([path], [], DBC, PROFILE)


@pytest.mark.parametrize("change", [
    dict(delay_us=[True, 5]), dict(delay_us=[10, 0]), dict(delay_us=[1, 2**64]),
    dict(extra="x"), dict(reset_id="201"), dict(channel="can 0"), dict(inputs={}),
    dict(inputs={"response": {}}), dict(output={"new": 9}),
])
def test_profile_schema_and_limits(tmp_path, change):
    profile = dict(json.loads(PROFILE.read_bytes()), **change)
    path = _file(tmp_path, "test.json", json.dumps(profile))
    with pytest.raises(ValueError):
        signal_capture.read([TOGETHER], [], DBC, path)


@pytest.mark.parametrize("change", [
    dict(op="maybe"), dict(value=True), dict(max_gap_us=0),
    dict(signal="NoSuch.Signal"), dict(signal="Display.Night"), dict(signal="Lighting.Missing"),
])
def test_signal_definition_errors(tmp_path, change):
    profile = json.loads(PROFILE.read_bytes())
    profile["inputs"]["lamps"].update(change)
    path = _file(tmp_path, "test.json", json.dumps(profile))
    with pytest.raises(ValueError):
        signal_capture.read([TOGETHER], [], DBC, path)


def _cli(*args, expected=0):
    result = subprocess.run([sys.executable, CLI, *args], cwd=ROOT, timeout=30, capture_output=True,
                            encoding="utf-8", errors="replace")
    assert result.returncode == expected, result.stdout + result.stderr
    return result.stdout + result.stderr


def test_cli_freezes_trials_replays_inputs_and_preserves_auditable_graph_paths(tmp_path):
    import pygrap
    from grap_mcp.evidence.verification import step

    train, dest = tmp_path / "train", tmp_path / "holdout"
    copy = tmp_path / "display.dbc"
    copy.write_bytes(DBC.read_bytes())
    args = [TOGETHER, "--dbc", copy, "--signals", PROFILE]
    held = [*args, "--holdout", APART]
    assert "4 explanations" in _cli(*args, "--out", train)
    assert "dark AND lamps" in _cli(*held, "--out", dest, "--graph")
    assert "Reproduced" in _cli(*held, "--check", dest)
    assert not (dest / "controllers.rs").exists()
    for name in ("record.csv", "experiments.csv"):
        assert (dest / name).read_bytes() == (train / name).read_bytes()
    with (train / "record.csv").open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 2 and all(r["observed"] == "" and r["source_line"] == "" for r in rows)
    assert not any("predicted" in key for key in rows[0])
    page = (dest / "review.html").read_text(encoding="utf-8")
    assert "<svg" in page and "14,001–15,999" in page and "line 54" in page and "<script" not in page
    index = json.loads((dest / "graph-index.json").read_bytes())
    graph = pygrap.IndexedKnowledgeGraph(str(dest / "graph"))
    h5 = index["rules"]["H5"]
    trials = graph.trace_paths(h5, [step("predicts", "SignalExperiment"),
                                    step("observed_at", "SignalSample")])["paths"]
    assert len(trials) == 4
    cited = graph.trace_paths(h5, [step("contradicted_by", "DelayComparison", split="holdout"),
                                   step("observed_at", "SignalSample"),
                                   step("decoded_as", "DbcSignal")])["paths"]
    assert len(cited) == 2 and {p[-1]["to"] for p in cited} == {index["signals"]["response"]}
    inputs = graph.trace_paths(h5, [step("supported_by", "DelayComparison", split="holdout"),
                                    step("uses_sample", "SignalSample"),
                                    step("decoded_as", "DbcSignal")])["paths"]
    assert {p[-1]["to"] for p in inputs} == {index["signals"][k] for k in ("dark", "lamps")}
    copy.write_bytes(copy.read_bytes() + b"\n")
    assert "report.json differs" in _cli(*held, "--check", dest, expected=2)


def test_cli_insufficient_and_invalid_inputs(tmp_path):
    dest = tmp_path / "test"
    args = [TOGETHER, "--signals", PROFILE]
    assert "together" in _cli(*args, "--out", dest, expected=2)
    args += ["--dbc", DBC]
    assert "paired recordings" in _cli(*args, "--out", dest, "--limit", "3", expected=2)
    assert "duplicates" in _cli(*args, "--holdout", TOGETHER, "--out", dest, expected=2)
    assert not dest.exists()
    assert "Insufficient" in _cli(*args, "--holdout", GAP, "--out", dest, expected=1)
    assert "Reproduced" in _cli(*args, "--holdout", GAP, "--check", dest, expected=1)
