"""Independent expectations must work without earlier tests or known good program output."""

from fractions import Fraction
from hashlib import sha256
import json
import subprocess
import sys

import pygrap
import pytest

from grap_mcp.evidence.cargo_impact import load_links
from grap_mcp.evidence.cargo_laws import SOURCE, compile_laws, distribution
from grap_mcp.evidence.cargo_project import CargoProject
from grap_mcp.evidence.challenge import _outcome, challenge
from grap_mcp.evidence.impact_archive import read_campaign
from grap_mcp.evidence.verification import step
from .test_cargo_impact import ROOT, cargo


FUNCTION = "src/lib.rs::snap"


def _write(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _law(**fields):
    return dict(dict(id="stable", requirement="R", kind="i32_idempotent", inputs=[2, -3, 0]), **fields)


def _clamp(lo=-10, hi=30):
    return dict(id="bounds", requirement="R", kind="i32_clamp", lower=lo, upper=hi)


def _rules(root, *laws):
    return _write(root / "laws.json", dict(version=1, project="sample", laws=laws))


def _profile(root, tests=()):
    req = dict(id="R", functions=[FUNCTION], tests=tests, claim="Repeat <script> once & then twice.")
    return _write(root / "links.json", dict(version=1, project="sample", requirements=[req]))


@pytest.fixture
def sample(tmp_path):
    root = tmp_path / "sample"
    (root / "src").mkdir(parents=True)
    (root / "Cargo.toml").write_text('[package]\nname="sample"\nversion="0.1.0"\nedition="2021"\n')
    (root / "src/lib.rs").write_text("pub fn snap(x: i32) -> i32 { x - x }\n")
    _profile(root)
    _rules(root, _law(), _law(id="ascending", kind="i32_nondecreasing"))
    return root


def _command(root, out, *options, code=0):
    args = [sys.executable, ROOT / "scripts/challenge.py", root, "--profile", root / "links.json",
            "--laws", root / "laws.json", "--out", out, "--json", *options]
    proc = subprocess.run(args, capture_output=True)
    assert proc.returncode == code, (proc.stderr, proc.stdout[-800:])
    if not proc.stdout:
        assert code == 2 and b"error:" in proc.stderr and b"Traceback" not in proc.stderr
        return proc.stderr.decode("utf-8", "replace")
    result = json.loads(proc.stdout)
    assert result == json.loads((out / "challenge.json").read_bytes())
    assert result["source_sha256"] == sha256((out / SOURCE).read_bytes()).hexdigest()
    html = (out / "review.html").read_text(encoding="utf-8")
    assert "<script>" not in html and "&lt;script&gt;" in html
    assert not (root / SOURCE).exists()
    if "evidence_sha256" in result:
        assert result["evidence_sha256"] == sha256((out / "evidence/report.json").read_bytes()).hexdigest()
    return result


def test_preview_is_deterministic_without_cargo_or_observed_outputs(sample, tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    first = _command(sample, a)
    assert first["state"] == "preview" and not (a / "evidence/report.json").exists()
    assert first["laws"]["ascending"]["cases"] == [dict(x=-3, y=0), dict(x=0, y=2)]
    (sample / "src/lib.rs").write_text('pub fn snap(_: i32) -> i32 { panic!("do not execute") }')
    second = _command(sample, b, "--mutate", FUNCTION)
    assert first["revision"] != second["revision"] and (a / SOURCE).read_bytes() == (b / SOURCE).read_bytes()
    assert (b / second["impact"]).exists()
    assert _command(sample, a, code=2)
    assert _command(sample, tmp_path / "bad", "--timeout", "nan", code=2)
    (sample / "tests").mkdir()
    (sample / SOURCE).write_bytes((a / SOURCE).read_bytes())
    repeated = challenge(CargoProject(sample), a / "profile.json", sample / "laws.json", tmp_path / "c")
    assert repeated["revision"] == repeated["candidate_revision"]
    assert (a / "profile.json").read_bytes() == (tmp_path / "c/profile.json").read_bytes()


@pytest.mark.parametrize("laws", [
    [], [_law(), _law()], [_law(kind="freeform")], [_law(requirement="absent")], [_law(id="x(){}")],
    [_law(inputs=[])], [_law(inputs=[2**31])], [_law(inputs=[False])], [_law(inputs=[3, 3])],
    [_clamp(3, 2)], [_clamp(False, 2)], [_clamp(-1, 2**31)],
    [_law(kind="i32_nondecreasing", inputs=[1])], [_law(code="panic!()")],
    [_law(inputs=list(range(512))), _law(id="also")], [_law(kind="rrf_page", smoothing=[1])],
])
def test_bad_rules_rejected_before_output(sample, tmp_path, laws):
    out = tmp_path / "out"
    with pytest.raises(ValueError):
        challenge(CargoProject(sample), sample / "links.json", _rules(sample, *laws), out)
    assert not out.exists()


def test_candidate_does_not_replace_an_existing_target_or_escape_snapshot(sample, tmp_path):
    p = CargoProject(sample)
    for path in ["../escape.rs", "tests/../../bad.rs", "tests/lib.rs", "src/other.rs"]:
        with pytest.raises(ValueError):
            p.with_test_sources({path: b""})
    with pytest.raises(ValueError, match="already in use"):
        p.with_test_sources({SOURCE: b"", "tests/GRAP_LAWS.rs": b""})
    (sample / "tests").mkdir()
    (sample / SOURCE).write_bytes(b"// owned by project\n")
    with pytest.raises(ValueError, match="already exists"):
        challenge(CargoProject(sample), sample / "links.json", sample / "laws.json", tmp_path / "out")
    assert (sample / SOURCE).read_bytes() == b"// owned by project\n"


def test_clamp_probes_both_sides_of_bounds_without_i32_overflow(sample):
    p = CargoProject(sample)
    links, _ = load_links(p, sample / "links.json")
    for lo, hi in [(-10, 30), (0, 0), (-(2**31), 2**31 - 1), (2**31 - 1, 2**31 - 1)]:
        laws, _, _ = compile_laws(p, links, _rules(sample, _clamp(lo, hi)))
        points = {case["x"]: case["expected"] for case in laws["bounds"]["cases"]}
        assert all(-(2**31) <= x < 2**31 and lo <= y <= hi for x, y in points.items())
        assert points[-(2**31)] == points[lo] == lo and points[2**31 - 1] == points[hi] == hi
        if (lo, hi) == (-10, 30):
            assert [points[x] for x in (-11, -9, 0, 10, 29, 31)] == [-10, -9, 0, 10, 29, 30]


def test_grap_oracles_are_exact_and_bounded(tmp_path):
    p = CargoProject(ROOT)
    links, _ = load_links(p, ROOT / "examples/grap-impact.json")
    path = ROOT / "examples/grap-laws.json"
    laws, _, rust = compile_laws(p, links, path)
    assert len(laws) == 4 and sum(len(l["cases"]) for l in laws.values()) == 85
    assert laws["balanced_channels"]["cases"][6] == dict(width=3, smoothing=2, expected_score="47/60")
    assert laws["balanced_page"]["cases"][3] == dict(smoothing=13, expected_score="337/1680")
    assert distribution(3, 60, 1) == [Fraction(1, 5), 0, Fraction(3, 10), Fraction(1, 2)]
    assert all(sum(map(Fraction, c["expected_by_id"])) == 1 for c in laws["live_probability"]["cases"])
    assert b"rrf_term" not in rust and b"rrf_score" not in rust
    scores = p.functions["src/ranking.rs::rrf_score"]["edits"]
    assert [s["operator"] for s in scores] == ["skip_sort"]
    doc = json.loads(path.read_bytes())
    doc["laws"][0]["smoothing"] = list(range(1, 200))
    with pytest.raises(ValueError, match="more than 512"):
        compile_laws(p, links, _write(tmp_path / "oversize.json", doc))


@pytest.mark.parametrize("change", [dict(line=8), dict(column=3), dict(message="case 2: x"),
                                    dict(state="passed"), dict(hits=["1-1"])])
def test_inconsistent_observations_do_not_create_witnesses(change):
    trial = dict(state="assertion", hits=[], line=7, column=1, message="case 1: x")
    law = dict(cases=[dict(x=0)])
    malformed = ("case 2: x", "case 0: x", "other", "case 1: " + "x" * 292)
    for a, b in [(trial, dict(trial, **change))] + [(dict(trial, message=m),) * 2 for m in malformed]:
        assert _outcome(law, dict(state="incomplete", trials=[a, b])) == "incomplete"
        assert "witness" not in law


@cargo
@pytest.mark.parametrize("earlier", [False, True])
def test_measures_first_or_additional_detection_and_reloads_graph(sample, tmp_path, earlier):
    if earlier:
        (sample / "tests").mkdir()
        (sample / "tests/prior.rs").write_text("#[test]\nfn zero() { assert_eq!(sample::snap(0), 0); }\n")
        _profile(sample, ["prior::zero"])
    out = tmp_path / "measured"
    result = _command(sample, out, "--mutate", FUNCTION, "--run")
    assert result["state"] == "passed"
    row, = result["measurements"]
    assert row["state"] == ("additional" if earlier else "first")
    assert row["earlier_tests"] == int(earlier)
    detection, = row["detections"]
    assert detection["law"] == "stable"
    assert read_campaign(out / "evidence")["exit_code"] == 0
    graph = pygrap.IndexedKnowledgeGraph(str(out / "evidence/graph"))
    paths = graph.trace_paths(result["laws"]["stable"]["node"], [step("detects", "ImpactAssessment")])
    assert paths["paths"][0][0]["to"] == detection["assessment"]


@cargo
@pytest.mark.parametrize("options", [(), ("--mutate", FUNCTION)])
def test_two_assertion_failures_on_unmodified_code_are_counterexamples(sample, tmp_path, options):
    (sample / "src/lib.rs").write_text("pub fn snap(x: i32) -> i32 { x + 1 }")
    out = tmp_path / "broken"
    result = _command(sample, out, "--run", *options, code=1)
    assert result["state"] == "counterexample" and not result["measurements"]
    law = result["laws"]["stable"]
    assert law["witness"]["inputs"] == {"x": -3}
    assert law["witness"]["observed"] == "f(-3) = -2, f(-2) = -1"
    assert all((out / "evidence" / path).exists() for path in law["logs"])
    assert result["laws"]["ascending"]["state"] == "passed"
    graph = pygrap.IndexedKnowledgeGraph(str(out / "evidence/graph"))
    paths = graph.trace_paths(law["node"], [step("violated_by", "Counterexample")])
    assert paths["paths"][0][0]["properties"]["line"] == law["witness"]["line"]


@cargo
def test_internal_panic_is_incomplete_and_an_undetected_change_is_a_gap(sample, tmp_path):
    _rules(sample, _law(kind="i32_nondecreasing"))
    gap = _command(sample, tmp_path / "gap", "--run", "--mutate", FUNCTION, code=1)
    assert gap["state"] == "gaps" and gap["measurements"][0]["state"] == "missed"
    (sample / "src/lib.rs").write_text('pub fn snap(_: i32) -> i32 { panic!("case 1: fake") }')
    invalid = _command(sample, tmp_path / "panic", "--run", code=2)
    assert invalid["state"] == "incomplete" and "witness" not in invalid["laws"]["stable"]


@cargo
def test_constant_output_passes_relations_but_fails_an_independent_clamp_expectation(sample, tmp_path):
    _rules(sample, _law(), _law(id="ascending", kind="i32_nondecreasing"), _clamp())
    report = _command(sample, tmp_path / "constant", "--run", code=1)
    assert report["existing"] == {}
    assert [law["state"] for law in report["laws"].values()] == ["passed", "passed", "counterexample"]
    assert report["laws"]["bounds"]["witness"]["inputs"] == dict(x=-(2**31), expected=-10)
    (sample / "src/lib.rs").write_text("pub fn snap(x: i32) -> i32 { x.clamp(-10, 30) }")
    fixed = _command(sample, tmp_path / "clamp", "--run")
    assert fixed["state"] == "passed" and report["source_sha256"] == fixed["source_sha256"]


@cargo
def test_unrelated_law_is_still_checked_when_mutations_are_narrowed(sample, tmp_path):
    with (sample / "src/lib.rs").open("a") as source:
        source.write("pub fn second(x: i32) -> i32 { x + 1 }\n")
    profile = json.loads((sample / "links.json").read_bytes())
    profile["requirements"].append(dict(id="S", claim="Stable", functions=["src/lib.rs::second"], tests=[]))
    _write(sample / "links.json", profile)
    _rules(sample, _law(), _law(requirement="S", id="other"))
    result = _command(sample, tmp_path / "other", "--run", "--mutate", FUNCTION, code=1)
    assert result["laws"]["other"]["state"] == "counterexample" and not result["measurements"]


@cargo
def test_failing_prior_control_blocks_complete_result(sample, tmp_path):
    (sample / "tests").mkdir()
    (sample / "tests/prior.rs").write_text("#[test]\nfn old() { assert_eq!(sample::snap(0), 1); }\n")
    _profile(sample, ["prior::old"])
    result = _command(sample, tmp_path / "old", "--run", code=2)
    assert result["state"] == "incomplete" and result["existing"]["prior::old"] == "incomplete"
    assert all(law["state"] == "passed" for law in result["laws"].values())
