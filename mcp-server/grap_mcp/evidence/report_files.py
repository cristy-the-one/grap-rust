"""Publish a complete report and its optional native graph together."""

import time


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
