#!/usr/bin/env python3
"""Check a controller certificate against a package, profile, laws and the adjacent Rust artifacts."""

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp-server"))

from grap_mcp.evidence.cargo_project import CargoProject  # noqa: E402
from grap_mcp.evidence.state_certificate import check_file  # noqa: E402


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path, help="original Cargo checkout")
    parser.add_argument("--profile", type=Path, required=True, help="original requirement links")
    parser.add_argument("--laws", type=Path, required=True, help="original law definitions")
    parser.add_argument("--certificate", type=Path, required=True, help="certificate.json beside implementation and patch")
    parser.add_argument("--json", action="store_true", help="print counts per law as JSON")
    args = parser.parse_args(argv)
    try:
        details = {}
        stats = check_file(CargoProject(args.project), args.profile, args.laws, args.certificate, details=details)
    except (OSError, ValueError, TypeError, KeyError, RecursionError) as exc:
        print(f"Certificate rejected. {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(stats, indent=2))
    else:
        print("Certificate valid for the generated controller on every legal history within the u64 clock.")
        if details:
            scope = "exact inter-event delays" if details["exact_delays"] else "the certified delay bands"
            print(f'  {details["states"]} controller states. {details["pairs"]} distinguishing pairs '
                  f'require at least {details["minimum"]} states for {scope}.')
        for key, counts in stats.items():
            print(f'  {key}  {counts["states"]} states  {counts["checks"]} checks  '
                  f'{counts["overflow"]} clock overflows excluded')
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
