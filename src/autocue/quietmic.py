"""
The microphone was quiet in the last recording: said before the next one, on every screen, with a button that turns it up.

Each finished run is measured as a recording's check measures it (soundcheck.how_much_up). What was found is kept with the
microphone and the gain it was read at, so it is right after a change of either, and still known the next day.
"""

from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path
from typing import TYPE_CHECKING, Any

from aiohttp import web

from .config import load_config
from .soundcheck import GAIN_MOST, NO_SPEECH, how_much_up, levels
from .soundpage import Refused, SoundPage

if TYPE_CHECKING:
    from .server import WebServer

SHORTEST = 3.0          # seconds: a run shorter than this says nothing of how loud somebody reads


class QuietMic:
    def __init__(self, server: WebServer) -> None:
        self.server = server
        self._task: asyncio.Task[None] | None = None
        server.app.router.add_post("/quiet-mic", self._handle_do)
        server.app.router.add_get("/quiet-mic.js", self._handle_script)

    # ---------------------------------------------------- what is known

    @staticmethod
    def _mic() -> str:
        return str(load_config().get("audio_device_name") or "")

    def _gain(self) -> float:
        return float(self.server.line_check.settings.get("gain_db") or 0.0)

    def state(self) -> dict[str, Any]:
        """{up, gain}: how many decibels louder the microphone should be, and the gain that makes it so. up is 0 when all is well."""
        found = SoundPage.kept().get("last_read")
        if not isinstance(found, dict) or found.get("later") or found.get("mic") != self._mic():
            return {"up": 0, "gain": self._gain()}
        turned = self._gain() - found["gain"]
        up = min(how_much_up(found["speech"] + turned, found["peak"] + turned), int(GAIN_MOST - self._gain()))
        return {"up": max(0, up), "gain": self._gain() + max(0, up)}

    def says(self) -> str:
        """For an AI that is about to have something recorded."""
        now = self.state()
        return (f"The microphone was quiet in the last recording. While nothing is being recorded, offer to turn it up about {now['up']} dB: "
                f"set_microphone with gain {now['gain']:g}. Turning it up on the microphone itself, or moving closer, is better still") if now["up"] else ""

    # ---------------------------------------------------- after a run

    def ended(self) -> None:
        """A run has finished and is kept: it is measured off the main loop."""
        check = self.server.line_check
        if not check.masters or float(check.masters[-1].get("seconds") or 0) < SHORTEST:
            return
        with contextlib.suppress(RuntimeError):         # with no loop there is nobody to tell
            self._task = asyncio.get_running_loop().create_task(self._measure(check.out_dir / check.masters[-1]["file"], self._mic(), self._gain()))

    async def _measure(self, path: Path, mic: str, gain: float) -> None:
        try:
            found = await asyncio.to_thread(levels, path)
        except (OSError, ValueError) as e:
            print(f"[SOUND] couldn't measure {path.name}: {e}")
            return
        if found["speech"] is None or found["speech"] - found["floor"] < NO_SPEECH:
            return                                      # nobody spoke
        with contextlib.suppress(Refused):
            SoundPage.keep(last_read={"mic": mic, "gain": gain, "speech": found["speech"], "peak": found["peak"]})
        await self.tell()

    def forget(self) -> None:
        """The level was changed in a way that can't be reckoned with: nothing is known until the next read."""
        if SoundPage.kept().get("last_read"):
            SoundPage.keep(last_read=None)

    # ---------------------------------------------------- the screens

    async def tell(self) -> None:
        await self.server.broadcast({"type": "quiet_mic", **self.state()})

    async def _handle_do(self, request: web.Request) -> web.Response:
        """{do: up} turns the microphone up by what is offered; {do: later} asks no more until the next read."""
        try:
            data = await request.json()
        except ValueError:
            data = None
        what, now = data.get("do") if isinstance(data, dict) else None, self.state()
        try:
            if what == "up" and now["up"]:
                await self.server.sound_page.do({"do": "gain", "to": now["gain"]})
                await self.server.broadcast({"type": "sound_page", **await self.server.sound_page.state()})
            elif what == "later":
                SoundPage.keep(last_read={**(SoundPage.kept().get("last_read") or {}), "later": True})
            elif what != "up":
                return web.json_response({"error": "No such button"}, status=400)
        except Refused as e:
            return web.json_response({"error": str(e)}, status=409)
        await self.tell()
        return web.json_response({**self.state(), "turned": now["up"] if what == "up" else 0})

    async def _handle_script(self, _request: web.Request) -> web.StreamResponse:
        return web.FileResponse(Path(__file__).parent / "static" / "quiet-mic.js",
                                headers={"Content-Type": "text/javascript; charset=utf-8", "Cache-Control": "no-cache"})
