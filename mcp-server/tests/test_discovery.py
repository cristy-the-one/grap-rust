"""Independent text rules, decoded fixtures and the review-only handoff."""

import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pygrap
import pytest

from grap_mcp.evidence.discovery import derive
from grap_mcp.evidence.obligations import assess, load_plan
from grap_mcp.evidence.proposals import discover, draft_plan, standalone
from grap_mcp.evidence.verification import Verification
from tests.test_evidence import REQ, TEST, XML, api, archive, artifact, corpus
from tests.test_reader_reqif import REQIF


SCRIPT = Path(__file__).parents[2] / "scripts" / "trace_evidence.py"


def bounds(text):
    return [c["boundary"] for c in derive(text) if c["kind"] == "boundary"]


def test_claims_keep_source_offsets_and_separate_inherited_subjects():
    line = "The unit shall store a value and must not transmit it."
    text = f"  {line}  {line} "
    checks = derive(text)
    assert [c["claim"] for c in checks[:2]] == [
        "The unit shall store a value", "The unit must not transmit it."]
    assert [c["negative"] for c in checks] == [False, True, False, True]
    assert len({c["id"] for c in checks}) == 4
    for c in checks:
        span = c["span"]
        assert text[span["start"]:span["end"]] == span["quote"] == line
    assert checks[-1]["span"]["start"] == text.rindex(line)
    assert [c["id"] for c in derive("Another statement. " + text)[1:]] == [c["id"] for c in checks]
    assert derive("")[0]["review"]
    assert derive("The user manual shall describe at least 3 modes.")[0]["review"]
    assert not bounds("The user manual shall describe at least 3 modes.")


@pytest.mark.parametrize("text,operator,triggers", [
    ("When A and B, output shall rise.", "and", [True, False, False]),
    ("The lamp must turn on if A or B.", "or", [False, True, True]),
    ("Unless A or B, output shall fall.", "or", [True, False, False]),
    ("While X is low and Y is high, the lamp must blink.", "and", [True, False, False]),
])
def test_one_condition_changes_at_a_time(text, operator, triggers):
    check = derive(text)[0]
    guard = check["guard"]
    assert guard["operator"] == operator
    cases = guard["scenarios"]
    assert [s["triggers"] for s in cases] == triggers
    for case in cases[1:]:
        assert sum(a != b for a, b in zip(cases[0]["values"], case["values"])) == 1
    assert "inverse" in check["proposal"]


@pytest.mark.parametrize("text", ["A and B or C", "(A or B) and C", "voltage and current are low"])
def test_coordination_is_preserved_when_ambiguous(text):
    guard = derive(f"If {text}, the lamp shall blink.")[0]["guard"]
    assert guard["text"] == text and "scenarios" not in guard


def test_necessary_condition_does_not_imply_a_response():
    check = derive("The relay shall close only if A and B.")[0]
    assert check["guard"] == {"keyword": "only if", "text": "A and B"}
    assert "cannot occur" in check["proposal"]
    assert derive("A manual reset shall clear the flag within 5 ms.")[1]["kind"] == "boundary"


def test_single_condition_and_control_are_preserved_in_draft(tmp_path):
    path = tmp_path / "source.txt"
    path.write_text("\n[X] Unless A, the controller shall acknowledge.", encoding="utf-8")
    report = discover(standalone(path), project="local", revision="test")
    assert report["discovery"][0]["source"]["line"] == 2
    proposal = draft_plan(report)["requirements"]["X"]["checks"][0]["proposal"]
    assert "Check (False)" in proposal and "Control (True)" in proposal


@pytest.mark.parametrize("expression,unit,values,matches", [
    ("within 1.50 ms", "ms", ["1.49", "1.50", "1.51"], [True, True, False]),
    ("at least -2", None, ["-3", "-2", "-1"], [False, True, True]),
    ("< 5", None, ["4", "5", "6"], [True, False, False]),
    ("above 0 V", "V", ["-1", "0", "1"], [False, False, True]),
    ("not exceed 50%", "%", ["49", "50", "51"], [True, True, False]),
    ("≥10", None, ["9", "10", "11"], [False, True, True]),
    ("in the range 8 to 9", None, ["7", "8", "9", "10"], [False, True, True, False]),
])
def test_literal_predicate_is_not_a_pass_verdict(expression, unit, values, matches):
    rule, = bounds(f"The rate shall be {expression}.")
    assert rule["expression"] == expression and rule["unit"] == unit
    assert [p["value"] for p in rule["probes"]] == values
    assert [p["matches"] for p in rule["probes"]] == matches
    assert all(p["reason"] and "state" not in p for p in rule["probes"])


@pytest.mark.parametrize("text", [
    "from 8 to 4", "not above 3", "at most 1,000", "below 1.235678989", "above 2**8",
    "within 2e5", "within 10/20", "above 10x", "within 1.2.3", "below 0x80",
])
def test_no_partial_number_or_inverted_range(text):
    assert not bounds(f"The value must be {text}.")


def test_power_rule_reacts_to_changed_threshold():
    rule, = bounds("A length smaller than 5 or not a power of two shall be rejected.")
    result = {p["value"]: p["matches"] for p in rule["probes"]}
    assert result["4"] and result["5"] and result["9"]
    assert not result["8"] and not result["16"]


