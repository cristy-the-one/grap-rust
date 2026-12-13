"""Learn from observations alone. Preserve disagreements and separate predictions from measurements."""

from copy import deepcopy
import csv
import json
from pathlib import Path
import random
import shutil
import subprocess
import sys

import pytest

from grap_mcp.evidence import recordings, state_inference, trace_learning, trace_review


ROOT = Path(__file__).parents[2]
CLI = ROOT / "scripts/learn_traces.py"
EXAMPLE = ROOT / "examples/link-recordings"
TRAIN = EXAMPLE / "watcher.csv"
PROBE = EXAMPLE / "probe.candump"
MAPPING = EXAMPLE / "frames.json"
DISPUTE = EXAMPLE / "disagreement.jsonl"


def _file(tmp_path, text):
    path = tmp_path / "events.csv"
    path.write_text("run,us,event,output\n" + text)
    return path


def test_holdout_has_no_influence_on_fits_witnesses_or_experiment_selection():
    data = recordings.read([TRAIN], [PROBE], MAPPING)
    report = trace_learning.learn(data)
    fit = report["fit"]
    assert fit == trace_learning.learn(recordings.read([TRAIN]))["fit"]
    assert report["state"] == "matched"
    assert report["training"] == dict(runs=11, samples=64, new_prefixes=43, repeated_from_training=0)
    assert [p["actions"]["good"]["cuts"] for p in fit["candidates"]] == [[49999], [50000], [50001]]
    for plan in fit["candidates"]:
        assert plan["replayed"] == 43 and not plan["defaults"]
        assert plan["separation"] == dict(states=5, minimum=5, pairs=10, exact_delays=True)
        for refs, pair in zip(plan["witnesses"], plan["distinctions"], strict=True):
            for ref, path in zip(refs, pair["paths"], strict=True):
                run, = [r for r in data["runs"] if r["id"] == ref["run"]]
                assert run["split"] == "train" and len(path) == ref["step"]
                assert ref["line"] == run["steps"][len(path)-1]["line"]
                now = 0
                for expected, recorded in zip(path, run["steps"]):
                    now += expected["after_us"]
                    assert (expected["event"], now, expected["expect"]) == (
                        recorded["event"], recorded["us"], recorded["output"])
    probes = fit["experiments"]["probes"]
    assert [p["predicted"] for p in probes] == [[-1, 0, 0], [-1, -1, 0]]
    assert all("expect" not in row for probe in probes for row in probe["history"])
    assert fit["experiments"]["separated"] == 3
    assert trace_learning.learn(data, depth=4)["fit"]["experiments"]["state"] == "no_difference"
    test = report["holdout"]
    assert test["new_prefixes"] == 2 and test["repeated_from_training"] == 8
    assert test["matches"] == [2]
    assert [s["matched"] for s in test["scores"]] == [1, 2, 1]
    assert [obs[0]["line"] for obs in test["experiments"]] == [7, 13]
    assert [obs[0]["output"] for obs in test["experiments"]] == [0, -1]
    assert [f["line"] for score in test["scores"] for f in score["failures"]] == [7, 13]
    changed = deepcopy(data)
    changed["runs"][-1]["steps"][-1]["output"] = 2
    rejected = trace_learning.learn(changed)
    assert rejected["fit"] == fit
    assert rejected["state"] == "refuted" and not rejected["holdout"]["matches"]


def test_conflicts_keep_every_source_even_when_outvoted():
    result = trace_learning.learn(recordings.read([TRAIN, DISPUTE]))
    assert result["state"] == "conflict" and not result["fit"]["candidates"]
    conflict, = result["conflicts"]
    assert conflict["length"] == 3 and conflict["outputs"] == [0, 1]
    assert [r["line"] for r in conflict["rows"]] == [40, 48, 55, 62, 3]
    assert "T2/repeat · line 3" in trace_review.render(result)
    test = trace_learning.learn(recordings.read([TRAIN], [DISPUTE]))
    assert test["state"] == "conflict" and test["fit"]["state"] == "learned"
    assert len(test["fit"]["candidates"]) == 3 and test["holdout"]["matches"] == []


def test_all_conflicts_in_shortest_first_order_with_input_only_identity(tmp_path):
    file = _file(tmp_path, "one,1,x,0\none,2,x,0\ntwo,1,x,1\ntwo,2,x,1\nthree,4,x,1")
    report = trace_learning.learn(recordings.read([file]))
    assert [g["length"] for g in report["conflicts"]] == [1, 2]
    assert [row["line"] for row in report["conflicts"][0]["rows"]] == [2, 4]
    assert report["training"]["new_prefixes"] == 3


