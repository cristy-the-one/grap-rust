"""Read the evidence ZIP as data only. No extraction, network or bundled tools."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from zipfile import ZipFile


@dataclass(frozen=True)
class Artifact:
    project: str
    revision: str
    kind: str
    path: str  # relative to raw/<project>/<revision>/
    sha256: str
    url: str | None
    run_id: int | None
    data: bytes

    def text(self) -> str:
        return self.data.decode("utf-8-sig")

    def cite(self, **locator) -> dict:
        return dict(path=self.path, sha256=self.sha256, url=self.url, **locator)


@dataclass
class Bundle:
    artifacts: list[Artifact]
    references_only: list[dict]

    @classmethod
    def load(cls, archive: Path) -> Bundle:
        files = []
        references = []
        with ZipFile(archive) as z:
            names = set(z.namelist())
            if len(names) != len(z.infolist()):
                raise ValueError("duplicate ZIP member")
            if sum(i.file_size for i in z.infolist()) > 256 * 1024**2:
                raise ValueError("evidence archive exceeds 256 MiB uncompressed")
            manifests = [n for n in names if n.split("/")[-1] == "manifest.jsonl"]
            if len(manifests) != 1:
                raise ValueError("expected exactly one manifest.jsonl")
            root = manifests[0].removesuffix("manifest.jsonl")
            raw = {n for n in names if n.startswith(root + "raw/") and not n.endswith("/")}
            for line in z.read(manifests[0]).splitlines():
                row = json.loads(line)
                path = row["path"]
                if path is None and row["sha256"] is None:
                    references.append(row)
                    continue
                prefix = f"raw/{row['project']}/{row['revision']}/"
                if (not path or not path.startswith(prefix) or "\\" in path
                        or any(p in {"", ".", ".."} for p in path.split("/"))
                        or root + path not in raw):
                    raise ValueError(f"missing, duplicate or mis-scoped artifact {path}")
                raw.remove(root + path)
                data = z.read(root + path)
                digest = hashlib.sha256(data).hexdigest()
                if digest != row["sha256"]:
                    raise ValueError(f"SHA-256 mismatch for {path}")
                files.append(Artifact(row["project"], row["revision"], row["kind"],
                                      path[len(prefix):], digest, row.get("url"),
                                      row.get("run_id"), data))
            if raw:
                raise ValueError(f"unlisted raw artifact {min(raw)}")
        return cls(files, references)

    def select(self, project: str, revision: str) -> list[Artifact]:
        files = [a for a in self.artifacts if a.project == project and a.revision.startswith(revision)]
        if len({a.revision for a in files}) != 1:
            raise ValueError(f"expected one revision for {project} matching {revision!r}")
        return files
