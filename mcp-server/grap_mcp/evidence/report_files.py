"""Publish a complete report and its optional native graph together."""

from contextlib import contextmanager
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time


def print_review(summary, folder):
    """Keep redirected legacy consoles from turning a completed export into an error."""
    message = f"{summary}\nReview  {folder / 'review.html'}"
    if encoding := getattr(sys.stdout, "encoding", None):
        message = message.encode(encoding, errors="backslashreplace").decode(encoding)
    print(message)


def publish(folder, dest):
    # Newly created graph files can briefly block a directory rename on Windows.
    for delay in (0.02, 0.05, 0.1, 0.2):
        try:
            folder.rename(dest)
            return
        except PermissionError as exc:
            if getattr(exc, "winerror", None) not in (5, 32) or dest.exists():
                raise
            time.sleep(delay)
    folder.rename(dest)


@contextmanager
def snapshot(dest):
    """Keep partially written exports private until every artifact succeeds."""
    if dest.exists():
        raise ValueError("choose a fresh output directory")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=dest.parent) as temp:
        folder = Path(temp) / "result"
        folder.mkdir()
        yield folder
        publish(folder, dest)


def check(folder, artifacts, optional=()):
    missing = set(optional)
    for name, value in artifacts:
        missing.discard(name)
        with (folder / name).open("rb") as stream:
            if stream.read(len(value) + 1) != value:
                raise ValueError(f"{name} differs from replay")
    for name in sorted(missing):
        if (folder / name).exists():
            raise ValueError(f"unexpected {name}")