def test_first_unmodeled_event_and_repeated_holdout_do_not_claim_new_evidence(tmp_path):
    repeated = _file(tmp_path, "new,100000,miss,0\n")
    result = trace_learning.learn(recordings.read([TRAIN], [repeated]))
    assert result["state"] == "repeated" and not result["holdout"]["new_prefixes"]
    extra = _file(tmp_path, "new,100000,miss,0\nnew,123456,sleep,1\nnew,130000,miss,2")
    result = trace_learning.learn(recordings.read([TRAIN], [extra]))
    assert result["state"] == "unmodeled"
    for score in result["holdout"]["scores"]:
        failure, = score["failures"]
        assert failure["line"] == 3 and failure["predicted"] is None


def test_long_run_replays_full_tail_and_never_resets_to_fit(tmp_path):
    rows = "".join(f"a,{i*5},tick,{int(i%3==2)}\n" for i in range(1200))
    data = recordings.read([_file(tmp_path, rows)])
    result = trace_learning.learn(data)
    plan, = result["fit"]["candidates"]
    assert plan["states"] == 3 and plan["replayed"] == 1200
    assert result["fit"]["search"]["attempts"][0]["prefixes"] == 64
    data["runs"][0]["steps"][-1]["output"] = -5
    failed = trace_learning.learn(data)
    assert failed["state"] == "incomplete" and not failed["fit"]["candidates"]
    for attempt in failed["fit"]["search"]["attempts"]:
        row, = attempt["rejected"]
        assert row["line"] == 1201 and row["predicted"] == 1
    assert "line 1201" in trace_review.render(failed)
    data["runs"][0]["steps"][-1]["event"] = "wake"
    failed = trace_learning.learn(data)
    assert failed["state"] == "incomplete"
    assert failed["fit"]["search"]["attempts"][-1]["missing_events"] == ["wake"]


def test_no_fit_and_sampled_candidates_are_disclosed(tmp_path):
    data = recordings.read([_file(tmp_path, "a,0,e,0\nb,1,e,1\nc,2,e,0\nd,3,e,1")])
    result = trace_learning.learn(data)
    assert result["state"] == "no_fit" and not result["conflicts"]
    sampled = trace_learning.learn(recordings.read([TRAIN]), limit=2)
    assert sampled["fit"]["search"]["sampled"]
    assert "shortlist" in trace_review.render(sampled)


