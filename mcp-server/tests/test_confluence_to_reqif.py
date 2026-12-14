"""scripts/confluence_to_reqif.py: wiki page to ReqIF. All pages are invented."""

from __future__ import annotations

import csv
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_SCRIPTS = _ROOT / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

import confluence_to_reqif as c2r  # noqa: E402

from grap_mcp.readers.reqif import read_reqif  # noqa: E402

_EXAMPLE = _ROOT / "examples" / "wiki-page"

NS = {"r": c2r.REQIF_NS}

MARKDOWN = (_EXAMPLE / "lamp_page.md").read_text(encoding="utf-8")
DBC = (_EXAMPLE / "lamp_bus.dbc").read_text(encoding="utf-8")

HTML = """\
<html><head><title>ignored</title><style>p{}</style></head><body>
<h2>1. Overview</h2>
<p>The <strong>LMP_CTRL (Lamp Controller)</strong> drives two lamps:</p>
<ul><li><ul><li><p><strong>Front:</strong> one white lamp.</p></li>
<li><p><strong>Rear:</strong> one red lamp.</p></li></ul></li></ul>
<h2>2. <strong>Power</strong></h2>
<h3>2.1 Sleep</h3>
<ul>
<li><p><strong>Keep-Alive Conditions:</strong> The controller <strong>SHALL NOT</strong> enter sleep if:</p>
  <ul><li><p>Hardware signal <code>WAKE_IN == HIGH</code>.</p></li>
  <li><p><strong>OR</strong> CAN signal <code>KeepAlive == 1</code>.</p></li></ul></li>
<li><p><strong>Sleep Entry Rule:</strong> sleep is permitted <strong>ONLY</strong> when:</p>
  <p><code>Sleep = (WAKE_IN == LOW AND KeepAlive == 0)</code></p></li>
</ul>
<h3>2.2 Diagnostics</h3>
<ul>
<li><p><strong>Lamp Diagnostics (DRV1):</strong></p>
  <ul><li><p>The MCU must sample FLT_N every <strong>10 ms</strong> (debounce TBD).</p></li>
  <li><p>On a fault, report it in LampFault -&gt; gateway.</p></li></ul></li>
<li><p><strong>Bus Timeout:</strong></p>
  <ul><li><p>If LMP_CMD is lost for <strong>&gt; 200 ms</strong>, the controller shall switch both lamps off.</p></li></ul></li>
</ul>
<h2>3. Messages</h2>
<table><tbody>
<tr><th><p>ID</p></th><th><p>Name</p></th><th><p>Cycle</p></th></tr>
<tr><td><p>0x120</p></td><td><p>LMP_CMD</p></td><td><p>100 ms</p></td></tr>
<tr><td><p>0x121</p></td><td><p>LMP_STATUS</p></td><td><p>50 ms</p></td></tr>
</tbody></table>
<p>See https://example.invalid/pinout and <a href="https://example.invalid/sheet">the sheet</a>.</p>
</body></html>
"""


def _units(text: str, **kwargs):
    return c2r.convert(text, prefix="LMP", title="Lamp", **kwargs)


class Structure(unittest.TestCase):
    def check(self, source: str, fmt: str) -> None:
        result = _units(source)
        self.assertEqual(result["format"], fmt)
        units = result["units"]
        firsts = [u.lines[0] for u in units]
        # Wrapper bullets with no text vanish; their children are kept.
        self.assertIn("Front: one white lamp.", firsts)
        # A label-only item becomes a chapter, its children become objects.
        self.assertNotIn("Lamp Diagnostics (DRV1):", firsts)
        sample = next(u for u in units if u.lines[0].startswith("The MCU must sample"))
        self.assertEqual(sample.path[-1], "Lamp Diagnostics (DRV1)")
        self.assertEqual(sample.section, "2.2")
        self.assertEqual(sample.keyword, "must")
        self.assertTrue(sample.open_point)
        # An item with its own sentence keeps its conditions.
        keep = next(u for u in units if u.label == "Keep-Alive Conditions")
        self.assertEqual(keep.keyword, "shall not")
        self.assertEqual(len(keep.lines), 3)
        self.assertIn("- Hardware signal WAKE_IN == HIGH.", keep.lines)
        # A continuation paragraph stays with its item.
        rule = next(u for u in units if u.label == "Sleep Entry Rule")
        self.assertIn("Sleep = (WAKE_IN == LOW AND KeepAlive == 0)", rule.text)
        self.assertEqual(rule.keyword, "may")
        # Table rows carry their column names.
        rows = [u for u in units if u.lines[0].startswith("ID: 0x12")]
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0].lines[0], "ID: 0x120; Name: LMP_CMD; Cycle: 100 ms")
        # Markup and escapes are gone.
        joined = "\n".join(u.text for u in units)
        for mark in ("**", "`", "\\_", "\\>", "<strong>"):
            self.assertNotIn(mark, joined)
        self.assertIn("-> gateway", joined)
        self.assertIn("> 200 ms", joined)
        self.assertEqual(len(units), 11)
        self.assertEqual(result["open_points"], 1)

    def test_markdown(self) -> None:
        self.check(MARKDOWN, "markdown")

    def test_html(self) -> None:
        self.check(HTML, "html")

    def test_both_inputs_give_the_same_objects(self) -> None:
        md = [(u.path, u.lines) for u in _units(MARKDOWN)["units"][:-1]]
        ht = [(u.path, u.lines) for u in _units(HTML)["units"][:-1]]
        self.assertEqual(md, ht)

    def test_scope_normative(self) -> None:
        result = _units(MARKDOWN, scope="normative")
        self.assertEqual({u.keyword for u in result["units"]}, {"shall not", "must", "shall"})
        self.assertEqual(result["skipped"], 8)


