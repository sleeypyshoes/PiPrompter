"""
The sync stage of the job queue: AnySync, with no window, lines up every
camera and recorder of a shoot folder and puts its own timelines beside
the edit. AnySync is an app of its own: it is found by what it says it
can do (the suite's apps folder), and where there is none the stage has
nothing to do. It reads the clips and changes none of them.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import suite
from .conform.apart import held_while, signalled
from .pipeline import Pipeline, Skip, low_priority

logger = logging.getLogger(__name__)

ABILITY = "shoot.sync"
CUTS = 2                        # the ABILITY from which it cuts between the cameras too (AnySync 0.22.0); older ones only sync
DEFAULTS: dict[str, Any] = {
    "on": True,                 # sync each shoot after its edit, where AnySync is installed
    "cut": True,                # and have it cut its multicam timelines, in the pauses or as the live mix was. ("auto_cut" was saved as off while it was hidden)
}
SYNC_SHARE = 0.8                # of the work, how much is the listening; the rest is writing timelines


def installed(least: int = 1) -> list[str] | None:
    """How to start whatever app here can sync a shoot folder, with at least this much of the ability (None if none can)."""
    try:
        files = sorted((suite.shared_folder() / "apps").glob("*.json"))
    except OSError:
        return None
    for path in files:
        about = suite.read(path)
        able, launch = about.get("provides"), about.get("launch")
        if about.get("id") == suite.APP or not isinstance(able, dict) or not _amount(able.get(ABILITY)) >= least:
            continue
        if isinstance(launch, list) and launch and all(isinstance(p, str) for p in launch) and Path(launch[0]).is_file():
            return launch
    return None


def _amount(said: Any) -> int:
    return int(said) if isinstance(said, (int, float)) else int(bool(said))


class Syncing:
    """
    Args:
        pipeline: the job queue (this registers itself as its sync worker)
        shoot: gives a recording's shoot folder, by its stamp (None if it has none)
        clips: gives the folder its clips are in
        sound: puts the prompter's sound in the shoot folder if the edit didn't, given the job and that folder (on a thread)
        find: how to start the app that syncs (None if there is none)
    """

    def __init__(self, pipeline: Pipeline, shoot: Callable[[str], Path | None], clips: Callable[[str], Path],
                 sound: Callable[[dict[str, Any], Path], None] | None = None,
                 find: Callable[[], list[str] | None] = installed) -> None:
        self.pipeline, self.shoot, self.clips, self.sound, self.find = pipeline, shoot, clips, sound, find
        self._found: tuple[float, list[str] | None] | None = None
        self._cuts = False
        self.settings = dict(DEFAULTS)
        self.sound_only: Callable[[str], bool] = lambda stamp: False
        self.quiet = 3600.0             # seconds with nothing said by it before it is taken for stuck (time spent paused is not counted)
        self.grace = 15.0               # seconds it is given to stop by itself
        pipeline.register("sync", self.work)
        pipeline.absent = lambda stage: stage == "sync" and self.there() is None
        self.configure(None)

    def configure(self, settings: dict[str, Any] | None) -> None:
        self.settings = {**DEFAULTS, **{k: bool(v) for k, v in (settings or {}).items() if k in DEFAULTS}}
        (self.pipeline.auto.add if self.settings["on"] else self.pipeline.auto.discard)("sync")

    def state(self) -> dict[str, Any]:
        return {**self.settings, "installed": self.there() is not None, "cuts": self.there() is not None and self._cuts}

    def there(self) -> list[str] | None:
        """How to start it, as last looked up: the screens ask several times a second."""
        now = time.monotonic()
        if self._found is None or now - self._found[0] > 10.0:
            self._found = now, self.find()
            self._cuts = self.can_cut(self._found[1])
        return self._found[1]

    @staticmethod
    def can_cut(launch: list[str] | None) -> bool:
        """Whether that AnySync cuts between the cameras, and doesn't only sync them."""
        return launch is not None and installed(CUTS) == launch

    async def work(self, job: dict[str, Any], queue: Pipeline) -> str:
        from .conform.cameras import layout
        from .conform.media import VIDEO
        stamp = job["stamp"]
        if self.sound_only(stamp):
            raise Skip("Sound only: no cameras to sync")
        launch = self.find()
        if launch is None:
            raise Skip("AnySync is not on this machine")
        root, clips = self.shoot(stamp), self.clips(stamp)
        filed = [f for f in await asyncio.to_thread(layout, clips) if not f.proxy and f.path.suffix.lower() in VIDEO] if clips.is_dir() else []
        if root is None or not filed:
            raise Skip("No footage to sync")
        if root not in clips.parents:
            raise Skip("Its clips are not in its shoot folder: they were brought in before there was one")
        if self.sound is not None:
            await asyncio.to_thread(self.sound, job, root)
        result, notes = await self._run([*launch, "--sync", str(root), *(["--auto-cut"] if self.settings["cut"] and self.can_cut(launch) else [])], job, queue)
        if result == "stopped":
            for note in notes[:-1]:
                queue.note(job, "sync", note)
            raise RuntimeError(f"AnySync: {notes[-1] if notes else 'it stopped without saying why'}")
        for note in notes:
            queue.note(job, "sync", f"AnySync: {note}")
        return "Every camera and recorder synced" if result == "ready" else "Synced, with something to check"

    async def _run(self, command: list[str], job: dict[str, Any], queue: Pipeline) -> tuple[str, list[str]]:
        """Run it to its end: (ready, check or stopped; its notes). It is held still while the prompter or a camera runs."""
        child = await asyncio.create_subprocess_exec(
            *command, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, limit=1 << 22,
            **({} if sys.platform.startswith("win") else {"preexec_fn": low_priority, "start_new_session": True}))
        assert child.stdout is not None and child.stderr is not None
        grumbles = asyncio.ensure_future(child.stderr.read())
        holder = asyncio.ensure_future(held_while(child, queue.busy, queue.poll))
        ended: dict[str, Any] = {}
        spoke = time.monotonic()
        reading: asyncio.Future[bytes] | None = None
        try:
            while True:
                reading = reading or asyncio.ensure_future(child.stdout.readline())
                done, _ = await asyncio.wait({reading}, timeout=min(5.0, self.quiet))
                now = time.monotonic()
                if queue.busy():
                    spoke = now
                if not done:
                    if now - spoke >= self.quiet:
                        raise RuntimeError("AnySync stopped answering, so it was stopped")
                    continue
                line, reading, spoke = reading.result(), None, now
                if not line:
                    break
                try:
                    told = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(told, dict):
                    continue
                if told.get("result"):
                    ended = told
                elif isinstance(told.get("progress"), (int, float)):
                    whole = told["progress"] * SYNC_SHARE if told.get("step") != "conform" else SYNC_SHARE + told["progress"] * (1 - SYNC_SHARE)
                    paused = told.get("paused")
                    if paused:
                        spoke = now
                    queue.report(job, "sync", whole, f"Waiting for {paused}" if paused else
                                 "Lining up the cameras" if told.get("step") != "conform" else "Writing its timelines")
            await child.wait()
        finally:
            holder.cancel()
            if reading is not None:
                reading.cancel()
            if child.returncode is None:
                await self._stop(child)
            if not grumbles.done():
                grumbles.cancel()
        notes = [str(n) for n in ended.get("notes") or [] if str(n).strip()] if isinstance(ended.get("notes"), list) else []
        if ended.get("result") in ("ready", "check", "stopped"):
            return str(ended["result"]), notes
        with contextlib.suppress(asyncio.CancelledError, Exception):
            last = (await grumbles).decode("utf-8", "replace").strip().splitlines()
            logger.error("AnySync ended with code %s: %s", child.returncode, " / ".join(last[-5:]))
        return "stopped", [*notes, f"it ended without finishing (code {child.returncode})"]

    async def _stop(self, child: Any) -> None:
        """Stop it as it asks to be stopped, so that what it has done is kept; by force if it doesn't."""
        if os.name != "posix":
            signalled(child, "SIGKILL")     # and what it has started
        else:
            signalled(child, "SIGCONT")
            signalled(child, "SIGTERM")
        try:
            await asyncio.wait_for(asyncio.shield(child.wait()), self.grace)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            signalled(child, "SIGKILL")
            raise