def test_input_trie_agrees_with_sorted_words_and_is_insertion_order_independent():
    rng = random.Random(26)
    for _ in range(50):
        words = [tuple((rng.choice("ab"), i // 2) for i in range(rng.randrange(1, 10))) for _ in range(12)]
        prefixes = sorted({w[:k] for w in words for k in range(1, len(w)+1)}, key=lambda p: (len(p), p))
        ids = {w: i for i, w in enumerate(prefixes, 1)}
        expected = [(ids.get(w[:-1], 0), *w[-1], len(w)) for w in prefixes]
        for order in (words, reversed(words)):
            trie = state_inference.InputTrie()
            for word in order:
                node = 0
                for i, (e, t) in enumerate(word, 1):
                    node = trie.add(node, e, t, i)
            assert trie.examples() == (expected, None)


def _cli(*args, expected=0, native=False):
    flags = [] if native else ["-I", "-S"]
    result = subprocess.run([sys.executable, *flags, CLI, *args], cwd=ROOT, timeout=30,
                            capture_output=True, encoding="utf-8", errors="replace")
    assert result.returncode == expected, result.stdout + result.stderr
    return result.stdout + result.stderr


def test_standalone_exports_and_recompute_catch_changes(tmp_path):
    copy = tmp_path / "watcher.csv"
    shutil.copyfile(TRAIN, copy)
    args = [copy, "--holdout", PROBE, "--can-map", MAPPING]
    dest = tmp_path / "result"
    assert "candidate #2" in _cli(*args, "--out", dest)
    assert "new output directory" in _cli(*args, "--out", dest, expected=2)
    assert "Reproduced" in _cli(*args, "--check", dest)
    with (dest / "experiments.csv").open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 10 and rows[4]["predicted_1"] == "-1" and rows[9]["predicted_2"] == "-1"
    page = (dest / "review.html").read_text(encoding="utf-8")
    assert "line 13" in page and "10 distinguishing pairs" in page
    assert "<script" not in page
    for name in ("experiments.csv", "record.csv", "controllers.rs", "report.json", "review.html"):
        original = (dest / name).read_bytes()
        (dest / name).write_bytes(original + b" ")
        assert f"{name} differs" in _cli(*args, "--check", dest, expected=2)
        (dest / name).write_bytes(original)
    copy.write_bytes(copy.read_bytes() + b"\n")
    assert "report.json differs" in _cli(*args, "--check", dest, expected=2)
    other = tmp_path / "disputed"
    assert "line 3 returned 0" in _cli(TRAIN, DISPUTE, "--out", other, expected=1)
    assert not (other / "controllers.rs").exists()
    assert "Reproduced" in _cli(TRAIN, DISPUTE, "--check", other, expected=1)
    missing = tmp_path / "bad"
    _cli(TRAIN, "--out", missing, "--depth", "0", expected=2)
    assert not missing.exists()


def test_blind_recording_sheet_round_trip(tmp_path):
    dest = tmp_path / "source"
    _cli(TRAIN, "--out", dest)
    template = dest / "record.csv"
    with template.open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 10 and all(r["output"] == "" for r in rows)
    assert set(rows[0]) == {"run", "us", "event", "output"}
    _cli(TRAIN, "--holdout", template, "--out", tmp_path / "unfilled", expected=2)
    copy = tmp_path / "trial.csv"
    with copy.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        for row, output in zip(rows, [0, 0, 1, 0, 0, 0, 0, 1, 0, -1], strict=True):
            writer.writerow(dict(row, output=output))
    assert "candidate #2" in _cli(TRAIN, "--holdout", copy, "--out", tmp_path / "result")
    assert "Reproduced" in _cli(TRAIN, "--check", dest)


def test_index_connects_measurements_to_witnesses_and_predictions(tmp_path):
    import pygrap
    from grap_mcp.evidence.verification import step

    dest = tmp_path / "trial"
    _cli(TRAIN, "--holdout", PROBE, "--can-map", MAPPING, "--graph", "--out", dest, native=True)
    index = json.loads((dest / "graph-index.json").read_bytes())
    graph = pygrap.IndexedKnowledgeGraph(str(dest / "graph"))
    for rank, node in index["candidates"].items():
        pairs = graph.trace_paths(node, [step("distinguished_by", "StateDistinction"),
                                         step("witnessed_at", "RecordedObservation")])["paths"]
        assert len(pairs) == 20
        traces = graph.trace_paths(node, [step("predicts", "TraceExperiment"),
                                          step("observed_at", "RecordedObservation")])["paths"]
        assert len(traces) == 2
        failures = graph.trace_paths(node, [step("refuted_at", "RecordedObservation")])["paths"]
        assert len(failures) == int(rank != "2")
    other = tmp_path / "disputed"
    _cli(TRAIN, DISPUTE, "--out", other, "--graph", native=True, expected=1)
    conflict, = json.loads((other / "graph-index.json").read_bytes())["conflicts"]
    graph = pygrap.IndexedKnowledgeGraph(str(other / "graph"))
    assert len(graph.trace_paths(conflict, [step("disagrees_at", "RecordedObservation")])["paths"]) == 5


@pytest.mark.skipif(not shutil.which("rustc"), reason="requires rustc")
def test_exported_rust_supports_held_out_timings_and_rejects_bad_inputs_without_mutating(tmp_path):
    dest = tmp_path / "trial"
    _cli(TRAIN, "--out", dest)
    source = dest / "controllers.rs"
    extra = """
#[test]
fn separate_holdout() {
    for (end, response) in [(399997, 0), (399998, -1)] {
        let mut device = candidate_2::Controller::default();
        for (now, value) in [(100000, 0), (200000, 0), (300000, 1)] {
            assert_eq!(device.step("miss", now), Some(value));
        }
        assert_eq!(device.step("good", 349998), Some(0));
        assert_eq!(device.step("miss", 1), None);
        assert_eq!(device.step("unknown", u64::MAX), None);
        assert_eq!(device.step("good", end), Some(response));
    }
}
"""
    (dest / "test.rs").write_text(source.read_text(encoding="utf-8") + extra, encoding="utf-8")
    subprocess.run(["rustc", "--edition=2021", "-Dwarnings", "--test", "test.rs", "-o", "check.exe"],
                   cwd=dest, capture_output=True, check=True, timeout=60)
    result = subprocess.run([dest / "check.exe"], capture_output=True, check=True, timeout=20)
    assert b"4 passed" in result.stdout
