"""Publish a complete report and its optional native graph together."""

import sys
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
