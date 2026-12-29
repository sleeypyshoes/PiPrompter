"""
Camera marks in the script: "[camera: Wide]" cuts multicam's live picture
to that camera when the reader gets to the words after it.

Only while multicam's Auto chooses the camera: it goes on by itself after
the marked shot. Whether a mark is followed is multicam's to say (it isn't
when a person has just chosen a camera, or that camera has no picture).
"[lights: Thunderstorm]" and "[flash]" do the same for the lights in
multicam (LightMarks), whether or not its Auto is on. When the read is over,
or is stopped part way, the lights go back to how they were before its first mark.
The marks themselves are found by script_parser.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import TYPE_CHECKING, Any

from . import multicam_link

if TYPE_CHECKING:
    from .script_parser import LightMark
    from .server import WebServer

logger = logging.getLogger(__name__)

AUTO = "auto"
NEAR = 3        # words: put somewhere this soon after a mark, the reader is still at it
FAR = 40        # words on at once is a jump, not reading
MOST_BEFORE = 100       # marks that multicam takes at once
CAMERAS_STOP = 20.0     # seconds the lights wait for the cameras to have stopped, before they go back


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
        self.lights = LightMarks(server)

    def begin(self, word: int) -> None:
        """A read starts here."""
        self._last = None
        self.lights.begin()
        self.reached(word)

    def end(self, after: asyncio.Future[Any] | None = None) -> None:
        """The read is over, or was stopped. ``after``: the cameras being stopped, which the lights wait for."""
        self._last = None
        self.lights.end(after)

    def reached(self, word: int) -> None:
        """The next word to read. Cuts for the mark that was just come to, if there is one."""
        server, last = self.server, self._last
        self._last = word
        self.lights.reached(word)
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


class LightMarks:
    """
    The lights as the script has them at each place. A look, or a colour or an animation, belongs to all the words after its mark, so reading a line again
    from further up, or starting in the middle, brings back the look of that place. A flash is only for its own word.
    """

    def __init__(self, server: WebServer) -> None:
        self.server = server
        self._last: int | None = None
        self._look: LightMark | None = None         # the mark whose look is on
        self._flashed: int | None = None            # the flash the reader is still near
        self._telling: set[asyncio.Task[Any]] = set()
        self._read = ""                             # a name for the read that is on, once one of its marks changed the lights
        self._ending: asyncio.Task[Any] | None = None

    def begin(self) -> None:
        """A read is about to start. One that was never stopped goes on: what to go back to is from before its first mark."""
        self._last = self._look = self._flashed = None

    def end(self, after: asyncio.Future[Any] | None = None) -> None:
        """
        The read is over, or was stopped part way: the lights go back to how they were before its first mark, once the cameras
        have stopped, so that the change isn't in the footage. A read without a mark that was done leaves them alone.
        """
        read, self._read = self._read, ""
        self._last = self._look = self._flashed = None
        if read:
            before = self._ending
            self._ending = asyncio.ensure_future(self._back(read, after, [*self._telling, *([before] if before else [])]))

    def reached(self, word: int) -> None:
        """The next word to read."""
        server = self.server
        marks = server.parsed_script.light_marks if server.parsed_script else []
        if not marks or not server.is_prompting or server.is_paused or server.free.on:
            return
        last, self._last = self._last, word
        look = next((m for m in reversed(marks) if m.look and m.at <= word), None)
        # The place can hop a few words back and on again while a line is heard: that is still the same place
        hopped = last is not None and last - NEAR <= word < last
        if look != self._look and not hopped:
            self._look = look
            if look is not None:        # come to by reading, it takes its time; anywhere else it should be on already
                here = word - NEAR <= look.at
                cue: dict[str, Any] = {"look": look.look, "seconds": look.seconds if here else 0.0}
                earlier = [m.look for m in marks if m.look and m.at <= look.at and m is not look]
                if earlier and not (here and last is not None and last <= word <= last + FAR):
                    cue["before"] = earlier[-MOST_BEFORE:]      # a colour on one light stands on the look that was on
                self._read = self._read or uuid.uuid4().hex
                self._tell(**cue, read=self._read)
        if self._flashed is not None and word < self._flashed - NEAR:
            self._flashed = None
        reading = last is not None and last <= word <= last + FAR
        flash = next((m.at for m in reversed(marks) if not m.look and (last < m.at <= word if reading else m.at == word)), None)
        if flash is not None and flash != self._flashed:
            self._flashed = flash
            self._tell(flash=True)

    def _tell(self, **cue: Any) -> None:
        task = asyncio.ensure_future(self._cue(cue, self._ending))
        self._telling.add(task)
        task.add_done_callback(self._telling.discard)

    async def _cue(self, cue: dict[str, Any], ending: asyncio.Task[Any] | None = None) -> None:
        if ending is not None and not ending.done():
            await asyncio.wait([ending])        # the read before this one puts the lights back first, or this would be undone
        problem = await multicam_link.light_cue(self.server.multicam_url, **cue)
        if problem:
            logger.warning("light mark %r: %s", cue.get("look") or "flash", problem)

    async def _back(self, read: str, after: asyncio.Future[Any] | None, told: list[asyncio.Future[Any]]) -> None:
        waits = [*told, *([after] if after is not None else [])]
        if waits:
            await asyncio.wait(waits, timeout=CAMERAS_STOP)     # its last mark is done first, and never overtaken
        problem = await multicam_link.lights_back(self.server.multicam_url, read)
        if problem:
            logger.warning("lights back after the read: %s", problem)
