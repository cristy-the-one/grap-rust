#!/usr/bin/env python3
"""Convert a Confluence page (Markdown or HTML) into a ReqIF 1.0 file.

    python scripts/confluence_to_reqif.py PAGE.md --out spec.reqif --prefix MOD \
        [--format auto|markdown|html] [--title TEXT] [--scope all|normative] \
        [--id-map ids.json] [--dbc bus.dbc ...] [--qualify-signals] \
        [--review-csv review.csv] [--date 2026-01-01T00:00:00Z] [--list]

The input is a file: the page body saved as Markdown, or as HTML (Confluence
"export view", storage format, or an HTML export). Nothing is fetched and
nothing leaves the machine. Standard library only, Python 3.11 or newer.

What becomes a requirement object
  - every paragraph, every table row, and every list item, with one rule for
    lists: an item that is only a label ("Diagnostics:") becomes a chapter
    and its sub-items become objects of their own; any other item keeps its
    sub-items inside its own text, because they are its conditions.
  - headings and label items become the chapter tree (SPEC-HIERARCHY).

Identifiers are ``PREFIX-SECTION-NN``. With ``--id-map`` they survive
re-runs: unchanged text keeps its id, edited text keeps it when it is still
recognisably the same item, removed items are retired and never reused.

By default only counts are printed. ``--list`` also prints ids and text.
"""

from __future__ import annotations

import argparse
import csv
import difflib
import hashlib
import html
import json
import re
import sys
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

REQIF_NS = "http://www.omg.org/spec/ReqIF/20110401/reqif.xsd"
XHTML_NS = "http://www.w3.org/1999/xhtml"
DEFAULT_DATE = "1970-01-01T00:00:00Z"
FUZZY_SAME = 0.75
LABEL_MAX_WORDS = 12

_KEYWORDS = (
    ("shall not", r"\bshall\s+not\b"),
    ("must not", r"\bmust\s+not\b"),
    ("shall", r"\bshall\b|\b(?:is|are)\s+required\s+to\b"),
    ("must", r"\bmust\b"),
    ("should", r"\bshould\b"),
    ("may", r"\bmay\b|\b(?:is|are)\s+permitted\b"),
    ("will", r"\bwill\b"),
)
_KEYWORD_RES = tuple((name, re.compile(rx, re.IGNORECASE)) for name, rx in _KEYWORDS)
NORMATIVE = frozenset({"shall", "shall not", "must", "must not", "should"})
_OPEN_POINT = re.compile(r"\bT\.?B\.?[DC]\b\.?")
_SECTION = re.compile(r"^(\d+(?:\.\d+)*)\.?(?:\s|$)")


# --------------------------------------------------------------------------
# Document model
# --------------------------------------------------------------------------

@dataclass
class Node:
    """One block of the page. ``children`` is used by list items only."""

    kind: str  # heading | para | bullet | row
    text: str
    level: int = 0
    label: str = ""
    children: list["Node"] = field(default_factory=list)


@dataclass
class Unit:
    """One future SPEC-OBJECT."""

    path: tuple[str, ...]
    section: str
    label: str
    lines: list[str]
    uid: str = ""
    original: str = ""

    @property
    def text(self) -> str:
        return "\n".join(self.lines)

    @property
    def keyword(self) -> str:
        return find_keyword(self.text)

    @property
    def open_point(self) -> bool:
        return _OPEN_POINT.search(self.text) is not None


def find_keyword(text: str) -> str:
    """The earliest modal keyword in ``text``, or ``none``."""
    best_pos, best = None, "none"
    for name, pattern in _KEYWORD_RES:
        match = pattern.search(text)
        if match is not None and (best_pos is None or match.start() < best_pos):
            best_pos, best = match.start(), name
    return best


def _squash(text: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(text).replace("\u00a0", " ")).strip()


# --------------------------------------------------------------------------
# Markdown input
# --------------------------------------------------------------------------

_MD_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_MD_BULLET = re.compile(r"^(\s*)(?:[-*+]|\d+[.)])(?:\s+(.*))?$")
_MD_RULE = re.compile(r"^\s*([-*_])(?:\s*\1){2,}\s*$")
_MD_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)*\|?\s*$")
_MD_LEAD_BOLD = re.compile(r"^\*\*(.+?)\*\*")
_MD_ESCAPE = re.compile(r"\\([\\`*_{}\[\]()#+\-.!>|~<])")


