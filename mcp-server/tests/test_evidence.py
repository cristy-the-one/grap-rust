"""Synthetic evidence only. No external ZIP, network or pytest fixture execution."""

import hashlib
import json
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from zipfile import ZipFile

import pygrap
import pytest

from grap_mcp.evidence.bundle import Artifact, Bundle
from grap_mcp.evidence.com import trace_signal
from grap_mcp.evidence.definitions import definitions
from grap_mcp.evidence.runs import reports
from grap_mcp.evidence.verification import Verification


def artifact(path, kind, text, run=None):
    data = text.encode()
    if run is not None:
        path = f"_ci/actions-run-{run}/attempt-1/{path}"
    return Artifact("demo", "aabb", kind, path, hashlib.sha256(data).hexdigest(), None, run, data)


def archive(path, files, corrupt=False):
    with ZipFile(path, "w") as z:
        rows = []
        for f in files:
            name = f"raw/{f.project}/{f.revision}/{f.path}"
            z.writestr("demo/" + name, f.data + (b"!" if corrupt else b""))
            rows.append(json.dumps(dict(project=f.project, revision=f.revision, path=name,
                                        sha256=f.sha256, kind=f.kind, run_id=f.run_id)))
        z.writestr("demo/manifest.jsonl", "\n".join(rows))
        z.writestr("demo/tools/run.py", "raise AssertionError()")
        z.writestr("demo/references.jsonl", "never used as evidence")
    return path


def test_bundle_verifies_bytes_before_use_and_refuses_ambiguous_revision(tmp_path):
    a = artifact("r.rst", "requirement_source", "hi")
    b = replace(a, revision="aabc")
    bundle = Bundle.load(archive(tmp_path / "ok.zip", [a, b]))
    assert bundle.select("demo", "aabb") == [a]
    with pytest.raises(ValueError, match="one revision"):
        bundle.select("demo", "aa")
    with pytest.raises(ValueError, match="SHA-256"):
        Bundle.load(archive(tmp_path / "bad.zip", [a], corrupt=True))
    with pytest.raises(ValueError, match="mis-scoped"):
        Bundle.load(archive(tmp_path / "escape.zip", [replace(a, path="../outside")]))


REQ = """.. comp_req:: Buffer size
   :id: R1

   The buffer has a configurable size.

.. comp_req:: FIFO
   :id: R2
"""

TEST = """
raise AssertionError("importing archived code is a bug")
class TestPower:
    @pytest.fixture(params=range(1, 3))
    def size(self, request):
        exponent = request.param
        count = 2 ** exponent
        if count > limit():
            pytest.xfail()
        return count
    @add_test_properties(partially_verifies=["R1"])
    def test_size(self):
        assert results.return_code == ResultCode.SUCCESS

class TestRaw:
    @pytest.fixture(params=[0, 1, 2**8 - 1])
    def size(self, request):
        return request.param
    @add_test_properties(partially_verifies=["R1"])
    def test_size(self):
        assert results.return_code == ResultCode.PANIC
"""

XML = """<testsuites><testsuite timestamp="2025-01-03T02:00:00Z">
  <testcase file="t.py" classname="t.TestPower" name="test_size[1]">
    <properties><property name="PartiallyVerifies" value="R1"/></properties>
  </testcase>
  <testcase file="t.py" classname="t.TestRaw" name="test_size[1]">
    <skipped message="missing platform"/>
  </testcase>
</testsuite></testsuites>"""


def api(run, sha="aabb", start="2025-01-03T01:00:00Z"):
    return artifact("api/run.json", "ci_api_metadata", json.dumps(dict(
        id=run, head_sha=sha, run_attempt=1, event="push", run_started_at=start)), run)


