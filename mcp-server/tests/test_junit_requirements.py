"""Passing, explicitly tagged JUnit cases provide verification evidence for question 7."""

import sys
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

import build_automotive_graph as graph  # noqa: E402

_FIXTURE = Path(__file__).parent / "fixtures" / "rehearsal" / "requirements.reqif"
_REQ = "REQ-BRK-001"


def _args(tmp_path, case, source=None):
    xml = tmp_path / "host.xml"
    xml.write_text(f"<testsuites><testsuite>{case}</testsuite></testsuites>", encoding="utf-8")
    args = [
        "--release", "R1", "--reqif", str(_FIXTURE), "--junit", str(xml),
        "--out", str(tmp_path / "out"),
    ]
    if source:
        test = tmp_path / "test.c"
        test.write_text(source, encoding="utf-8")
        args += ["--test-source", str(test)]
    return args


def _links(tmp_path):
    _, projection = graph.load_graph_and_projection(tmp_path / "out" / "graph")
    return [edge for edge in projection["edges"] if edge["relation"] == "verifies"]


def test_c_source_tag_and_ctest_report_change_q7_and_keep_provenance(tmp_path, capsys):
    source = f"// Verifies: {_REQ}\nvoid test_lamp(void) {{}}\n"
    argv = _args(tmp_path, '<testcase name="test_lamp" status="run"/>', source)
    assert graph.main(argv) == 0
    shown = capsys.readouterr().out
    assert "q7 unverified=0" in shown
    assert _REQ not in shown and "test_lamp" not in shown
    link, = _links(tmp_path)
    assert link["from_type"] == "TestCase" and link["to_native_id"] == _REQ
    assert "test.c:1" in str(link["context"])
    assert "host.xml" in str(link["context"])
    # The next report supersedes the earlier snapshot.
    assert graph.main(_args(tmp_path, '<testcase name="test_lamp"><failure/></testcase>', source)) == 0
    assert "q7 unverified=1" in capsys.readouterr().out
    assert not _links(tmp_path)


@pytest.mark.parametrize("case", [
    f'<testcase name="light [Verifies: {_REQ}]"/>',
    f'<testcase name="light"><properties><property name="Verifies" value="{_REQ}"/></properties></testcase>',
])
def test_junit_inline_tags_need_no_source(tmp_path, case):
    assert graph.main(_args(tmp_path, case)) == 0
    assert len(_links(tmp_path)) == 1


@pytest.mark.parametrize("case", [
    '<testcase name="test_lamp"><skipped/></testcase>',
    '<testcase name="test_lamp"><error/></testcase>',
    '<testcase name="test_lamp" status="notrun"/>',
    '<testcase name="test_lamp" result="failed"/>',
    '<testcase name="test_lamp_elsewhere"/>',
    '<testcase name="test_lamp"/><testcase name="test_lamp"><failure/></testcase>',
])
def test_unexecuted_failed_or_ambiguous_cases_never_clear_a_gap(tmp_path, case):
    assert graph.main(_args(tmp_path, case, f"// Test: test_lamp Verifies: {_REQ}")) == 0
    assert not _links(tmp_path)


def test_duplicate_requirement_ids_cannot_be_chosen_by_file_order(tmp_path, capsys):
    other = tmp_path / "other.reqif"
    other.write_bytes(_FIXTURE.read_bytes())
    args = _args(tmp_path, f'<testcase name="test [Verifies: {_REQ}]"/>')
    assert graph.main(args + ["--reqif", str(other)]) == 0
    assert not _links(tmp_path)
    assert "unresolved_tags=1" in capsys.readouterr().out


def test_refuse_dtd_without_echoing_xml(tmp_path, capsys):
    args = _args(tmp_path, "")
    (tmp_path / "host.xml").write_text('<!DOCTYPE SECRET><testsuite/>', encoding="utf-8")
    assert graph.main(args) == 1
    assert "SECRET" not in capsys.readouterr().out


def test_case_markup_in_a_log_is_not_execution_evidence(tmp_path):
    payload = f'<system-out><testcase name="fabricated [Verifies: {_REQ}]"/></system-out>'
    assert graph.main(_args(tmp_path, payload)) == 0
    assert not _links(tmp_path)


def test_missing_failure_detail_cannot_create_a_false_pass(tmp_path):
    args = _args(tmp_path, "")
    (tmp_path / "host.xml").write_text(
        f'<testsuite failures="1"><testcase name="test [Verifies: {_REQ}]"/></testsuite>',
        encoding="utf-8",
    )
    assert graph.main(args) == 1
    assert not (tmp_path / "out" / "projection.json").exists()