def _md_clean(text: str) -> str:
    text = re.sub(r"<((?:https?|mailto):[^>\s]+)>", r"\1", text)
    text = re.sub(
        r"\[([^\]]*)\]\(([^)\s]+)\)",
        lambda m: m.group(2) if m.group(1) in ("", m.group(2)) else f"{m.group(1)} ({m.group(2)})",
        text,
    )
    text = text.replace("**", "")
    text = re.sub(r"(?<![\w*\\])\*(?!\s)([^*]+?)(?<!\s)\*(?![\w*])", r"\1", text)
    text = text.replace("`", "")
    text = _MD_ESCAPE.sub(r"\1", text)
    return _squash(text)


def _md_inline(raw: str) -> tuple[str, str]:
    """Clean text, and the bold lead-in label when the item starts with one."""
    raw = raw.strip()
    label = ""
    match = _MD_LEAD_BOLD.match(raw)
    if match is not None:
        inner = match.group(1).rstrip()
        rest = raw[match.end():].lstrip()
        if inner.endswith(":") or rest.startswith(":") or rest == "":
            label = _md_clean(inner).rstrip(":").strip()
    return _md_clean(raw), label


def _md_cells(line: str) -> list[str]:
    line = line.strip()
    if line.startswith("|"):
        line = line[1:]
    if line.endswith("|") and not line.endswith("\\|"):
        line = line[:-1]
    return [_md_clean(cell) for cell in re.split(r"(?<!\\)\|", line)]


def parse_markdown(text: str) -> list[Node]:
    out: list[Node] = []
    stack: list[tuple[int, Node | None]] = []
    para: list[str] = []
    header: list[str] | None = None
    last_bullet: Node | None = None

    def flush_para() -> None:
        if para:
            clean, label = _md_inline(" ".join(para))
            if clean:
                out.append(Node("para", clean, label=label))
            para.clear()

    for raw in text.splitlines():
        line = raw.rstrip().replace("\t", "    ")
        if not line.strip():
            flush_para()
            header = None
            continue
        if _MD_RULE.match(line):
            flush_para()
            continue
        heading = _MD_HEADING.match(line)
        if heading is not None:
            flush_para()
            stack.clear()
            last_bullet = None
            title = _md_clean(heading.group(2))
            if title:
                out.append(Node("heading", title, level=len(heading.group(1))))
            continue
        if line.lstrip().startswith("|"):
            flush_para()
            if _MD_TABLE_SEP.match(line):
                continue
            cells = _md_cells(line)
            if header is None:
                header = cells
            else:
                out.append(_row_node(header, cells))
            continue
        header = None
        bullet = _MD_BULLET.match(line)
        if bullet is not None:
            flush_para()
            indent = len(bullet.group(1))
            while stack and stack[-1][0] >= indent:
                stack.pop()
            parent = next((node for _, node in reversed(stack) if node is not None), None)
            body = (bullet.group(2) or "").strip()
            if not body:
                stack.append((indent, None))
                continue
            clean, label = _md_inline(body)
            node = Node("bullet", clean, label=label)
            (parent.children if parent is not None else out).append(node)
            stack.append((indent, node))
            last_bullet = node
            continue
        indent = len(line) - len(line.lstrip())
        if stack and indent > 0 and last_bullet is not None:
            last_bullet.text = _squash(f"{last_bullet.text} {_md_clean(line)}")
            continue
        stack.clear()
        last_bullet = None
        para.append(line.strip())
    flush_para()
    return out


def _row_node(header: list[str], cells: list[str]) -> Node:
    parts = []
    for index, cell in enumerate(cells):
        if not cell:
            continue
        name = header[index] if index < len(header) and header[index] else f"column {index + 1}"
        parts.append(f"{name}: {cell}")
    label = next((cell for cell in cells if cell), "")
    return Node("row", "; ".join(parts), label=label)


# --------------------------------------------------------------------------
# HTML input
# --------------------------------------------------------------------------

_SKIP_TAGS = frozenset({"script", "style", "title", "head", "ac:parameter"})
_HEADING_TAGS = {f"h{n}": n for n in range(1, 7)}
_BREAK_TAGS = frozenset({"p", "div", "blockquote", "pre", "section", "article"})
_VOID_TAGS = frozenset({"br", "hr", "img", "meta", "link", "input", "col", "wbr"})


