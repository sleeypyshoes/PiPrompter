"""
A phone or tablet as the prompter's screen (static/prompter.html): for a person who has a prompter already and puts an
iPad or a phone in it.

It shows the script and moves with the reader. This computer still does the listening, and the read is started and
stopped somewhere else: such a screen is listened to for three things only, so a knock on it can never stop a read.

- what it is and how it is set (`screen`), so a remote can list it, and set it while it is behind the glass
- that it is still there (`still`), answered at once: a browser isn't told when the Wi-Fi has gone, so it asks
- how far a steady script has come (`steady_at`), believed only while it is in charge. The prompter's own screen comes
  first; with that shut, the first of these. The others follow the one in charge, and none of them moves it.
"""
from __future__ import annotations

import contextlib
import math
import re
import time
from collections.abc import Callable
from typing import Any

from aiohttp import web

from .camera_access import PHONE_HEARS, clean_name
from .mover import REPORT_KEEPS

SCREEN_ID = re.compile(r"[a-z0-9]{8,32}")
SIZES, MARGINS = (16, 240), (0, 30)
# Of each message only this: the rest is for remotes, and would only be in the way on the Wi-Fi
HEARS: dict[str, tuple[str, ...]] = {
    **PHONE_HEARS,
    "init": ("scriptHtml", "totalWords", "wordIndex", "prompting", "listening", "microphone", "paused", "settings", "tracking", "mover", "retakes"),
    "script_updated": ("scriptHtml", "totalWords", "wordIndex"),
    "position": ("wordIndex", "smooth"),
    "settings_updated": ("settings",),
    "tracking_settings_updated": ("tracking",),
    "mover": ("how", "wpm", "running", "word"),
    "nudge": ("rows",),
    "steady_at": ("word",),
    "retakes": ("running", "spans", "at", "of"),
    "audio_status": ("ok",),
    "heard": ("say", "seconds"),
    "still": (), "lead": ("on",), "look": ("look",),
}


def for_a_screen(message: Any) -> dict[str, Any] | None:
    """What a phone or tablet that is a prompter hears of a message, or None."""
    kind = message.get("type") if isinstance(message, dict) else None
    if kind in ("init", "freestyle"):
        free = message.get("freestyle") if kind == "init" else message
        more = {"freestyle": bool(isinstance(free, dict) and free.get("on"))}
    else:
        more = {}
    kept = () if kind == "freestyle" else HEARS.get(str(kind))
    return None if kept is None else {"type": kind, **{k: message[k] for k in kept if k in message}, **more}


def _number(value: Any, least: int, most: int) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return round(min(most, max(least, value)))


def clean_look(value: Any) -> dict[str, Any]:
    """How one screen is set. Only what was given and makes sense; a size of None is the one that suits the screen."""
    look = value if isinstance(value, dict) else {}
    out: dict[str, Any] = {k: look[k] for k in ("mirror", "flip") if isinstance(look.get(k), bool)}
    if "size" in look and (look["size"] is None or _number(look["size"], *SIZES) is not None):
        out["size"] = None if look["size"] is None else _number(look["size"], *SIZES)
    margin = _number(look.get("margin"), *MARGINS)
    if margin is not None:
        out["margin"] = margin
    return out


class PrompterScreens:
    """The phones and tablets that are prompters now, and which screen is in charge of a steady script."""

    def __init__(self, server: Any, clock: Callable[[], float] = time.monotonic) -> None:
        self.server, self.clock = server, clock
        self.known: dict[Any, dict[str, Any]] = {}      # the socket -> what it said it is
        self.leads: dict[Any, bool] = {}                # what each was last told
        self.leader: Any = None
        self.main_at = self.leader_at = -99.0           # when the prompter's own screen, and the one in charge, last said

    @staticmethod
    def wants(request: web.Request) -> bool:
        return request.query.get("as") == "prompter"

    def state(self) -> dict[str, Any]:
        return {"type": "prompter_screens", "screens": list(self.known.values())}

    async def tell(self) -> None:
        await self.server.broadcast(self.state())

    async def left(self, ws: Any) -> None:
        self.leads.pop(ws, None)
        if self.leader is ws:
            self.leader = None
        if self.known.pop(ws, None) is not None:
            await self.tell()

    async def heard(self, ws: Any, data: dict[str, Any]) -> None:
        """A message from such a screen. Anything but these three is dropped."""
        kind = data.get("type")
        if kind == "still":
            await ws.send_json({"type": "still"})
        elif kind == "steady_at":
            word = data.get("word")
            if isinstance(word, (int, float)) and not isinstance(word, bool) and math.isfinite(word):
                on = self.may_say(ws)
                if on:
                    self.server.mover.report(float(word))
                if self.leads.get(ws) != on:
                    self.leads[ws] = on
                    await ws.send_json({"type": "lead", "on": on})
        elif kind == "screen":
            await self._is(ws, data)

    async def _is(self, ws: Any, data: dict[str, Any]) -> None:
        id_ = data.get("id")
        if not isinstance(id_, str) or not SCREEN_ID.fullmatch(id_):
            return
        ws.touch = data.get("touch") is True
        access = self.server.camera_access
        device = access.device(access.screens.get(ws, ""))
        size = _number(data.get("shown"), *SIZES)
        now = {"id": id_, "name": device["name"] if device else clean_name(data.get("name")),
               "look": {"size": None, "margin": 6, "mirror": False, "flip": False, **clean_look(data.get("look"))},
               "shown": size, "ready": data.get("ready") is True, "awake": data.get("awake") is True}
        # Back after its Wi-Fi went: the socket it had may take seconds to be found dead
        for other in [w for w, s in self.known.items() if s["id"] == id_ and w is not ws]:
            del self.known[other]
        if self.known.get(ws) != now:
            self.known[ws] = now
            await self.tell()

    async def set_look(self, data: dict[str, Any]) -> None:
        """A remote sets one of them. It keeps it itself, and says how it is now."""
        look = clean_look(data.get("look"))
        for ws, screen in list(self.known.items()):
            if screen["id"] == data.get("id") and look:
                with contextlib.suppress(ConnectionError, RuntimeError):
                    await ws.send_json({"type": "look", "look": look})

    # ---------------------------------------------------- who is in charge

    def main_said(self) -> None:
        """The prompter's own page (or the same page on a computer) said how far it has come."""
        self.main_at = self.clock()

    def may_say(self, ws: Any) -> bool:
        now = self.clock()
        if now - self.main_at < REPORT_KEEPS:
            self.leader = None
            return False
        if self.leader is not ws and self.leader is not None and now - self.leader_at < REPORT_KEEPS:
            return False
        self.leader, self.leader_at = ws, now
        return True
