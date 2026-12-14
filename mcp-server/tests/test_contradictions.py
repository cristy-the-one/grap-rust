"""Tiny independent input limits and controlled, single-source mutations."""

import json
from pathlib import Path
import subprocess
import sys

import pygrap
import pytest

from grap_mcp.evidence.contradictions import contradictions
from grap_mcp.evidence.verification import Verification
from tests.test_evidence import api, archive, artifact


REQ = """.. comp_req:: Buffer size
   :id: R1

   The size shall be configurable in the range 1 to 16.
   A value outside this range shall be rejected.

.. comp_req:: Background
   :id: R2

   The buffer shall preserve insertion order.
"""
RUST = """
const LIMIT: u32 = 16;
impl Buffer {
    // req-Id: R1
    /// Configure the buffer.
    pub fn size(mut self, n: u32) -> Self {
        assert!(n > 0 && n <= LIMIT, "range");
        self.size = n;
        self
    }
}
#[cfg(test)]
mod tests {
    #[test]
    fn neighbour() { Buffer::new().size(LIMIT - 1); }
}
"""
TEST = """
raise AssertionError("archived tests must not be imported")
class Setup:
    @pytest.fixture(scope="class")
    def test_config(self, count):
        return {"runtime": {"size": count}}

class TestCount(Setup):
    @pytest.fixture(params=[0, 4])
    def count(self, request):
        return 2 ** request.param

    @add_test_properties(partially_verifies=["R1"])
    def test_size(self, results):
        assert results.return_code == ResultCode.SUCCESS
"""
HARNESS = """class ResultCode:
    SUCCESS = 0
    PANIC = 101
"""
XML = """<testsuites><testsuite timestamp="2025-01-03T02:00:00Z">
  <testcase file="t.py" classname="t.TestCount" name="test_size[4]">
    <properties>
      <property name="PartiallyVerifies" value="R1"/>
      <property name="return_code" value="0"/>
    </properties>
  </testcase>
</testsuite></testsuites>"""
LOG = "//tests:cit PASSED\nExecuted 1 out of 1 test"
SCRIPT = Path(__file__).parents[2] / "scripts" / "trace_evidence.py"


def sample(*, req=REQ, rust=RUST, test=TEST, xml=XML, log=LOG, harness=HARNESS):
    return [artifact("req.rst", "requirement_source", req),
            artifact("buffer.rs", "implementation_source", rust),
            artifact("t.py", "test_definition", test),
            artifact("result_code.py", "test_harness", harness), api(77),
            artifact("artifact/tests/cit/test.xml", "junit_xml", xml, 77),
            artifact("logs/direct", "ci_job_log", log, 77)]


def compare(tmp_path, *, shards=1, **parts):
    graph = (pygrap.ShardedGraph(str(tmp_path), shards) if shards != 1
             else pygrap.IndexedKnowledgeGraph(str(tmp_path)))
    return contradictions(Verification(graph, sample(**parts)), run_id=77)


def points(data):
    return {p["value"]: p for p in data["comparisons"][0]["inputs"]}


def test_consistent_and_traceable_on_both_graphs(tmp_path):
    result = compare(tmp_path / "local")
    assert result == compare(tmp_path / "cluster", shards=4)
    assert result["summary"]["compared"] == result["summary"]["abstained"] == 1
    assert result["summary"]["conflicts"] == 0
    assert result["abstentions"][0]["id"] == "R2"
    guard = result["comparisons"][0]["guard"]
    assert guard["atoms"] == [(">", 0, 0), ("<=", 16, 2)]
    assert guard["assert_line"] == 7 and guard["annotation_line"] == 4
    values = points(result)
    assert values[15]["rust_tests"][0]["test"] == "neighbour"
    assert not values[15]["observations"] and not values[15]["tests"]
    assert values[16]["tests"][0]["parameter"] == 4
    assert values[16]["observations"][0]["actual"]["name"] == "SUCCESS"
    assert values[16]["observations"][0]["source"]["testcase"] == 1
    assert values[17]["expected"] == "reject"


