#!/usr/bin/env python3
"""Compare two complete Cargo impact directories without building or running the project."""

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp-server"))

from grap_mcp.evidence.impact_archive import read_campaign  # noqa: E402
from grap_mcp.evidence.impact_history import compare, describe  # noqa: E402


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("current", type=Path)
    parser.add_argument("--baseline-sha256", help="require this SHA-256 of the baseline report.json")
    parser.add_argument("--json", action="store_true", help="print the complete comparison as JSON")
    args = parser.parse_args(argv)
    try:
        previous = read_campaign(args.baseline, args.baseline_sha256)
        history = compare(previous, read_campaign(args.current))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    if args.json:
        print(json.dumps(history, indent=2))
    else:
        print(*describe(history), sep="\n")
    return history["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())
