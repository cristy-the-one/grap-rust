#!/usr/bin/env python3
"""Find missing temporal observations and generate reviewable probes."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import xml.etree.ElementTree as ET
from zipfile import BadZipFile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "mcp-server"))

from grap_mcp.evidence.instrumentation import generate  # noqa: E402
from grap_mcp.evidence.probe_review import render_plan  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="single Rust binary (.rs) or a verified evidence ZIP")
    parser.add_argument("--out", type=Path, required=True, help="new directory for the plan and collectors")
    parser.add_argument("--profile", type=Path, help="temporal rules (ZIP default is kyron-temporal.json)")
    parser.add_argument("--events", type=Path, help="replay an existing capture before planning")
    parser.add_argument("--requirement", help="limit the plan to this requirement ID")
    parser.add_argument("--revision", default="", help="ZIP revision or unique prefix")
    parser.add_argument("--run", type=int, help="ZIP run ID for historical context")
    parser.add_argument("--shards", type=int, default=1, help="ZIP graph shard count")
    parser.add_argument("--json", action="store_true", help="also print the plan as JSON")
    args = parser.parse_args()
    if args.profile is None and args.source.suffix.lower() != ".zip":
        parser.error("Rust input needs --profile")
    if not 1 <= args.shards <= 64:
        parser.error("expected 1 to 64 shards")
    profile = args.profile or HERE.parent / "examples" / "kyron-temporal.json"
    try:
        plan, files = generate(args.source, profile, HERE / "templates", revision=args.revision,
                               requirement=args.requirement, run_id=args.run, events=args.events, shards=args.shards)
        document = json.dumps(plan, indent=2)
        files["review.html"] = render_plan(plan).encode()
        files["plan.json"] = (document + "\n").encode()
        args.out.mkdir(parents=True, exist_ok=False)
        for name, data in files.items():
            with (args.out / name).open("xb") as file:
                file.write(data)
    except (ValueError, KeyError, TypeError, ImportError, OSError, SyntaxError, BadZipFile, ET.ParseError) as exc:
        parser.error(str(exc))
    if args.json:
        print(document)
    else:
        print(f"{plan['project']} @ {plan['revision']}")
        for check in plan["checks"]:
            print(f"{check['action']:14} {check['id']:24} {check.get('collector', check['state'])}")
            for issue in check["issues"]:
                print(f"  {issue}")
        print(f"Review  {args.out / 'review.html'}")


if __name__ == "__main__":
    main()