def corpus():
    return [
        artifact("r.rst", "requirement_source", REQ),
        artifact("src.rs", "implementation_source", "// req-Id: R1\n// req-Id: R2"),
        artifact("t.py", "test_definition", TEST),
        api(77),
        artifact("logs/direct", "ci_job_log", """python -m pytest
t.py::TestPower::test_size[1] PASSED
t.py::TestRaw::test_size[1] PASSED
other/t.py::TestRaw::test_size[1] PASSED
t.py::TestPower::test_size[2-1-2] XFAIL
t.py::TestPower::test_size[2-2-2] XPASS
""", 77),
        api(78), artifact("artifact/tests/cit/test.xml", "junit_xml", XML, 78),
        artifact("logs/cached", "ci_job_log",
                 "//tests:cit   (cached) PASSED\nExecuted 0 out of 1 test", 78),
    ]


@pytest.mark.parametrize("sharded", [False, True])
def test_evidence_keeps_direction_revision_input_and_origin(tmp_path, sharded):
    g = (pygrap.ShardedGraph(str(tmp_path), 4) if sharded
         else pygrap.IndexedKnowledgeGraph(str(tmp_path)))
    files = Bundle.load(archive(tmp_path / "data.zip", corpus())).select("demo", "aa")
    trace = Verification(g, files)
    data = trace.trace("R1", parameter=1, executed_only=True)
    assert data["widths"] == [2, 4, 2]
    assert data["evidence"] == "execution_observed"
    assert len(data["reports"]) == 1
    run = data["reports"][0]
    assert run["id"] == 77 and run["counts"] == {"passed": 2}
    assert {(c["input"]["value"], c["expected_return_code"]) for c in run["cases"]} == {
        (1, "PANIC"), (2, "SUCCESS")}
    assert run["cases"][0]["source"]["line"] in {2, 3}
    repeated = trace.trace("R1", parameter=2)["reports"][0]
    assert repeated["counts"] == {"xfailed": 1, "xpassed": 1}
    assert repeated["distinct_inputs"] == 1
    cached = trace.trace("R1", run_id=78)
    assert cached["evidence"] == "no_confirmed_execution"
    run = cached["reports"][0]
    assert run["counts"] == {"passed": 1, "skipped": 1}
    assert {c["link"] for c in run["cases"]} == {"definition", "definition+junit"}
    assert trace.trace("R1", run_id=78, executed_only=True)["reports"] == []
    gap = trace.trace("R2")
    assert len(gap["implementation_references"]) == 1
    assert gap["evidence"] == "no_linked_definition"
    assert gap["widths"] == [0, 0, 0]
    with pytest.raises(ValueError, match="unknown requirement"):
        trace.trace("missing")
    with pytest.raises(ValueError, match="unknown run"):
        trace.trace("R1", run_id=79)
    with pytest.raises(ValueError, match="one project"):
        Verification(g, files + [replace(files[0], revision="other")])


@pytest.mark.parametrize("log,start,expected", [
    ("", "2025-01-03T03:00:00Z", "predates_run"),
    ("", "2025-01-03T01:00:00Z", "unknown"),
    ("//other:cit (cached) PASSED", "2025-01-03T01:00:00Z", "unknown"),
    ("//tests:cit PASSED\nExecuted 1 out of 1 test", "2025-01-03T01:00:00Z", "executed"),
    ("//tests:cit PASSED\nExecuted 1 out of 1 test", "2025-01-03T03:00:00Z", "conflicting"),
])
def test_execution_requires_matching_target_and_positive_evidence(log, start, expected):
    files = [api(1, start=start), artifact("artifact/tests/cit/test.xml", "junit_xml", XML, 1),
             artifact("logs/ci", "ci_job_log", log, 1)]
    assert reports(files)[0].run["origin"] == expected


def test_mismatched_metadata_is_never_joined():
    with pytest.raises(ValueError, match="metadata mismatch"):
        reports([api(9, sha="other")])
    with pytest.raises(ValueError, match="missing run metadata"):
        reports([artifact("logs/ci", "ci_job_log", "success", 3)])


def test_unsupported_fixture_is_not_evaluated_or_guessed():
    text = TEST.replace("return request.param", "return launch(request.param)")
    defs = definitions([artifact("t.py", "test_definition", text)])
    assert defs["t.py::TestRaw::test_size"].parameters == {}


