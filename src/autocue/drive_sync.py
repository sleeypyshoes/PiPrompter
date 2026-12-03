"""
Keep the scripts folder in step with a Google Drive folder.

Every few seconds ``rclone sync`` copies the Drive folder into the local
scripts folder, exporting Google Docs as Markdown. After each run the
folder is compared with how it looked before, and the callback is told
which scripts changed and whether the list of scripts changed, so the
server can update the prompter live.

rclone does the Google side (sign-in, Docs export, only fetching what
changed), which keeps this module small and free of Google libraries.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
from collections.abc import Awaitable, Callable
from pathlib import Path

logger = logging.getLogger(__name__)

# relative path (posix) -> (mtime_ns, size)
Snapshot = dict[str, tuple[int, int]]
OnChange = Callable[[set[str], bool], Awaitable[None]]


def snapshot(folder: Path) -> Snapshot:
    """Record every Markdown script in a folder with its mtime and size."""
    result: Snapshot = {}
    if not folder.exists():
        return result
    for f in folder.rglob("*.md"):
        try:
            st = f.stat()
        except OSError:
            continue
        result[f.relative_to(folder).as_posix()] = (st.st_mtime_ns, st.st_size)
    return result


def diff(before: Snapshot, after: Snapshot) -> tuple[set[str], bool]:
    """
    Compare two snapshots.

    Returns the scripts whose content may have changed (present in both,
    with a different mtime or size) and whether scripts were added or
    removed.
    """
    changed = {p for p in before.keys() & after.keys() if before[p] != after[p]}
    listing_changed = before.keys() != after.keys()
    return changed, listing_changed


def rclone_command(rclone: str, remote: str, dest: Path) -> list[str]:
    """The rclone command line for one sync."""
    return [
        rclone, "sync", remote, str(dest),
        # Google Docs arrive as Markdown, which the script parser reads.
        "--drive-export-formats", "md",
        # Only scripts: ignore anything else people drop in the folder.
        # Filters see Docs by their exported name, so Docs match too.
        "--include", "*.md",
        # Never wipe the whole folder because of a Drive hiccup.
        "--max-delete", "20",
        "--retries", "1",
        "--low-level-retries", "2",
        "--contimeout", "10s",
        "--timeout", "30s",
    ]


class DriveSync:
    """Background loop that mirrors a Drive folder into a local folder."""

    def __init__(
        self,
        remote: str,
        dest: Path,
        on_change: OnChange,
        interval: float = 5.0,
        rclone: str = "rclone",
    ) -> None:
        self.remote = remote
        self.dest = dest
        self.on_change = on_change
        self.interval = max(1.0, interval)
        self.rclone = rclone
        self.last_error: str | None = None
        self._task: asyncio.Task[None] | None = None

    def find_rclone(self) -> str | None:
        """Full path of the rclone binary, or None if it is not installed."""
        found = shutil.which(self.rclone)
        if found:
            return found
        local = Path.home() / ".local" / "bin" / "rclone"
        return str(local) if local.exists() else None

    async def sync_once(self, rclone_path: str) -> bool:
        """Run one sync and report changes. Returns True on success."""
        self.dest.mkdir(parents=True, exist_ok=True)
        before = snapshot(self.dest)
        proc = await asyncio.create_subprocess_exec(
            *rclone_command(rclone_path, self.remote, self.dest),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        _, err = await proc.communicate()
        after = snapshot(self.dest)
        # Report whatever did arrive, even if rclone then failed part-way.
        changed, listing_changed = diff(before, after)
        if changed or listing_changed:
            await self.on_change(changed, listing_changed)

        if proc.returncode != 0:
            message = err.decode(errors="replace").strip().splitlines()
            error = message[-1] if message else f"rclone exited {proc.returncode}"
            if error != self.last_error:  # log once, not every few seconds
                logger.warning("Drive sync failed: %s", error)
            self.last_error = error
            return False
        if self.last_error is not None:
            logger.info("Drive sync working again")
        self.last_error = None
        return True

    async def run(self) -> None:
        """Sync forever. Backs off to a minute while syncs keep failing."""
        rclone_path = self.find_rclone()
        if rclone_path is None:
            logger.warning("Drive sync off: rclone is not installed")
            return
        logger.info("Drive sync: %s -> %s every %.0fs", self.remote, self.dest, self.interval)
        failures = 0
        while True:
            try:
                ok = await self.sync_once(rclone_path)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Drive sync error")
                ok = False
            failures = 0 if ok else failures + 1
            delay = self.interval if failures == 0 else min(60.0, self.interval * 2 ** failures)
            await asyncio.sleep(delay)

    def start(self) -> None:
        """Start the loop as a background task."""
        if self._task is None:
            self._task = asyncio.create_task(self.run())

    async def stop(self) -> None:
        """Stop the loop."""
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
