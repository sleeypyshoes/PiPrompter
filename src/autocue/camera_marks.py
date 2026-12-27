"""
Camera marks in the script: "[camera: Wide]" cuts multicam's live picture
to that camera when the reader gets to the words after it.

Only while multicam's Auto chooses the camera: it goes on by itself after
the marked shot. Whether a mark is followed is multicam's to say (it isn't
when a person has just chosen a camera, or that camera has no picture).
The marks themselves are found by script_parser.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .server import WebServer

logger = logging.getLogger(__name__)

AUTO = "auto"
NEAR = 3        # words: put somewhere this soon after a mark, the reader is still at it
FAR = 40        # words on at once is a jump, not reading


def camera_for(name: str, cameras: list[dict[str, Any]]) -> str | None:
    """The id of the camera a mark names: by its name in multicam, or its number there. AUTO for Auto. None: there is none."""
    said = " ".join(name.split()).casefold()
    there = [c for c in cameras if c.get("enabled") is not False and c.get("id")]
    for c in there:
        if " ".join(str(c.get("name") or "").split()).casefold() == said:
            return str(c["id"])
    if said == AUTO:
        return AUTO
    return str(there[int(said) - 1]["id"]) if said.isdecimal() and 1 <= int(said) <= len(there) else None


class CameraMarks:
    def __init__(self, server: WebServer) -> None:
        self.server = server
        self._last: int | None = None
        self._telling: set[asyncio.Task[Any]] = set()

    def begin(self, word: int) -> None:
        """A read starts here."""
        self._last = None
        self.reached(word)

    def reached(self, word: int) -> None:
        """The next word to read. Cuts for the mark that was just come to, if there is one."""
        server, last = self.server, self._last
        self._last = word
        marks = server.parsed_script.camera_marks if server.parsed_script else []
        if not marks or not server.is_prompting or server.is_paused or server.free.on:
            return
        reading = last is not None and last <= word <= last + FAR
        come_to = [name for at, name in marks if (last < at <= word if reading else word - NEAR <= at <= word)]
        if come_to:
            self._cut(come_to[-1])

    def _cut(self, name: str) -> None:
        recorder = self.server.recorder
        multicam = next((p for p in getattr(recorder, "parts", [recorder]) if hasattr(p, "script_camera")), None)
        if multicam is None or not multicam.auto():
            return
        camera = camera_for(name, multicam.cameras)
        if camera is None:
            logger.warning("camera mark: multicam has no camera called %r", name)
            return
        task = asyncio.ensure_future(multicam.script_camera(None if camera == AUTO else camera))
        self._telling.add(task)
        task.add_done_callback(self._telling.discard)