def test_standalone_readers(tmp_path):
    path = tmp_path / "example.reqif"
    path.write_text(REQIF, encoding="utf-8")
    records = standalone(path)
    assert list(records) == ["_parent", "_abs", "_brake"]
    assert records["_parent"]["title"] == "SYS-1"
    assert records["_parent"]["source"]["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    rst = tmp_path / "example.rst"
    rst.write_text(REQ, encoding="utf-8")
    assert standalone(rst)["R1"]["source"]["line"] == 1
    txt = tmp_path / "example.txt"
    txt.write_bytes(b"\xef\xbb\xbf[SYS.4] The unit\r\nshall blink.\r\n \r\nNo ID.")
    items = standalone(txt)
    assert items["SYS.4"]["text"] == "The unit shall blink."
    assert items["example-4"]["source"]["line"] == 4
    txt.write_text("[X] First.\n\n[X] Second.", encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate"):
        standalone(txt)


def sample(rule="in the range 1 to 4", test=TEST):
    files = corpus()
    statement = REQ.replace("has a configurable size", "shall have a size " + rule)
    files[0] = artifact("r.rst", "requirement_source", statement)
    files[2] = artifact("t.py", "test_definition", test)
    return files


def analyze(tmp_path, files, run=77, sharded=False):
    graph = pygrap.ShardedGraph(str(tmp_path), 4) if sharded else pygrap.IndexedKnowledgeGraph(str(tmp_path))
    verification = Verification(graph, files)
    data = discover(verification.requirements, project="demo", revision="aabb",
                    verification=verification, run_id=run)
    return verification, data


def probes(data):
    rule = next(c["boundary"] for c in data["discovery"][0]["checks"] if "boundary" in c)
    return {p["value"]: p for p in rule["probes"]}


def test_only_configured_values_with_independent_observations(tmp_path):
    _, data = analyze(tmp_path / "one", sample())
    _, other = analyze(tmp_path / "four", sample(), sharded=True)
    assert data == other
    values = probes(data)
    assert values["3"]["state"] == values["5"]["state"] == "missing_from_fixture"
    assert values["0"]["state"] == "not_observed"
    assert values["2"]["definitions"][0]["parameter"] == 1
    assert "TestPower" in values["2"]["observations"][0]["example"]
    assert "TestRaw" in values["1"]["observations"][0]["example"]
    assert values["4"]["observations"][0]["counts"] == {"xfailed": 1, "xpassed": 1}
    _, cached = analyze(tmp_path / "cache", sample(), run=78)
    assert probes(cached)["2"]["state"] == "report_only"
    assert "observed" not in cached["probe_summary"]
    assert draft_plan(data) == draft_plan(cached)


def test_conflicting_junit_links_do_not_count(tmp_path):
    files = sample()[:3] + [api(79), artifact(
        "artifact/tests/cit/test.xml", "junit_xml", XML.replace('value="R1"', 'value="R2"'), 79)]
    _, report = analyze(tmp_path, files, run=79)
    assert probes(report)["2"]["state"] == "not_observed"


@pytest.mark.parametrize("rule,test", [
    ("within 4 ms", TEST), ("below 4.1", TEST),
    ("at least 4 with a timeout below 10", TEST),
    ("at most 4", TEST.replace("def size(", "def voltage(")),
    ("above 2", TEST.replace("def size(", "def voltage(", 1)),
    ("above 1", TEST.replace('["R1"]', '["R2"]')),
])
def test_no_automatic_mapping_if_ambiguous(tmp_path, rule, test):
    _, data = analyze(tmp_path, sample(rule, test))
    assert set(data["probe_summary"]) == {"unmapped"}
    assert "suggested_input" not in data["summary"]


def test_plan_round_trip_and_changed_text(tmp_path):
    files = sample()
    zip_file = archive(tmp_path / "input.zip", files)
    draft = tmp_path / "draft.json"
    cmd = [sys.executable, str(SCRIPT), str(zip_file), "--project", "demo", "--revision", "aa",
           "--discover", "--run", "77", "--draft-plan", str(draft), "--json"]
    result = json.loads(subprocess.check_output(cmd))
    assert result["probe_summary"]["missing_from_fixture"] == 2
    assert result["verified_files"] == len(files)
    plan = load_plan(draft)
    assert draft_plan(result) == plan
    v, _ = analyze(tmp_path / "old", files)
    scored = assess(v, plan)
    assert scored["open_requirements"] == 2
    assert scored["summary"] == {"proposed": 1, "review": 2}
    changed, _ = analyze(tmp_path / "changed", sample("at most 9"))
    assert assess(changed, plan)["summary"]["stale_requirement"] == 2
    assert subprocess.run(cmd, capture_output=True).returncode == 2
    assert load_plan(draft) == plan


def test_source_cli_without_native_module_and_safe_review(tmp_path):
    path = tmp_path / "source.txt"
    path.write_text("[ABC] If A and B, the <script> shall react within 8 ms.", encoding="utf-8")
    html = tmp_path / "review.html"
    draft = tmp_path / "draft.json"
    cmd = [sys.executable, "-S", str(SCRIPT), str(path), "--discover", "--requirement", "ABC"]
    subprocess.run(cmd + ["--html", str(html), "--draft-plan", str(draft)], check=True)
    review = html.read_text("utf-8")
    assert "&lt;script&gt;" in review and "<script>" not in review
    assert "Control only" in review and "7 ms" in review and "9 ms" in review
    assert load_plan(draft)["files"] == {}
    for args in (["--run", "77"], ["--gaps"], ["--profile", str(draft)], ["--matrix"],
                 ["--html", str(html)], ["--executed-only"], ["--fail-on-gap"], ["--parameter", "2"]):
        assert subprocess.run(cmd + args, capture_output=True).returncode == 2
    assert html.read_text("utf-8") == review