def test_inherited_tests_keep_their_declaring_class_and_respect_overrides():
    text = TEST + """
class TestChild(TestPower):
    pass

class TestOverride(TestChild):
    def test_size(self):
        pass
"""
    defs = definitions([artifact("t.py", "test_definition", text)])
    inherited = defs["t.py::TestChild::test_size"]
    assert inherited.source["declared_by"] == "TestPower"
    assert inherited.parameters["1"]["value"] == 2
    assert "t.py::TestOverride::test_size" not in defs


def test_junit_only_references_stay_on_the_exact_result(tmp_path):
    files = [f for f in corpus() if f.kind != "test_definition"]
    xml = XML.replace('value="R1"', 'value="R1, R2"')
    files = [artifact("artifact/tests/cit/test.xml", "junit_xml", xml, 78)
             if f.kind == "junit_xml" else f for f in files]
    query = Verification(pygrap.IndexedKnowledgeGraph(str(tmp_path)), files)
    for key in ["R1", "R2"]:
        data = query.trace(key)
        assert data["widths"] == [0, 0, 0]
        assert data["junit_widths"] == [1, 1]
        assert data["evidence"] == "no_confirmed_execution"
        assert data["reports"][0]["cases"][0]["link"] == "junit"
        assert query.trace(key, run_id=77)["reports"] == []


def test_matrix_cli_separates_uncited_cases_and_replayed_xml(tmp_path):
    script = Path(__file__).parents[2] / "scripts" / "trace_evidence.py"
    old = replace(artifact("artifact/tests/cit/test.xml", "junit_xml", XML, 9), revision="bbbb")
    path = archive(tmp_path / "demo.zip", corpus() + [old])
    cmd = [sys.executable, str(script), str(path), "--matrix", "--project", "demo",
           "--revision", "aa", "--json"]
    def run(shards):
        return json.loads(subprocess.check_output([*cmd, "--shards", str(shards)]))

    data = run(1)
    assert data == run(3)
    assert data["summary"] == {"execution_observed": 1, "no_linked_definition": 1}
    assert data["runs"][0]["unlinked_cases"] == 1
    assert data["runs"][1]["identical_xml"] == [{"revision": "bbbb", "run_id": 9}]
    assert data["matrix"][0]["reports"][1]["counts"] == {"passed": 1, "skipped": 1}


def test_typed_paths_range_parallel_routes_and_budget(tmp_path):
    g = pygrap.IndexedKnowledgeGraph(str(tmp_path))
    a, b = g.add_node("A"), g.add_node("B")
    for n in range(3):
        g.add_edge(a, b, 0.8, {"reviewed": True, "priority": n})
    step = pygrap.PathStep(required_properties=["reviewed"], edge_ranges={"priority": (1, 2)})
    report = g.trace_paths(a, [step])
    assert [p[0]["properties"]["priority"] for p in report["paths"]] == [1, 2]
    with pytest.raises(pygrap.GraphError, match="max_hops"):
        g.trace_paths(a, [step], max_hops=1)
    with pytest.raises(ValueError, match="invalid numeric range"):
        pygrap.PathStep(edge_ranges={"priority": (3, 1)})


def test_com_keeps_identical_paths_in_different_variants_separate(tmp_path):
    source = (Path(__file__).parent / "fixtures/arxml/ecu-extract-4.2.arxml").read_text("utf-8")
    files = [artifact(f"{variant}/com.arxml", "ecuc_config_arxml", source.replace("Message2", variant))
             for variant in ["Alpha", "Beta"]]
    graph = pygrap.ShardedGraph(str(tmp_path), 3)
    result = trace_signal(graph, files, "Signal2")
    assert result["evidence"] == "configuration_only"
    assert [m["source"]["path"] for m in result["matches"]] == ["Alpha/com.arxml", "Beta/com.arxml"]
    for match in result["matches"]:
        assert len(match["ipdus"]) == 1
        assert match["ipdus"][0]["id"].endswith("/" + match["source"]["path"].split("/")[0])
        assert match["release"] == "4.1.2"
        assert "ComTimeout" in match["absent"]
    with pytest.raises(ValueError, match="variant"):
        trace_signal(graph, files, "Signal2", "com.arxml")