class _HtmlReader(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[Node] = []
        self.buf: list[str] = []
        self.skip = 0
        self.heading = 0
        self.items: list[Node] = []
        self.cell_depth = 0
        self.cells: list[str] | None = None
        self.headers: list[list[str] | None] = []
        self.row_is_header = False
        self.bold_at_start = False
        self.label = ""

    # -- text ------------------------------------------------------------
    def _take(self) -> tuple[str, str]:
        text = _squash("".join(self.buf))
        label = self.label
        self.buf.clear()
        self.label = ""
        self.bold_at_start = False
        if label and not (label.endswith(":") or text[len(label):].lstrip().startswith(":") or text == label):
            label = ""
        return text, label.rstrip(":").strip()

    def _flush(self) -> None:
        if self.cell_depth:
            return
        text, label = self._take()
        if not text:
            return
        if self.heading:
            self.out.append(Node("heading", text, level=self.heading))
        elif self.items:
            item = self.items[-1]
            if item.text:
                item.text = f"{item.text} {text}"
            else:
                item.text, item.label = text, label
        else:
            self.out.append(Node("para", text, label=label))

    # -- tags ------------------------------------------------------------
    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in _SKIP_TAGS:
            self.skip += 1
            return
        if self.skip:
            return
        if tag == "br":
            self.buf.append(" ")
        elif tag in _HEADING_TAGS:
            self._flush()
            self.heading = _HEADING_TAGS[tag]
        elif tag in ("ul", "ol"):
            self._flush()
            if self.cell_depth:
                self.buf.append(" ")
        elif tag == "li":
            self._flush()
            if self.cell_depth:
                self.buf.append("; ")
                return
            node = Node("bullet", "")
            (self.items[-1].children if self.items else self.out).append(node)
            self.items.append(node)
        elif tag == "table":
            self._flush()
            self.headers.append(None)
        elif tag == "tr":
            self.cells = []
            self.row_is_header = False
        elif tag in ("td", "th"):
            if self.cell_depth == 0:
                self.buf.clear()
            self.cell_depth += 1
            if tag == "th":
                self.row_is_header = True
        elif tag in ("strong", "b"):
            if not "".join(self.buf).strip() and not self.label:
                self.bold_at_start = True
                self.buf.clear()
        elif tag in _BREAK_TAGS:
            self._flush()
            if self.cell_depth:
                self.buf.append(" ")

    def handle_startendtag(self, tag: str, attrs) -> None:
        if tag == "br" and not self.skip:
            self.buf.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIP_TAGS:
            self.skip = max(0, self.skip - 1)
            return
        if self.skip or tag in _VOID_TAGS:
            return
        if tag in _HEADING_TAGS:
            self._flush()
            self.heading = 0
        elif tag in ("strong", "b"):
            if self.bold_at_start:
                self.label = _squash("".join(self.buf))
                self.bold_at_start = False
        elif tag == "li":
            if self.cell_depth:
                return
            self._flush()
            if self.items:
                self.items.pop()
        elif tag in ("td", "th"):
            if self.cell_depth:
                self.cell_depth -= 1
                if self.cell_depth == 0 and self.cells is not None:
                    self.cells.append(self._take()[0])
        elif tag == "tr":
            cells, self.cells = self.cells, None
            if not cells or not self.headers:
                return
            if self.headers[-1] is None:
                self.headers[-1] = cells
            elif not self.row_is_header:
                self.out.append(_row_node(self.headers[-1], cells))
        elif tag == "table":
            if self.headers:
                self.headers.pop()
        elif tag in _BREAK_TAGS or tag in ("ul", "ol"):
            self._flush()

    def handle_data(self, data: str) -> None:
        if not self.skip:
            self.buf.append(data)


def parse_html(text: str) -> list[Node]:
    reader = _HtmlReader()
    reader.feed(text)
    reader.close()
    reader._flush()
    return reader.out


def _promote_empty(nodes: list[Node]) -> list[Node]:
    """Drop list items with no text; their children take their place."""
    result: list[Node] = []
    for node in nodes:
        node.children = _promote_empty(node.children)
        if node.kind == "bullet" and not node.text:
            result.extend(node.children)
        else:
            result.append(node)
    return result


def parse(text: str, fmt: str = "auto") -> tuple[list[Node], str]:
    if fmt == "auto":
        fmt = "html" if re.search(r"<(?:p|h[1-6]|ul|ol|table|div)\b", text, re.IGNORECASE) else "markdown"
    nodes = parse_html(text) if fmt == "html" else parse_markdown(text)
    return _promote_empty(nodes), fmt


# --------------------------------------------------------------------------
# Units
# --------------------------------------------------------------------------

def _is_label_only(node: Node) -> bool:
    text = node.text
    return (
        text.endswith(":")
        and len(text.split()) <= LABEL_MAX_WORDS
        and find_keyword(text) == "none"
    )


def _flatten(children: list[Node], depth: int = 0) -> list[str]:
    lines: list[str] = []
    for child in children:
        lines.append(f"{'  ' * depth}- {child.text}")
        lines.extend(_flatten(child.children, depth + 1))
    return lines


def build_units(nodes: list[Node]) -> list[Unit]:
    units: list[Unit] = []
    headings: list[tuple[int, str]] = []

    def section() -> str:
        for _, title in reversed(headings):
            match = _SECTION.match(title)
            if match is not None:
                return match.group(1)
        return "0"

    def add(node: Node, context: tuple[str, ...]) -> None:
        path = tuple(title for _, title in headings) + context
        if node.kind == "bullet" and node.children and _is_label_only(node):
            label = node.text.rstrip(":").strip()
            for child in node.children:
                add(child, context + (label,))
            return
        lines = [node.text] + _flatten(node.children)
        units.append(Unit(path, section(), node.label, lines))

    for node in nodes:
        if node.kind == "heading":
            while headings and headings[-1][0] >= node.level:
                headings.pop()
            headings.append((node.level, node.text))
            continue
        add(node, ())
    return units


# --------------------------------------------------------------------------
# Identifiers
# --------------------------------------------------------------------------

def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().casefold()


def _digest(text: str) -> str:
    return hashlib.sha256(_norm(text).encode("utf-8")).hexdigest()


def assign_ids(units: list[Unit], prefix: str, id_map: dict | None) -> dict:
    """Give every unit an id. Returns the updated map and the counts.

    Map entry: ``{id: {"section", "hash", "text", "retired"}}``. ``text`` is
    the normalised wording, kept so that an edited item can be recognised.
    """
    entries = {uid: entry.copy() for uid, entry in (id_map or {}).get("ids", {}).items()}
    by_hash: dict[str, list[str]] = {}
    for uid, entry in entries.items():
        if not entry.get("retired"):
            by_hash.setdefault(entry["hash"], []).append(uid)
    used: set[str] = set()
    counts = {"kept": 0, "changed": 0, "new": 0, "retired": 0}

    pending: list[Unit] = []
    for unit in units:
        candidates = [uid for uid in by_hash.get(_digest(unit.text), []) if uid not in used]
        if candidates:
            unit.uid = candidates[0]
            used.add(unit.uid)
            entries[unit.uid]["section"] = unit.section
            counts["kept"] += 1
        else:
            pending.append(unit)

    for unit in pending:
        best_uid, best_ratio = "", FUZZY_SAME
        wording = _norm(unit.text)
        for uid, entry in entries.items():
            if uid in used or entry.get("retired") or entry.get("section") != unit.section:
                continue
            ratio = difflib.SequenceMatcher(None, entry.get("text", ""), wording).ratio()
            if ratio >= best_ratio:
                best_uid, best_ratio = uid, ratio
        if best_uid:
            unit.uid = best_uid
            used.add(best_uid)
            entries[best_uid].update(hash=_digest(unit.text), text=wording)
            counts["changed"] += 1

    highest: dict[str, int] = {}
    # A move updates the section used for fuzzy matching. Allocation always
    # reserves the number in the original id, even after a move or retirement.
    for uid in entries:
        section, _, tail = uid.removeprefix(prefix + "-").rpartition("-")
        if section and tail.isdigit():
            highest[section] = max(highest.get(section, 0), int(tail))
    for unit in units:
        if unit.uid:
            continue
        number = highest.get(unit.section, 0) + 1
        highest[unit.section] = number
        unit.uid = f"{prefix}-{unit.section}-{number:02d}"
        used.add(unit.uid)
        entries[unit.uid] = {
            "section": unit.section,
            "hash": _digest(unit.text),
            "text": _norm(unit.text),
        }
        counts["new"] += 1

    for uid, entry in entries.items():
        if uid not in used and not entry.get("retired"):
            entry["retired"] = True
            counts["retired"] += 1
    return {"map": {"version": 1, "prefix": prefix, "ids": entries}, "counts": counts}


# --------------------------------------------------------------------------
# DBC names
# --------------------------------------------------------------------------

_DBC_MESSAGE = re.compile(r"^BO_\s+\d+\s+(\w+)\s*:")
_DBC_SIGNAL = re.compile(r"^\s*SG_\s+(\w+)")
_TOKEN = re.compile(r"(?<![\w.])(\w+)(?:\.(\w+))?(?!\w)")
_CAMEL = re.compile(r"[a-z][A-Z]")
NAME_CLASSES = ("message", "qualified", "bare_unique", "ambiguous", "unknown", "case_differs")


@dataclass
class BusNames:
    messages: set[str] = field(default_factory=set)
    signals: dict[str, set[str]] = field(default_factory=dict)

    @property
    def signal_count(self) -> int:
        return sum(len(owners) for owners in self.signals.values())


def read_dbc_names(paths: list[Path]) -> BusNames:
    names = BusNames()
    for path in paths:
        data = path.read_bytes()
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            text = data.decode("cp1252", errors="replace")
        current = ""
        for line in text.splitlines():
            message = _DBC_MESSAGE.match(line)
            if message is not None:
                current = message.group(1)
                names.messages.add(current)
                continue
            signal = _DBC_SIGNAL.match(line)
            if signal is not None and current:
                names.signals.setdefault(signal.group(1), set()).add(current)
            elif line.strip() == "":
                current = ""
    return names


def _looks_like_identifier(token: str) -> bool:
    if not any(ch.isalpha() for ch in token):
        return False
    return "_" in token or _CAMEL.search(token) is not None


def scan_names(text: str, names: BusNames, qualify: bool) -> tuple[str, dict[str, set[str]]]:
    """Classify identifier-like tokens against the DBC names.

    Names are compared without regard to case, as grap's own identifier
    linking does; ``case_differs`` lists the tokens whose case is not the
    DBC's. Returns the text (bare unique signal names qualified when asked)
    and the tokens found per class.
    """
    found: dict[str, set[str]] = {key: set() for key in NAME_CLASSES}
    messages = {name.casefold(): name for name in names.messages}
    signals: dict[str, set[tuple[str, str]]] = {}
    for signal, owners in names.signals.items():
        signals.setdefault(signal.casefold(), set()).update((owner, signal) for owner in owners)

    def visit(match: re.Match) -> str:
        first, second = match.group(1), match.group(2)
        whole = match.group(0)
        if second is not None:
            pairs = signals.get(second.casefold(), ())
            owner = messages.get(first.casefold())
            hit = next((pair for pair in pairs if pair[0] == owner), None)
            if hit is not None:
                found["qualified"].add(whole)
                if whole != f"{hit[0]}.{hit[1]}":
                    found["case_differs"].add(whole)
                return whole
            # "Name." at a sentence end, or a decimal: judge the first part alone.
            return visit_single(first) + "." + second
        return visit_single(first)

    def visit_single(token: str) -> str:
        folded = token.casefold()
        if folded in messages:
            found["message"].add(token)
            if messages[folded] != token:
                found["case_differs"].add(token)
        elif folded in signals:
            pairs = signals[folded]
            if len(pairs) == 1:
                owner, signal = next(iter(pairs))
                found["bare_unique"].add(token)
                if signal != token:
                    found["case_differs"].add(token)
                if qualify:
                    return f"{owner}.{signal}"
            else:
                found["ambiguous"].add(token)
        elif _looks_like_identifier(token):
            found["unknown"].add(token)
        return token

    return _TOKEN.sub(visit, text), found


# --------------------------------------------------------------------------
# ReqIF output
# --------------------------------------------------------------------------

def _long_name(unit: Unit) -> str:
    if unit.label:
        return unit.label
    first = unit.lines[0]
    return first if len(first) <= 60 else first[:57].rstrip() + "..."


def write_reqif(units: list[Unit], title: str, date: str, with_original: bool) -> str:
    stamp = quoteattr(date)
    out: list[str] = []
    add = out.append
    add('<?xml version="1.0" encoding="UTF-8"?>')
    add(f'<REQ-IF xmlns="{REQIF_NS}" xmlns:xhtml="{XHTML_NS}">')
    add("  <THE-HEADER>")
    add('    <REQ-IF-HEADER IDENTIFIER="_header">')
    add(f"      <CREATION-TIME>{escape(date)}</CREATION-TIME>")
    add("      <REQ-IF-TOOL-ID>confluence_to_reqif</REQ-IF-TOOL-ID>")
    add("      <REQ-IF-VERSION>1.0</REQ-IF-VERSION>")
    add("      <SOURCE-TOOL-ID>Confluence</SOURCE-TOOL-ID>")
    add(f"      <TITLE>{escape(title)}</TITLE>")
    add("    </REQ-IF-HEADER>")
    add("  </THE-HEADER>")
    add("  <CORE-CONTENT>")
    add("    <REQ-IF-CONTENT>")
    add("      <DATATYPES>")
    add(f'        <DATATYPE-DEFINITION-STRING IDENTIFIER="_dt_string" LONG-NAME="String" LAST-CHANGE={stamp} MAX-LENGTH="4000"/>')
    add(f'        <DATATYPE-DEFINITION-XHTML IDENTIFIER="_dt_xhtml" LONG-NAME="XHTML" LAST-CHANGE={stamp}/>')
    add("      </DATATYPES>")
    add("      <SPEC-TYPES>")
    add(f'        <SPEC-OBJECT-TYPE IDENTIFIER="_sot_req" LONG-NAME="Requirement" LAST-CHANGE={stamp}>')
    add("          <SPEC-ATTRIBUTES>")
    add(f'            <ATTRIBUTE-DEFINITION-XHTML IDENTIFIER="_ad_text" LONG-NAME="ReqIF.Text" LAST-CHANGE={stamp}>')
    add("              <TYPE><DATATYPE-DEFINITION-XHTML-REF>_dt_xhtml</DATATYPE-DEFINITION-XHTML-REF></TYPE>")
    add("            </ATTRIBUTE-DEFINITION-XHTML>")
    strings = [("_ad_foreign", "ReqIF.ForeignID"), ("_ad_section", "Section"),
               ("_ad_keyword", "Keyword"), ("_ad_open", "OpenPoint")]
    if with_original:
        strings.append(("_ad_original", "OriginalText"))
    for ident, name in strings:
        add(f'            <ATTRIBUTE-DEFINITION-STRING IDENTIFIER="{ident}" LONG-NAME="{name}" LAST-CHANGE={stamp}>')
        add("              <TYPE><DATATYPE-DEFINITION-STRING-REF>_dt_string</DATATYPE-DEFINITION-STRING-REF></TYPE>")
        add("            </ATTRIBUTE-DEFINITION-STRING>")
    add("          </SPEC-ATTRIBUTES>")
    add("        </SPEC-OBJECT-TYPE>")
    add(f'        <SPECIFICATION-TYPE IDENTIFIER="_st_spec" LONG-NAME="Specification" LAST-CHANGE={stamp}/>')
    add("      </SPEC-TYPES>")
    add("      <SPEC-OBJECTS>")
    for unit in units:
        add(f"        <SPEC-OBJECT IDENTIFIER={quoteattr(unit.uid)} LONG-NAME={quoteattr(_long_name(unit))} LAST-CHANGE={stamp}>")
        add("          <TYPE><SPEC-OBJECT-TYPE-REF>_sot_req</SPEC-OBJECT-TYPE-REF></TYPE>")
        add("          <VALUES>")
        add("            <ATTRIBUTE-VALUE-XHTML>")
        add("              <DEFINITION><ATTRIBUTE-DEFINITION-XHTML-REF>_ad_text</ATTRIBUTE-DEFINITION-XHTML-REF></DEFINITION>")
        add(f"              <THE-VALUE><xhtml:div>{escape(unit.text)}</xhtml:div></THE-VALUE>")
        add("            </ATTRIBUTE-VALUE-XHTML>")
        values = [("_ad_foreign", unit.uid), ("_ad_section", unit.section),
                  ("_ad_keyword", unit.keyword), ("_ad_open", "yes" if unit.open_point else "no")]
        if with_original and unit.original:
            values.append(("_ad_original", unit.original))
        for ident, value in values:
            add(f"            <ATTRIBUTE-VALUE-STRING THE-VALUE={quoteattr(value)}>")
            add(f"              <DEFINITION><ATTRIBUTE-DEFINITION-STRING-REF>{ident}</ATTRIBUTE-DEFINITION-STRING-REF></DEFINITION>")
            add("            </ATTRIBUTE-VALUE-STRING>")
        add("          </VALUES>")
        add("        </SPEC-OBJECT>")
    add("      </SPEC-OBJECTS>")
    add("      <SPECIFICATIONS>")
    add(f'        <SPECIFICATION IDENTIFIER="_spec" LONG-NAME={quoteattr(title)} LAST-CHANGE={stamp}>')
    add("          <TYPE><SPECIFICATION-TYPE-REF>_st_spec</SPECIFICATION-TYPE-REF></TYPE>")
    add("          <CHILDREN>")
    out.extend(_hierarchy(units, stamp))
    add("          </CHILDREN>")
    add("        </SPECIFICATION>")
    add("      </SPECIFICATIONS>")
    add("    </REQ-IF-CONTENT>")
    add("  </CORE-CONTENT>")
    add("</REQ-IF>")
    return "\n".join(out) + "\n"


def _hierarchy(units: list[Unit], stamp: str) -> list[str]:
    lines: list[str] = []
    open_path: tuple[str, ...] = ()
    counter = 0

    def pad() -> str:
        return "  " * (6 + 2 * len(open_path))

    def close_to(depth: int) -> None:
        nonlocal open_path
        while len(open_path) > depth:
            open_path = open_path[:-1]
            lines.append(f"{pad()}  </CHILDREN>")
            lines.append(f"{pad()}</SPEC-HIERARCHY>")

    for unit in units:
        common = 0
        while (common < len(open_path) and common < len(unit.path)
               and open_path[common] == unit.path[common]):
            common += 1
        close_to(common)
        for title in unit.path[common:]:
            counter += 1
            lines.append(f'{pad()}<SPEC-HIERARCHY IDENTIFIER="_h{counter}" LONG-NAME={quoteattr(title)} LAST-CHANGE={stamp}>')
            lines.append(f"{pad()}  <CHILDREN>")
            open_path = open_path + (title,)
        counter += 1
        lines.append(f'{pad()}<SPEC-HIERARCHY IDENTIFIER="_h{counter}" LAST-CHANGE={stamp}>')
        lines.append(f"{pad()}  <OBJECT><SPEC-OBJECT-REF>{escape(unit.uid)}</SPEC-OBJECT-REF></OBJECT>")
        lines.append(f"{pad()}</SPEC-HIERARCHY>")
    close_to(0)
    return lines


# --------------------------------------------------------------------------
# Command line
# --------------------------------------------------------------------------

def convert(text: str, *, prefix: str, title: str, fmt: str = "auto", scope: str = "all",
            id_map: dict | None = None, names: BusNames | None = None,
            qualify: bool = False, date: str = DEFAULT_DATE) -> dict:
    nodes, used_format = parse(text, fmt)
    all_units = build_units(nodes)
    units = [u for u in all_units if scope == "all" or u.keyword in NORMATIVE]

    found_total: dict[str, set[str]] = {}
    if names is not None:
        for unit in units:
            before = unit.text
            after, found = scan_names(before, names, qualify)
            for key, tokens in found.items():
                found_total.setdefault(key, set()).update(tokens)
            if after != before:
                unit.original = before
                unit.lines = after.split("\n")

    # Ids follow the page wording, so a later DBC change does not move them.
    wording = {id(u): (u.original or u.text) for u in units}
    shadow = [Unit(u.path, u.section, u.label, wording[id(u)].split("\n")) for u in units]
    ids = assign_ids(shadow, prefix, id_map)
    for unit, twin in zip(units, shadow):
        unit.uid = twin.uid

    keywords: dict[str, int] = {}
    for unit in units:
        keywords[unit.keyword] = keywords.get(unit.keyword, 0) + 1
    return {
        "format": used_format,
        "units": units,
        "skipped": len(all_units) - len(units),
        "keywords": keywords,
        "open_points": sum(1 for u in units if u.open_point),
        "ids": ids,
        "names": found_total,
        "reqif": write_reqif(units, title, date, with_original=any(u.original for u in units)),
    }


def _report(result: dict, names: BusNames | None, has_map: bool, show: bool) -> list[str]:
    units = result["units"]
    lines = [f"input format={result['format']}",
             f"objects={len(units)} skipped_not_normative={result['skipped']}"]
    order = [name for name, _ in _KEYWORDS] + ["none"]
    lines.append("keywords " + " ".join(
        f"{name.replace(' ', '_')}={result['keywords'].get(name, 0)}" for name in order))
    lines.append(f"open_points={result['open_points']}")
    counts = result["ids"]["counts"]
    lines.append("ids " + " ".join(f"{key}={counts[key]}" for key in ("new", "kept", "changed", "retired"))
                 + ("" if has_map else " (no --id-map: ids are positional and will shift when the page changes)"))
    if names is not None:
        found = result["names"]
        lines.append(f"dbc messages={len(names.messages)} signals={names.signal_count}")
        lines.append("names " + " ".join(
            f"{key}={len(found.get(key, ()))}"
            for key in NAME_CLASSES))
    if show:
        for unit in units:
            flag = " [open]" if unit.open_point else ""
            lines.append(f"  {unit.uid}  {unit.keyword}{flag}  {unit.lines[0][:90]}")
        for key in ("bare_unique", "ambiguous", "unknown", "case_differs"):
            tokens = sorted(result["names"].get(key, ()))
            if tokens:
                lines.append(f"  {key}: {', '.join(tokens)}")
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Convert a Confluence page (Markdown or HTML file) into ReqIF 1.0.")
    parser.add_argument("input", type=Path, help="Page body saved as .md or .html")
    parser.add_argument("--out", required=True, type=Path, help="ReqIF file to write")
    parser.add_argument("--prefix", required=True, help="Identifier prefix, for example MOD")
    parser.add_argument("--format", choices=("auto", "markdown", "html"), default="auto")
    parser.add_argument("--title", help="Specification title (default: the input file stem)")
    parser.add_argument("--scope", choices=("all", "normative"), default="all",
                        help="normative keeps only items with shall, must or should")
    parser.add_argument("--id-map", type=Path, help="JSON file that keeps ids stable between runs")
    parser.add_argument("--dbc", action="append", default=[], type=Path,
                        help="DBC file to check names against (repeatable)")
    parser.add_argument("--qualify-signals", action="store_true",
                        help="Rewrite a bare signal name that one message owns as Message.Signal")
    parser.add_argument("--review-csv", type=Path, help="Write the id table for human review")
    parser.add_argument("--date", default=DEFAULT_DATE,
                        help="Timestamp written into the file (fixed by default, so output is reproducible)")
    parser.add_argument("--list", action="store_true", help="Also print ids, text and names")
    args = parser.parse_args(argv)

    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*(?:-[A-Za-z0-9_]+)*", args.prefix):
        parser.error("--prefix must be letters, digits, underscores and single dashes")
    if args.qualify_signals and not args.dbc:
        parser.error("--qualify-signals needs --dbc")

    text = args.input.read_text(encoding="utf-8-sig")
    id_map = None
    if args.id_map is not None and args.id_map.exists():
        id_map = json.loads(args.id_map.read_text(encoding="utf-8"))
        if id_map.get("prefix") not in (None, args.prefix):
            parser.error(f"{args.id_map} was made with prefix {id_map.get('prefix')!r}")
    names = read_dbc_names(args.dbc) if args.dbc else None

    result = convert(text, prefix=args.prefix, title=args.title or args.input.stem,
                     fmt=args.format, scope=args.scope, id_map=id_map, names=names,
                     qualify=args.qualify_signals, date=args.date)
    for line in _report(result, names, args.id_map is not None, args.list):
        print(line)
    if not result["units"]:
        print("nothing to write: no objects found")
        return 1

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(result["reqif"], encoding="utf-8", newline="\n")
    if args.id_map is not None:
        args.id_map.write_text(
            json.dumps(result["ids"]["map"], indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8", newline="\n")
    if args.review_csv is not None:
        with args.review_csv.open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["id", "section", "chapter", "keyword", "open_point", "text"])
            for unit in result["units"]:
                writer.writerow([unit.uid, unit.section, " > ".join(unit.path), unit.keyword,
                                 "yes" if unit.open_point else "no", unit.text])
    print(f"wrote {args.out.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
