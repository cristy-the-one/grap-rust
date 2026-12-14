#!/usr/bin/env python3
"""Add pinned public Kyron sources to a fresh analysis ZIP, retaining every raw byte."""

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
from urllib.request import urlopen
from zipfile import ZIP_DEFLATED, ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp-server"))

from grap_mcp.evidence.bundle import Bundle  # noqa: E402


def expand(archive: Path, output: Path, checkout: Path | None = None):
    pins = json.loads(Path(__file__).with_name("kyron-sources.json").read_text("utf-8"))
    revision = pins["revision"]
    bundle = Bundle.load(archive)
    existing = {a.path: a for a in bundle.select("kyron", revision)}
    base = f"https://github.com/eclipse-score/kyron/blob/{revision}/"
    additions = []
    for path, digest in pins["files"].items():
        if path in existing:
            if existing[path].sha256 != digest:
                raise ValueError(f"source differs from pin for {path}")
            continue
        if checkout:
            data = (checkout / path).read_bytes()
        else:
            url = f"https://raw.githubusercontent.com/eclipse-score/kyron/{revision}/{path}"
            with urlopen(url, timeout=30) as response:
                data = response.read(4 * 1024**2)
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f"source differs from pin for {path}")
        kind = "test_definition" if path.endswith(".py") else "implementation_source"
        additions.append((dict(project="kyron", revision=revision, kind=kind,
                               path=f"raw/kyron/{revision}/{path}", url=base + path,
                               retrieved_utc=datetime.now(timezone.utc).isoformat(),
                               sha256=digest, license_url=base + "LICENSE", run_id=None), data))

    # Only the manifest and raw inputs go to the analysis copy. Generated
    # indices from the original would no longer describe all available sources.
    with ZipFile(archive) as source, ZipFile(output, "x", ZIP_DEFLATED) as out:
        manifest = next(n for n in source.namelist() if n.split("/")[-1] == "manifest.jsonl")
        rows = source.read(manifest).rstrip() + b"\n"
        for a in bundle.artifacts:
            out.writestr(f"raw/{a.project}/{a.revision}/{a.path}", a.data)
        for row, data in additions:
            out.writestr(row["path"], data)
            rows += json.dumps(row).encode() + b"\n"
        out.writestr("manifest.jsonl", rows)
    return len(additions)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("output", type=Path, help="new ZIP path")
    parser.add_argument("--checkout", type=Path, help="use local source files instead of downloading")
    args = parser.parse_args()
    try:
        count = expand(args.archive, args.output, args.checkout)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(f"Added {count} sources to {args.output}")