def test_exclusive_limit_mutation_gives_exact_counterexample(tmp_path):
    result = compare(tmp_path, rust=RUST.replace("<= LIMIT", "< LIMIT"))
    assert result["summary"]["conflicts"] == 1
    point = points(result)[16]
    assert point["expected"] == "accept" and point["entry"] == "reject"
    assert set(point["conflicts"]) == {
        "requirement_vs_entry_guard", "entry_guard_vs_assertion", "entry_guard_vs_recorded"}


def test_guard_internal_hole_absent_from_fixtures_is_still_found(tmp_path):
    result = compare(tmp_path, rust=RUST.replace("n > 0", "n > 0 && n != 9"))
    assert result["summary"]["conflicts"] == 1
    assert points(result)[9]["conflicts"] == ["requirement_vs_entry_guard"]
    assert not points(result)[9]["probe"] and not points(result)[9]["observations"]


def test_changed_requirement_moves_boundary_independently(tmp_path):
    values = points(compare(tmp_path, req=REQ.replace("1 to 16", "1 to 20")))
    assert values[17]["expected"] == "accept" and values[17]["entry"] == "reject"
    assert values[20]["conflicts"] == ["requirement_vs_entry_guard"]
    assert not values[21]["conflicts"]


def test_test_intent_can_conflict_even_with_a_passing_test(tmp_path):
    result = compare(tmp_path, test=TEST.replace("ResultCode.SUCCESS", "ResultCode.PANIC"))
    point = points(result)[16]
    assert "requirement_vs_assertion" in point["conflicts"]
    assert "assertion_vs_recorded" in point["conflicts"]
    assert point["observations"][0]["status"] == "passed"


def test_explicit_measurement_disagrees_but_failure_alone_does_not(tmp_path):
    failed = XML.replace("</testcase>", '<failure message="log missing"/></testcase>')
    result = compare(tmp_path / "explicit", xml=failed.replace('value="0"', 'value="101"'))
    point = points(result)[16]
    assert "requirement_vs_recorded" in point["conflicts"]
    assert "assertion_vs_recorded" in point["conflicts"]
    assert point["failed_test"]
    absent = compare(tmp_path / "absent", xml=failed.replace('name="return_code"', 'name="other"'))
    assert absent["summary"]["failed_values"] == 1
    assert absent["summary"]["recorded"] == absent["summary"]["conflicts"] == 0


@pytest.mark.parametrize("changes", [
    dict(log="//tests:cit (cached) PASSED\nExecuted 0 out of 1 test"),
    dict(log="//tests:cit (cached) PASSED\nExecuted 1 out of 1 test"),
    dict(log=""), dict(xml=XML.replace('value="R1"', 'value="R2"')),
    dict(xml=XML.replace("</testcase>", "<skipped/></testcase>")),
    dict(xml=XML.replace("</properties>", '<property name="return_code" value="0"/></properties>')),
    dict(harness=""), dict(harness=HARNESS.replace("0\n", "101\n")),
])
def test_unqualified_evidence_cannot_be_a_counterexample(tmp_path, changes):
    changes["xml"] = changes.get("xml", XML).replace('value="0"', 'value="101"')
    result = compare(tmp_path, **changes)
    assert result["summary"]["recorded"] == result["summary"]["conflicts"] == 0


@pytest.mark.parametrize("bad", [
    TEST.replace('"size": count', '"delay": count'),
    TEST.replace('"size": count', '"size": count * 2'),
    TEST.replace('"size": count', '"size": count, "size": 1'),
    TEST.replace("assert results", "return\n        assert results"),
    TEST.replace("assert results", "if ok:\n            assert results"),
    TEST.replace("params=[0, 4]", 'params=[0, 4], ids=["x", "4"]'),
    TEST.replace("SUCCESS", "SIGKILL"),
])
def test_do_not_guess_which_input_was_tested(tmp_path, bad):
    result = compare(tmp_path, test=bad)
    assert result["comparisons"][0]["unbound_tests"]
    assert result["summary"]["executed"] == result["summary"]["test_values"] == 0


