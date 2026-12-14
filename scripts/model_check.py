#!/usr/bin/env python3
"""Exercise local test generation and its validation gate on the bundled brake light."""

from __future__ import annotations

import argparse
import io
import time
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory

import build_automotive_graph
import generate_test_spec

_FIXTURES = Path(__file__).resolve().parents[1] / "mcp-server" / "tests" / "fixtures"


def _rehearse(root: Path) -> int:
    graph = root / "graph-out"
    built = build_automotive_graph.main([
        "--reqif", str(_FIXTURES / "rehearsal" / "requirements.reqif"),
        "--dbc", str(_FIXTURES / "loom_judge" / "brake.dbc"),
        "--release", "R1", "--out", str(graph), "--provider", "stub",
    ])
    if built:
        return built
    return generate_test_spec.main([
        "--graph", str(graph), "--workspace", str(root / "ws"), "--run-id", "rehearsal",
        "--scope-ids", "REQ-BRK-001", "--provider", "local", "--out", str(root / "out"),
    ])


def main(argv: list[str] | None = None) -> int:
    argparse.ArgumentParser(
        description="Time a synthetic brake-light test specification using GRAP_LLM_BASE_URL "
                    "and GRAP_LLM_MODEL. Requires a local server. No user files are read.",
    ).parse_args(argv)
    start = time.perf_counter()
    log = io.StringIO()
    with TemporaryDirectory(prefix="grap-model-") as directory, redirect_stdout(log):
        code = _rehearse(Path(directory))
    elapsed = time.perf_counter() - start
    if code:
        for line in log.getvalue().splitlines():
            if line.startswith(("model_error ", "preflight failed", "failed-validation ")):
                print(line)
    print(f"model_check={'fail' if code else 'pass'} elapsed_s={elapsed:.2f}")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
