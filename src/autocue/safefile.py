"""
Writing a file so that a power cut cannot lose it.

Opening a file to write empties it first: a cut at that moment leaves
nothing. Here the new text goes to "<name>.part" beside it, is pushed to
the drive, and only then takes the old file's place in one step. Whenever
the power goes, the file is either the old one or the new one, whole.
"""

from __future__ import annotations

import contextlib
import os
from pathlib import Path

PART = ".part"


def write_safely(path: Path | str, text: str, encoding: str = "utf-8", newline: str | None = None) -> None:
    """Replace a file's contents in one step (raises OSError as open would)."""
    path = Path(path)
    part = path.with_name(path.name + PART)
    with open(part, "w", encoding=encoding, newline=newline) as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(part, path)


def clear_parts(folder: Path | str, patterns: tuple[str, ...]) -> int:
    """Remove what a cut-off write left behind (the file it was replacing is whole). How many went."""
    gone = 0
    for pattern in patterns:
        with contextlib.suppress(OSError):
            for part in Path(folder).glob(pattern + PART):
                with contextlib.suppress(OSError):
                    part.unlink()
                    gone += 1
    return gone
