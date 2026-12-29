"""
Writing a file so that a power cut cannot lose it.

Opening a file to write empties it first: a cut at that moment leaves
nothing. Here the new text goes to "<name>.part" beside it, is pushed to
the drive, and only then takes the old file's place in one step. Whenever
the power goes, the file is either the old one or the new one, whole.

A file that other programs of the suite write too is also locked while it
is read, changed and written (see locked), or one's change undoes another's.
"""

from __future__ import annotations

import contextlib
import os
import sys
import threading
import time
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

PART = ".part"
LOCK = ".lock"
LOCK_TURN = 0.06      # seconds a program leaves a lock alone after letting it go: longer than the others wait between two tries
_last_let_go: dict[Path, float] = {}


def _take(fd: int) -> None:
    """Take the lock now, or raise OSError. Every app of the suite must do it this way: flock and lockf don't see each other."""
    if sys.platform == "win32":
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)      # the first byte, which need not be there
    else:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _let_go(fd: int) -> None:
    if sys.platform == "win32":
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        fcntl.flock(fd, fcntl.LOCK_UN)


@contextlib.contextmanager
def locked(path: Path | str, wait: float = 5.0) -> Iterator[None]:
    """
    Hold a file that the suite's apps share, from reading it to having
    written it. The lock is on "<name>.lock" beside it, since the file
    itself is replaced, and that one is never deleted: another app may be
    waiting on it. The system lets go if this program dies. Raises
    TimeoutError (an OSError) if another still has it after `wait` seconds.
    Not to be taken twice for one file: the second would wait for the first.
    """
    path = Path(path)
    # Saving again and again on a slow disk, it would take the lock straight back each time and the others never got it
    time.sleep(max(0.0, _last_let_go.get(path, 0.0) + LOCK_TURN - time.monotonic()))
    fd = os.open(path.with_name(path.name + LOCK), os.O_RDWR | os.O_CREAT, 0o666)
    try:
        until = time.monotonic() + wait
        while True:
            try:
                _take(fd)
                break
            except (BlockingIOError, PermissionError):          # another has it: flock says the first, Windows the second
                if time.monotonic() >= until:
                    raise TimeoutError(f"another program is using {path.name}") from None
                time.sleep(0.02)
        try:
            yield
        finally:
            _let_go(fd)
            _last_let_go[path] = time.monotonic()
    finally:
        os.close(fd)


def write_safely(path: Path | str, text: str, encoding: str = "utf-8", newline: str | None = None, private: bool = False) -> None:
    """Replace a file's contents in one step (raises OSError as open would). ``private``: for its owner's eyes only."""
    path = Path(path)
    # A name of its own: two saves of one file at once took each other's (22 Dec 2026), and one was lost
    part = path.with_name(f"{path.name}.{threading.get_ident()}{PART}")
    with open(part, "w", encoding=encoding, newline=newline) as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    if private:
        with contextlib.suppress(OSError):
            os.chmod(part, 0o600)
    os.replace(part, path)


def clear_parts(folder: Path | str, patterns: tuple[str, ...]) -> int:
    """Remove what a cut-off write left behind (the file it was replacing is whole). How many went."""
    gone = 0
    for pattern in patterns:
        with contextlib.suppress(OSError):
            for part in Path(folder).glob(pattern + "*" + PART):
                with contextlib.suppress(OSError):
                    part.unlink()
                    gone += 1
    return gone


def free_stamp(folder: Path, at: float) -> str:
    """
    A name for a recording that began at `at` which no other has had: the
    clock can go back (the Pi has none of its own), and a second recording
    of the same name took the first one's place. A second later, then.
    """
    while True:
        stamp = datetime.fromtimestamp(at).strftime("%Y-%m-%d_%H-%M-%S")
        if not any((folder / name).exists() for name in (
                f"session_{stamp}.json", f"lines_{stamp}.jsonl", f"cutlist_{stamp}.csv", f"audio_{stamp}", f"footage_{stamp}")) \
                and not any(any((folder / "sessions").glob(f"{depth}/session_{stamp}.json")) for depth in ("*", "*/*", "*/*/*")) \
                and not any(any((folder / "Projects").glob(f"*/*/{depth}/session_{stamp}.json")) for depth in ("*", "*/*", "*/*/*", "*/*/*/*")):       # a part's folder can be in Recordings
            return stamp
        at += 1


def free_path(path: Path) -> Path:
    """This file, or the same name with a number where there is one already: nothing is ever written over."""
    n, found = 2, path
    while found.exists():
        found, n = path.with_name(f"{path.stem}_{n}{path.suffix}"), n + 1
    return found