@pytest.mark.parametrize("bad", [
    RUST.replace("assert!", "debug_assert!"),
    RUST.replace("self.size =", "assert!(n != 7); self.size ="),
    RUST.replace("fn size", "fn timeout"),
    RUST.replace("assert!", "if enabled { assert!(false); }\n        assert!"),
    RUST.replace("&&", "||"), RUST.replace("<= LIMIT", "<= external()"),
    RUST.replace("pub fn size", "#[cfg(feature=\"other\")]\n    pub fn size"),
    RUST.replace("pub fn size", "fn unrelated() {}\n    pub fn size"),
    RUST.replace("const LIMIT: u32 = 16;", "const LIMIT: u32 = f();"),
    RUST.replace("n: u32", "n: i32"),
    RUST.replace("assert!", "// assert!(n <= 16);\n        log!"),
    RUST.replace("// req-Id: R1", "// req-Id: R2"),
])
def test_unsupported_implementation_abstains(tmp_path, bad):
    assert compare(tmp_path, rust=bad)["summary"]["compared"] == 0


@pytest.mark.parametrize("body", [
    "The size shall rise from 1 to 16.", "The size shall be configurable in the range 1 to 16 ms.",
    "If enabled, a size below 3 shall be rejected.", "A size below 2 shall be rejected unless idle.",
    "A size below 2 shall be rejected. A size above 16 shall be rejected.",
])
def test_no_loss_of_scope_or_units(tmp_path, body):
    assert compare(tmp_path, req=f".. comp_req:: Size\n   :id: R1\n\n   {body}")["summary"]["compared"] == 0


def test_one_way_rejection_rule_has_no_implied_inverse(tmp_path):
    req = ".. comp_req:: Size\n   :id: R1\n\n   A size smaller than 2 or not a power of two shall be rejected."
    rust = RUST.replace("n > 0 && n <= LIMIT", "n >= 2 && n.is_power_of_two()")
    values = points(compare(tmp_path, req=req, rust=rust, test=""))
    assert values[3]["expected"] == "reject" and values[3]["entry"] == "reject"
    assert values[2]["expected"] is None and values[4]["expected"] is None
    changed = points(compare(tmp_path / "weakened", req=req, rust=rust.replace(" && n.is_power_of_two()", ""), test=""))
    assert changed[3]["conflicts"] == ["requirement_vs_entry_guard"]


def test_one_way_acceptance_and_a_generic_setter(tmp_path):
    req = ".. comp_req:: Buffer size\n   :id: R1\n\n   A size above 5 shall be accepted."
    values = points(compare(tmp_path, req=req, rust=RUST.replace("fn size", "fn set_size")))
    assert values[5]["expected"] is None
    assert values[6]["expected"] == "accept"
    assert values[16]["tests"][0]["field"] == "size"
    assert values[17]["conflicts"] == ["requirement_vs_entry_guard"]


def test_parse_errors_and_duplicate_guards_remain_visible(tmp_path):
    result = compare(tmp_path / "syntax", rust="impl Incomplete {")
    assert result["parse_errors"][0]["source"]["path"] == "buffer.rs"
    assert result["summary"]["abstained"] == 2
    another = RUST.replace("Buffer", "Second").replace("LIMIT", "SECOND_LIMIT")
    assert not compare(tmp_path / "duplicate", rust=RUST + another)["comparisons"]


def test_cli_exits_and_review(tmp_path):
    source = archive(tmp_path / "data.zip", sample(rust=RUST.replace("<= LIMIT", "< LIMIT"),
                                                  req=REQ.replace("Buffer size", "<script>")))
    cmd = [sys.executable, str(SCRIPT), str(source), "--project", "demo", "--contradictions"]
    report = tmp_path / "report.html"
    result = subprocess.run(cmd + ["--json", "--fail-on-conflict"], capture_output=True)
    assert result.returncode == 1 and json.loads(result.stdout)["summary"]["conflicts"] == 1
    subprocess.run(cmd + ["--html", str(report), "--shards", "4"], check=True)
    page = report.read_text("utf-8")
    assert "Review 16" in page and "&lt;script&gt;" in page and "<script>" not in page
    assert "The requirement disagrees with the Rust guard." in page
    for extra in (["--html", str(report)], ["--requirement", "R2", "--fail-on-conflict"],
                  ["--gaps"], ["--discover"], ["--run", "88"], ["--requirement", "no-id"]):
        assert subprocess.run(cmd + extra, capture_output=True).returncode == 2
