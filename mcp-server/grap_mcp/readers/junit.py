"""Import explicitly tagged, passing host tests from one JUnit snapshot.

No test executable is run. Bind source comments only to unique, exact case
names. Keep the report and source digests with every verification edge.
"""

from __future__ import annotations

import hashlib
import re
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from pathlib import Path

from grap_mcp.readers import SourceItem, SourceLink

_ID = r"[\w.-]+"
_IDS = rf"{_ID}(?:\s*,\s*{_ID})*"
_COMMENT = re.compile(
    rf"\s*(?://+|#|/\*+)\s*(?:Test:\s*(?P<case>\S+)\s+)?"
    rf"Verifies:\s*(?P<ids>{_IDS})\s*(?:\*/)?\s*"
)
_FUNCTION = re.compile(r"\s*(?:static\s+)?(?:void|def|fn)\s+(\w+)\s*\(")
_IN_NAME = re.compile(rf"(?:^|\s|\[)Verifies:\s*({_IDS})\s*\]?$")


def _source_tags(paths: list[Path]):
    tags = defaultdict(list)
    for path in paths:
        data = path.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        lines = data.decode("utf-8-sig").splitlines()
        for number, line in enumerate(lines, 1):
            match = _COMMENT.fullmatch(line)
            if not match:
                continue
            name = match["case"]
            if not name and number < len(lines):
                function = _FUNCTION.match(lines[number])
                if function:
                    name = function[1]
            if not name:
                raise ValueError("unbound source verification tag")
            tags[name].append((match["ids"], f"{path.name}:{number} sha256={digest}"))
    return tags


def _passed(case: ET.Element) -> bool:
    if any(child.tag in {"failure", "error", "skipped", "disabled"} for child in case):
        return False
    if case.get("disabled", "false").casefold() not in {"false", "0"}:
        return False
    for field in ("status", "result"):
        value = case.get(field, "").casefold()
        if value not in {"", "run", "passed", "pass", "completed", "success"}:
            return False
    return True


def _cases(suite: ET.Element) -> list[ET.Element]:
    """Only direct suite children count. A log can contain arbitrary XML."""
    cases = []
    for child in suite:
        if child.tag in {"testsuite", "testsuites"}:
            cases.extend(_cases(child))
        elif child.tag == "testcase" and suite.tag == "testsuite":
            cases.append(child)
    # A nonzero failure summary without the corresponding records cannot
    # tell us which tests passed. Refuse the snapshot rather than guessing.
    for total, detail in (("failures", "failure"), ("errors", "error"), ("skipped", "skipped")):
        reported = int(suite.get(total, "0"))
        if reported > sum(case.find(detail) is not None for case in cases):
            raise ValueError("JUnit summary lacks matching testcase outcomes")
    return cases


def _inline(case: ET.Element, name: str):
    match = _IN_NAME.search(name)
    if match:
        yield match[1]
    for prop in case.findall("./properties/property"):
        if prop.get("name") == "Verifies":
            yield prop.get("value", "")


def read_junit(path: Path, sources: list[Path], requirements: list[SourceItem],
               *, source_id: str, release: str) -> tuple[list[SourceItem], dict]:
    """Only unambiguous requirement IDs in the current build may receive edges."""
    data = path.read_bytes()
    text = data.decode("utf-8-sig")
    if "<!DOCTYPE" in text or "<!ENTITY" in text:
        raise ValueError("DTD in JUnit")
    root = ET.fromstring(text)
    for element in root.iter():
        element.tag = element.tag.rsplit("}", 1)[-1]
    if root.tag not in {"testsuite", "testsuites"}:
        raise ValueError("expected JUnit report")
    digest = hashlib.sha256(data).hexdigest()
    cases = _cases(root)
    counts = Counter(case.attrib["name"] for case in cases)
    tags = _source_tags(sources)
    targets = defaultdict(set)
    for item in requirements:
        if item.kind_hint == "requirement":
            for value in (item.item_id, item.attributes.get("native_id")):
                if value:
                    targets[value].add((item.source_id, item.item_id))

    results = []
    unresolved = 0
    ambiguous = 0
    for index, case in enumerate(cases, 1):
        name = case.attrib["name"]
        if counts[name] != 1 or len(tags[name]) > 1:
            ambiguous += 1
            continue
        if not name.strip() or not _passed(case):
            continue
        citation = f"{path.name} testcase={index} sha256={digest}"
        declarations = [(ids, citation) for ids in _inline(case, name)] + tags[name]
        references = defaultdict(list)
        for ids, origin in declarations:
            for tag in ids.split(","):
                matches = targets.get(tag.strip(), ())
                if len(matches) != 1:
                    unresolved += 1
                    continue
                references[next(iter(matches))].append(origin)
        if not references:
            continue
        links = [
            SourceLink("verifies", target, "passed", list(dict.fromkeys([citation, *origins])),
                       target_source_id=source)
            for (source, target), origins in sorted(references.items())
        ]
        results.append(SourceItem(
            source_id=source_id, release=release, item_id=name, kind_hint="test_case",
            text=name, heading_path=[], attributes={"status": "passed"}, links=links,
            file=path.name, sha256=digest,
        ))
    return results, {
        "cases": len(cases), "linked_cases": len(results), "ambiguous_cases": ambiguous,
        "unresolved_tags": unresolved, "unmatched_names": len(tags.keys() - counts.keys()),
    }
