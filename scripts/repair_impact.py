#!/usr/bin/env python3
"""Propose focused Rust tests for lost impact detections. Recommend only verified repairs."""

import argparse
import json
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "mcp-server"))

import pygrap  # noqa: E402
from grap_mcp.evidence.cargo_project import CargoProject  # noqa: E402
from grap_mcp.evidence.impact_archive import read_campaign  # noqa: E402
from grap_mcp.evidence.impact_campaign import save  # noqa: E402
from grap_mcp.evidence.impact_repair import repair  # noqa: E402
from grap_mcp.evidence.repair_review import render_repair  # noqa: E402


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path, help="current Cargo checkout")
    parser.add_argument("--profile", required=True, type=Path, help="profile used for the current run")
    parser.add_argument("--baseline", required=True, type=Path, help="saved reference impact directory")
    parser.add_argument("--current", required=True, type=Path, help="saved current impact directory")
    parser.add_argument("--baseline-sha256", help="pin the baseline report.json")
    parser.add_argument("--current-sha256", help="pin the current report.json")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--reference", type=Path, help="trusted checkout containing the baseline tests")
    source.add_argument("--ref", help="trusted Git revision containing the baseline tests")
    parser.add_argument("--out", required=True, type=Path, help="new directory for the candidate and evidence")
    parser.add_argument("--timeout", type=float, default=10, help="seconds per test execution")
    parser.add_argument("--run", action="store_true", help="build and run trusted current and reference test code")
    parser.add_argument("--json", action="store_true", help="print the complete repair report")
    args = parser.parse_args(argv)
    if not 0 < args.timeout < float("inf"):
        parser.error("timeout must be positive and finite")
    try:
        project = CargoProject(args.project)
        baseline = read_campaign(args.baseline, args.baseline_sha256)
        current = read_campaign(args.current, args.current_sha256)
        template = (HERE / "templates" / "impact_runtime.rs").read_text("utf-8") if args.run else None
        args.out.mkdir(parents=True, exist_ok=False)
        result = repair(project, args.profile, baseline, current, args.out, reference=args.reference,
                        ref=args.ref, template=template, timeout=args.timeout)
        save(args.out / "repair.json", result)
        with (args.out / "review.html").open("x", encoding="utf-8", newline="") as file:
            file.write(render_repair(result))
    except (OSError, ValueError, ImportError, TypeError, KeyError, subprocess.TimeoutExpired, pygrap.GraphError) as exc:
        parser.error(str(exc))
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(result["state"].upper(), result["message"])
        for candidate in result["candidates"]:
            print(f'  {candidate["kind"]}  {candidate["test"]}')
        for skipped in result["skipped"]:
            print(f'  Skipped {skipped["test"]}  {skipped["reason"]}')
        if result["state"] == "verified":
            print(f'{len(result["recovered"])} lost detections recovered.')
            if "patch_sha256" in result:
                print(f'Test patch  {args.out / "verified.patch"}')
            print(f'Profile  {args.out / "verified-profile.json"}')
        print(f'Review  {args.out / "review.html"}')
    return result["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())
