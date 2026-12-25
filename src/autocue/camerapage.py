"""
The Cameras page: what each camera sees and has left, and what can be done
with them before a read (chosen on
2026-12-22).

One page for the prompter and the remote. What it shows is `state()`, and
every button on it is a `do()`. The pictures are stills, asked of multicam
only while a page is open, and never during a read, a recording or a test:
those need the Pi, and the radio, for themselves.
"""

from __future__ import annotations

import asyncio
import re
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .cameratest import CameraTest, Tests, listed, room
from .multicam_link import picture
from .soundpage import Refused
from .ups import clock_sure

if TYPE_CHECKING:
    from .server import WebServer

KEEP = 2.0          # seconds a still is good for: two screens open ask multicam once
FROZEN = 5.0        # a picture older than this is said to be


class CamerasPage:
    def __init__(self, server: WebServer, folder: Path) -> None:
        self.server = server
        self.tests = Tests(folder)
        self.test = CameraTest(self.tests, lambda: server.recorder, self.changed, self._warn)
        self.test.sends = self.sends
        self.picture = picture
        self._stills: dict[str, tuple[float, tuple[bytes, float | None, bool] | None]] = {}
        self._asking: dict[str, asyncio.Lock] = {}

    async def _warn(self, message: str) -> None:
        await self.server.broadcast({"type": "recorder_warning", "message": message})

    async def changed(self) -> None:
        await self.server.broadcast({"type": "cameras_page", **self.state()})

    async def cameras_changed(self) -> None:
        """What multicam says of the cameras has changed."""
        self.test.saw()
        await self.changed()

    # ------------------------------------------------------------- as it stands

    def _multicam(self) -> Any:
        """The link to multicam, or None where the cameras are run another way or not at all."""
        rec = self.server.recorder
        return rec if rec.name == "multicam" else None

    def sends(self, camera: dict[str, Any]) -> bool:
        """Whether a camera sends its clips over Wi-Fi: it has a login of its own, and receiving is on."""
        footage = self.server.footage
        if footage.inbox is None or not footage.settings["ftp"]:
            return False
        return any(about.get("multicam") == camera["id"] for about in footage.inbox.accounts().values())

    def resting(self) -> str:
        """Why there are no pictures just now, or ""."""
        s = self.server
        if s.is_prompting:
            return "Pictures rest while you read"
        if self.test.busy():
            return "Pictures rest while the cameras are tested"
        rec = self._multicam()
        if s.free.on or (rec is not None and any(c.get("recording") for c in rec.cameras)):
            return "Pictures rest while the cameras record"
        return ""

    def refused(self) -> str:
        """Why the cameras can't be tested now, or ""."""
        s = self.server
        if s.is_prompting:
            return "Stop the read first"
        if s.free.on:
            return "Stop the freestyle first"
        if self.test.busy():
            return "A test is running"
        if s.sound_check.busy():
            return "Wait for the sound test to finish"
        if s.mode == "audio":
            return "Sound only is on. Press Cameras and sound first"
        rec = self._multicam()
        if rec is None:
            return "The test needs your cameras to be in multicam"
        if not rec.up:
            return "Multicam isn't running"
        used = [c for c in rec.cameras if c.get("enabled", True)]
        if any(c.get("recording") for c in rec.cameras):
            return "A camera is recording. Stop it first"
        if not any(c["connected"] for c in used):
            return "No camera is connected"
        if any(card.get("state") == "copying" for card in s.footage.cards.values()):
            return "Wait until your footage is copied"
        for job in s.pipeline.jobs.values():
            for name, words in (("ingest", "your footage is copied"), ("conform", "the edit is made"), ("clean", "the sound is cleaned"),
                                ("enhance", "the sound is enhanced")):
                if (job["stages"].get(name) or {}).get("state") == "running":
                    return f"Wait until {words}"
        return ""

    def _camera(self, c: dict[str, Any], live: Any) -> dict[str, Any]:
        """One camera as the page shows it. What it doesn't report is said to be not reported, never guessed."""
        battery, minutes = c.get("battery"), c.get("cardMinutes")
        if not c["connected"]:
            say, state = "Not connected", "bad"
        else:
            charge = f"{battery}%" if battery is not None else "Battery not reported"
            card = f"{room(minutes)} on the card" if minutes is not None else "card space not reported"
            say, state = f"{charge}, {card}", ""
            if c.get("recording"):
                say, state = "Recording. " + say, "rec"
            elif c.get("error"):
                say, state = str(c["error"]), "bad"
            elif (battery is not None and battery <= 20) or (minutes is not None and minutes < 30):
                state = "warn"
        return {"id": c["id"], "name": c["name"], "connected": c["connected"], "recording": bool(c.get("recording")), "say": say, "state": state,
                "battery": battery, "left": room(minutes), "live": bool(live) and live == c["id"], "turn": c.get("rotation") or 0}

    def _headline(self, used: list[dict[str, Any]]) -> tuple[str, str]:
        """The page's own line under its name, and whether it is trouble."""
        s, rec = self.server, self._multicam()
        if s.mode == "audio":
            return "Your next read records sound only.", ""
        if rec is None:
            return ("No cameras set up yet." if s.recorder.name == "off" else "Pictures and tests need your cameras to be in multicam."), "bad"
        if not rec.up:
            return "Multicam isn't running, so the cameras can't be seen.", "bad"
        if not used:
            return "No cameras yet. Add one in Multicam.", "bad"
        away = [c["name"] for c in used if not c["connected"]]
        if len(away) == len(used):
            return ("It isn't connected." if len(used) == 1 else "None of them is connected."), "bad"
        rolling = [c["name"] for c in used if c.get("recording")]
        if rolling:
            return f"{listed(rolling)} {'is' if len(rolling) == 1 else 'are'} recording.", ""
        ready = len(used) - len(away)
        return f"{ready} ready to record with your read.{' ' + listed(away) + ' not connected.' if away else ''}", "bad" if away else ""

    def state(self) -> dict[str, Any]:
        s, rec = self.server, self._multicam()
        cams = list(rec.cameras) if rec is not None and rec.up else []
        used = [c for c in cams if c.get("enabled", True)]
        live = ((rec._tally() or {}).get("id")) if rec is not None else None
        say, trouble = self._headline(used)
        return {"mode": s.mode, "say": say, "trouble": trouble, "multicam": rec is not None, "up": bool(rec is not None and rec.up),
                "cameras": [self._camera(c, live) for c in used], "off": [c["name"] for c in cams if not c.get("enabled", True)],
                "resting": self.resting(), "busy": bool(s.is_prompting or s.free.on),
                "refused": self.refused(), "test": self.test.state(clock_sure())}

    # ------------------------------------------------------------- the pictures

    async def still(self, ident: str) -> tuple[bytes, float | None, bool] | None:
        """A camera's newest picture, or None: there is none, or it is no time to ask."""
        rec = self._multicam()
        if rec is None or not rec.up or self.resting() or not any(c["id"] == ident and c["connected"] for c in rec.cameras):
            return None
        async with self._asking.setdefault(ident, asyncio.Lock()):
            at, had = self._stills.get(ident, (-KEEP, None))
            if time.monotonic() - at >= KEEP:
                had = await self.picture(rec.url, ident)
                self._stills[ident] = (time.monotonic(), had)
            return had

    # ------------------------------------------------------------- what can be done

    async def do(self, data: dict[str, Any]) -> dict[str, Any]:
        what = data.get("do")
        act = getattr(self, "_do_" + what, None) if isinstance(what, str) and re.fullmatch(r"[a-z]+", what) else None
        if act is None:
            raise Refused("No such button")
        await act()
        return self.state()

    async def _do_test(self) -> None:
        """Record on every camera for ten seconds, and see that all of it works."""
        why = self.refused()
        if why:
            raise Refused(why)
        self.server.monitor.stop()          # what is played would be recorded too
        await self.test.begin(mic=not self.server.level()["missing"])

    async def _do_stop(self) -> None:
        """End the test now, or try again to stop a camera that did not."""
        if self.test.busy():
            await self.test.finish()
        elif self.server.is_prompting or self.server.free.on:
            raise Refused("Not while you record")
        else:
            await self.test.stop_again()

    async def _do_delete(self) -> None:
        """What the tests left on the prompter. The clips on the cameras' cards are not touched."""
        if self.test.busy():
            raise Refused("Wait for the test to finish")
        await asyncio.to_thread(self.tests.delete)