class Identifiers(unittest.TestCase):
    def test_ids_are_section_based_and_unique(self) -> None:
        ids = [u.uid for u in _units(MARKDOWN)["units"]]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertIn("LMP-2.1-01", ids)
        self.assertIn("LMP-2.2-03", ids)
        self.assertIn("LMP-3-01", ids)

    def test_map_keeps_ids_through_insert_edit_and_delete(self) -> None:
        first = _units(MARKDOWN)
        by_text = {u.lines[0]: u.uid for u in first["units"]}
        edited = MARKDOWN.replace(
            "- **Keep-Alive Conditions:**",
            "- The controller shall wake within 50 ms of WAKE\\_IN rising.\n- **Keep-Alive Conditions:**",
        ).replace("every **10 ms**", "every **20 ms**").replace("| 0x121 | LMP\\_STATUS | 50 ms |\n", "")
        second = _units(edited, id_map=first["ids"]["map"])
        counts = second["ids"]["counts"]
        self.assertEqual(counts, {"kept": 9, "changed": 1, "new": 1, "retired": 1})
        now = {u.lines[0]: u.uid for u in second["units"]}
        keep = "Keep-Alive Conditions: The controller SHALL NOT enter sleep if:"
        self.assertEqual(now[keep], by_text[keep])
        self.assertEqual(now["The MCU must sample FLT_N every 20 ms (debounce TBD)."],
                         by_text["The MCU must sample FLT_N every 10 ms (debounce TBD)."])
        new_id = now["The controller shall wake within 50 ms of WAKE_IN rising."]
        self.assertNotIn(new_id, by_text.values())
        retired = by_text["ID: 0x121; Name: LMP_STATUS; Cycle: 50 ms"]
        self.assertTrue(second["ids"]["map"]["ids"][retired]["retired"])
        # A retired number is never handed out again.
        third = _units(edited + "\n| 0x122 | LMP\\_NEW | 10 ms |\n", id_map=second["ids"]["map"])
        self.assertNotIn(retired, [u.uid for u in third["units"]])

    def test_section_move_reserves_the_original_id_even_after_retirement(self) -> None:
        first = _units("## 1. Start\n\nThe lamp shall turn off.")
        before = first["ids"]["map"]
        moved = _units(
            "## 1. Start\n\nRead the bus.\n\n## 2. End\n\nThe lamp shall turn off.",
            id_map=before,
        )
        self.assertEqual([u.uid for u in moved["units"]], ["LMP-1-02", "LMP-1-01"])
        self.assertEqual(before["ids"]["LMP-1-01"]["section"], "1")
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "moved.reqif"
            out.write_text(moved["reqif"], encoding="utf-8")
            self.assertEqual([i.item_id for i in read_reqif(out)], ["LMP-1-02", "LMP-1-01"])
        retired = _units("## 1. Start\n\nRead the bus.", id_map=moved["ids"]["map"])
        self.assertTrue(retired["ids"]["map"]["ids"]["LMP-1-01"]["retired"])
        added = _units("## 1. Start\n\nRead the bus.\n\nTest again.", id_map=retired["ids"]["map"])
        self.assertEqual([u.uid for u in added["units"]], ["LMP-1-02", "LMP-1-03"])

    def test_rerun_without_changes_keeps_everything(self) -> None:
        first = _units(MARKDOWN)
        second = _units(MARKDOWN, id_map=first["ids"]["map"])
        self.assertEqual([u.uid for u in first["units"]], [u.uid for u in second["units"]])
        self.assertEqual(second["ids"]["counts"]["kept"], 11)
        self.assertEqual(first["reqif"], second["reqif"])


