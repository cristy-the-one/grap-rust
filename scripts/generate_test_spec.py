#!/usr/bin/env python3
"""Generate a test specification from a built automotive graph.

    python scripts/generate_test_spec.py --graph DIR --workspace DIR --run-id ID \
        [--scope-ids ID[,ID...]] --provider stub|local --stub-reply FILE --out DIR

``--graph`` is the ``--out`` directory of ``scripts/build_automotive_graph.py``
(``graph/`` and ``projection.json``). The graph and the projection are loaded
with that script's loader, including its label check. ``stub`` reads one §5
JSON reply from ``--stub-reply``. ``local`` is ``LoopbackProvider()``.
Emitted documents go to ``<out>/emitted``. When the recorded status is ``ok``,
the last draft is written to ``<out>/specification.json`` and the testpoints
document to ``<out>/testpoints.json``. Otherwise those files are not written.
Use --graph DIR --scope-ids ID[,ID...] --preflight to test reachability
without a workspace or provider. Local generation enforces this check.
--keep-rejected DIR saves only the last failed draft and validation issues
in a new directory. No prompt, requirement passage or issue value is printed.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

_SCRIPTS = Path(__file__).resolve().parent
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

import build_automotive_graph as graph_cmd  # noqa: E402

import pygrap  # noqa: E402
from grap_mcp.kee.llm import LocalModelError, LoopbackProvider, StubProvider  # noqa: E402
from grap_mcp.procedure_context import (  # noqa: E402
    ScopeError, as_testpoints, fetch_context, format_summary, select_requirements,
)
from grap_mcp.procedure_model import ModelError, run_generate_test_spec  # noqa: E402

_POSITIVE_FIELDS = (
    "preconditions",
    "stimulus",
    "expected_observable_result",
    "pass_criterion",
)


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if not args.preflight:
        if not all((args.provider, args.workspace, args.run_id, args.out)):
            parser.error("generation requires --provider, --workspace, --run-id and --out")
        if args.provider == "stub" and args.stub_reply is None:
            parser.error("--stub-reply is required with --provider stub")
        if args.keep_rejected is not None and args.keep_rejected.exists():
            print("rejected draft directory already exists")
            return 1
    try:
        return _execute(args)
    except LocalModelError as exc:
        print(f"model_error {exc}")
        return 1
    except graph_cmd.ProjectionMismatch as exc:
        print(str(exc))
        return 1


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Generate a test specification from a built automotive graph.",
    )
    parser.add_argument(
        "--graph",
        required=True,
        type=Path,
        help="Output directory of build_automotive_graph.py (graph/ and projection.json)",
    )
    parser.add_argument(
        "--preflight", action="store_true",
        help="Report context counts per requirement and stop before generation",
    )
    parser.add_argument(
        "--keep-rejected", type=Path, metavar="DIR",
        help="On failed validation, write the last draft and issues in a fresh private directory",
    )
    parser.add_argument("--workspace", type=Path)
    parser.add_argument("--run-id")
    parser.add_argument(
        "--scope-ids",
        help="Requirement ids, separated by commas",
    )
    parser.add_argument("--provider", choices=("stub", "local"))
    parser.add_argument(
        "--stub-reply",
        type=Path,
        help="§5 JSON reply. Required when --provider is stub",
    )
    parser.add_argument("--out", type=Path)
    return parser


def _execute(args) -> int:
    kg, projection = graph_cmd.load_graph_and_projection(Path(args.graph) / "graph")
    scope = _scope(args.scope_ids)
    # Stub replies are also used to replay isolated validation fixtures.
    if args.preflight or args.provider == "local":
        if not _preflight(kg, projection, scope):
            return 1
        if args.preflight:
            return 0
    workspace_dir = Path(args.workspace)
    workspace_dir.mkdir(parents=True, exist_ok=True)
    workspace = pygrap.Workspace.open(str(workspace_dir))
    out = Path(args.out)
    try:
        result = run_generate_test_spec(
            kg,
            projection,
            workspace,
            workspace_dir,
            out / "emitted",
            run_id=args.run_id,
            scope=scope,
            provider=_provider(args),
        )
    except (ModelError, json.JSONDecodeError):
        print("model_error invalid_reply")
        return 1
    except RuntimeError as exc:
        # The provider's own text can quote the reply. Print only the class.
        print(f"model_error finish_reason={_model_finish_reason(exc)}")
        return 1
    recorded = result.recorded
    if recorded.status == "ok":
        out.mkdir(parents=True, exist_ok=True)
        spec_path = out / "specification.json"
        draft = result.drafts[-1]
        spec_path.write_text(
            json.dumps(draft, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        document = _testpoints(kg, projection, recorded, draft)
        (out / "testpoints.json").write_text(
            json.dumps(document, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        print(f"{args.run_id} {spec_path}")
        print(format_summary(document))
        return 0
    issues = _last_issues(recorded)
    print(f"{recorded.status} n_issues={len(issues)}")
    if args.keep_rejected and recorded.status == "failed-validation" and result.drafts:
        _keep_rejected(args.keep_rejected, recorded, result.drafts[-1], issues)
    return 1


def _testpoints(kg, projection, recorded, draft) -> dict:
    """needs from the run's fetched requirements, plus the last draft's text."""
    groups = list((recorded.evidence or {}).get("requirements") or [])
    requirements = [{"key": group["key"]} for group in groups]
    document = as_testpoints(projection, fetch_context(kg, projection, requirements))
    cases = draft["cases"]
    for group, row in zip(groups, document["testpoints"]):
        # A verifies entry is the native id or the requirement node key.
        key = group["key"]
        matched = [
            case for case in cases
            if row["item_id"] in case["verifies"] or key in case["verifies"]
        ]
        positive = [case for case in matched if case["kind"] == "positive"]
        for field in _POSITIVE_FIELDS:
            row[field] = _distinct(positive, field)
        row["variants"] = _distinct(matched, "variant")
        row["negative_cases"] = _negative_stimuli(matched)
    return document


def _distinct(cases, field: str) -> str:
    seen: list[str] = []
    for case in cases:
        value = case.get(field)
        if not isinstance(value, str) or value == "" or value in seen:
            continue
        seen.append(value)
    return " | ".join(seen)


def _negative_stimuli(cases) -> str:
    found = []
    for case in cases:
        if case.get("kind") != "negative":
            continue
        value = case.get("stimulus")
        if not isinstance(value, str) or value == "":
            continue
        found.append(value)
    return " | ".join(found)


def _model_finish_reason(exc: BaseException) -> str:
    if "finish_reason='length'" in str(exc):
        return "length"
    return "other"


def _provider(args):
    if args.provider == "local":
        return LoopbackProvider()
    text = Path(args.stub_reply).read_text(encoding="utf-8")
    return StubProvider(responses=[text])


def _scope(raw: str | None):
    if raw is None:
        return {"source": "corpus"}  # Match the shipped procedure's default.
    return {"ids": [part.strip() for part in raw.split(",")]}


def _safe_id(value: str) -> str:
    """A model-supplied case id or imported item id must not print arbitrary text."""
    return value if re.fullmatch(r"[A-Za-z0-9_.:-]{1,100}", value) else "(redacted)"


def _preflight(kg, projection, scope) -> bool:
    try:
        selected = select_requirements(kg, projection, scope)
        groups = fetch_context(kg, projection, selected)["requirements"]
    except ScopeError:
        print("preflight failed: unknown or invalid scope or graph context")
        return False
    empty = 0
    for i, group in enumerate(groups, 1):
        count = len(group["nodes"])
        print(f"scope={i} id={_safe_id(group['item_id'])} context_nodes={count}")
        empty += count == 0
    if not groups or empty:
        print(f"preflight failed: requirements={len(groups)} empty_context={empty}")
        return False
    return True


def _keep_rejected(directory, recorded, draft, issues):
    for case, check in sorted({(issue["case"], issue["check"]) for issue in issues}):
        print(f"case={_safe_id(case)} check={_safe_id(check)}")
    review = {"status": recorded.status, "draft": draft, "issues": issues}
    try:
        directory.mkdir(mode=0o700, parents=True, exist_ok=False)
        with (directory / "rejected.json").open("x", encoding="utf-8") as file:
            json.dump(review, file, ensure_ascii=False, indent=2)
            file.write("\n")
    except OSError:
        print("could not save rejected draft")


def _last_issues(recorded) -> list[dict]:
    """The final validation round, excluding earlier repair attempts."""
    failed = [
        event
        for event in recorded.events
        if event.get("event_type") == "procedure_check_failed"
    ]
    if not failed:
        return []
    last = max(event["iteration"] for event in failed)
    return [
        {key: event[key] for key in ("case", "check", "value")}
        for event in failed if event["iteration"] == last
    ]


if __name__ == "__main__":
    sys.exit(main())