class BusNames(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        path = Path(self.dir.name) / "lamp.dbc"
        path.write_text(DBC, encoding="utf-8")
        self.names = c2r.read_dbc_names([path])

    def test_reads_names(self) -> None:
        self.assertEqual(self.names.messages, {"LMP_CMD", "LMP_STATUS"})
        self.assertEqual(self.names.signals["Level"], {"LMP_CMD", "LMP_STATUS"})
        self.assertEqual(self.names.signal_count, 4)

    def test_classifies_and_qualifies(self) -> None:
        text = "When KeepAlive is 0 and Level is 5, LMP_STATUS.LampFault and WAKE_IN stay low. LMP_CMD."
        out, found = c2r.scan_names(text, self.names, qualify=True)
        self.assertEqual(found["bare_unique"], {"KeepAlive"})
        self.assertEqual(found["ambiguous"], {"Level"})
        self.assertEqual(found["qualified"], {"LMP_STATUS.LampFault"})
        self.assertEqual(found["unknown"], {"WAKE_IN"})
        self.assertEqual(found["message"], {"LMP_CMD"})
        self.assertIn("When LMP_CMD.KeepAlive is 0", out)
        self.assertIn("LMP_STATUS.LampFault", out)
        self.assertNotIn("LMP_STATUS.LMP_STATUS", out)

    def test_names_match_without_regard_to_case(self) -> None:
        out, found = c2r.scan_names("lmp_cmd carries KEEPALIVE; Lmp_Status.lampfault too.", self.names, qualify=True)
        self.assertEqual(found["message"], {"lmp_cmd"})
        self.assertEqual(found["bare_unique"], {"KEEPALIVE"})
        self.assertEqual(found["qualified"], {"Lmp_Status.lampfault"})
        self.assertEqual(found["case_differs"], {"lmp_cmd", "KEEPALIVE", "Lmp_Status.lampfault"})
        self.assertEqual(found["unknown"], set())
        self.assertIn("LMP_CMD.KeepAlive;", out)

    def test_qualifying_keeps_ids_and_the_original_wording(self) -> None:
        plain = _units(MARKDOWN)
        qualified = _units(MARKDOWN, names=self.names, qualify=True)
        self.assertEqual([u.uid for u in plain["units"]], [u.uid for u in qualified["units"]])
        keep = next(u for u in qualified["units"] if u.label == "Keep-Alive Conditions")
        self.assertIn("LMP_CMD.KeepAlive == 1", keep.text)
        self.assertIn("KeepAlive == 1", keep.original)
        self.assertNotIn("LMP_CMD.KeepAlive", keep.original)
        self.assertIn("OriginalText", qualified["reqif"])


class Output(unittest.TestCase):
    def test_reqif_is_well_formed_and_complete(self) -> None:
        result = _units(MARKDOWN + "\nA & B < C \"quoted\" shall hold.\n")
        root = ET.fromstring(result["reqif"])
        self.assertEqual(root.tag, f"{{{c2r.REQIF_NS}}}REQ-IF")
        objects = root.findall(".//r:SPEC-OBJECT", NS)
        self.assertEqual(len(objects), len(result["units"]))
        refs = [e.text for e in root.findall(".//r:SPEC-HIERARCHY/r:OBJECT/r:SPEC-OBJECT-REF", NS)]
        self.assertEqual(refs, [o.get("IDENTIFIER") for o in objects])
        chapters = [e.get("LONG-NAME") for e in root.findall(".//r:SPEC-HIERARCHY", NS) if e.get("LONG-NAME")]
        self.assertIn("2.2 Diagnostics", chapters)
        self.assertIn("Lamp Diagnostics (DRV1)", chapters)
        texts = ["".join(o.find(".//r:THE-VALUE", NS).itertext()) for o in objects]
        self.assertIn('A & B < C "quoted" shall hold.', texts)

    def test_command_line(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            (base / "page.md").write_text(MARKDOWN, encoding="utf-8")
            (base / "lamp.dbc").write_text(DBC, encoding="utf-8")
            args = [str(base / "page.md"), "--out", str(base / "out" / "lamp_spec.reqif"),
                    "--prefix", "LMP", "--id-map", str(base / "ids.json"),
                    "--dbc", str(base / "lamp.dbc"), "--qualify-signals",
                    "--review-csv", str(base / "review.csv")]
            self.assertEqual(c2r.main(args), 0)
            first = (base / "out" / "lamp_spec.reqif").read_bytes()
            self.assertEqual(c2r.main(args), 0)
            self.assertEqual(first, (base / "out" / "lamp_spec.reqif").read_bytes())
            with (base / "review.csv").open(encoding="utf-8-sig", newline="") as handle:
                rows = list(csv.reader(handle))
            self.assertEqual(len(rows), 1 + 11)
            self.assertEqual(rows[0][0], "id")

    def test_grap_reader_accepts_the_file(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "lamp_spec.reqif"
            result = _units(MARKDOWN)
            path.write_text(result["reqif"], encoding="utf-8")
            items = read_reqif(path)
        self.assertEqual([i.item_id for i in items], [u.uid for u in result["units"]])
        self.assertEqual({i.kind_hint for i in items}, {"requirement"})
        sample = next(i for i in items if i.text.startswith("The MCU must sample"))
        self.assertEqual(sample.heading_path, ["2. Power", "2.2 Diagnostics", "Lamp Diagnostics (DRV1)"])
        self.assertEqual(sample.attributes["native_id"], sample.item_id)
        self.assertEqual(sample.attributes["keyword"], "must")
