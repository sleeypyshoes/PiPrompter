"""
The Xbox controller, read from Windows itself.

A browser on Windows is given a controller's buttons only while its own window is in front, so a click in Studio on the laptop
took the controller away from the presenter at the prompter's screen (30 Dec). Windows' XInput has no such rule. The page asks
for this over its own socket (/pad), only on this computer, and only while it fills a second screen (index.html, padsHere).
Where there is nothing to read, or with "controller_from_windows: false" in the config file, the page has the browser's as before.
"""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from aiohttp import web

EVERY = 0.012           # seconds from one look to the next
STILL_HERE = 1.0        # said again this often with nothing new, so the page knows it is still being read
LOOK_AGAIN = 2.0        # an empty place is slow to ask, and is asked this often
# XInput's bit for each button, in the order a browser has them (its "standard" layout). 6 and 7 are the triggers
BITS = (0x1000, 0x2000, 0x4000, 0x8000, 0x100, 0x200, 0, 0, 0x20, 0x10, 0x40, 0x80, 0x1, 0x2, 0x4, 0x8)
Pad = dict[str, Any]


class _State(ctypes.Structure):
    """XINPUT_STATE, with the XINPUT_GAMEPAD in it."""
    _fields_ = [("packet", ctypes.c_uint32), ("buttons", ctypes.c_uint16), ("left", ctypes.c_uint8), ("right", ctypes.c_uint8),
                ("lx", ctypes.c_int16), ("ly", ctypes.c_int16), ("rx", ctypes.c_int16), ("ry", ctypes.c_int16)]


def as_a_browser(index: int, s: _State) -> Pad:
    """A controller the way a browser gives it: 16 buttons from 0 to 1, and the sticks from -1 to 1 with down as 1."""
    buttons = [round(v / 255, 3) if i in (6, 7) else int(bool(s.buttons & bit))
               for i, (bit, v) in enumerate(zip(BITS, (0,) * 6 + (s.left, s.right) + (0,) * 8, strict=True))]
    return {"index": index, "buttons": buttons,
            "axes": [round(max(-1.0, v / 32767), 3) for v in (s.lx, -s.ly, s.rx, -s.ry)]}


class Pads:
    """The controllers plugged in or paired, up to XInput's four."""

    def __init__(self, get: Any = None) -> None:
        self.get = get or self._windows()
        self.empty: dict[int, float] = {}

    @staticmethod
    def _windows() -> Any:
        if sys.platform != "win32":
            return None
        for name in ("xinput1_4", "xinput9_1_0"):
            with contextlib.suppress(OSError, AttributeError):
                get = ctypes.WinDLL(name).XInputGetState
                get.argtypes, get.restype = [ctypes.c_uint32, ctypes.POINTER(_State)], ctypes.c_uint32
                return get
        return None

    def read(self) -> list[Pad]:
        found, now = [], time.monotonic()
        for i in range(4):
            if self.get is None or now - self.empty.get(i, -LOOK_AGAIN) < LOOK_AGAIN:
                continue
            state = _State()
            try:
                there = self.get(i, ctypes.byref(state)) == 0
            except (OSError, ValueError, ctypes.ArgumentError) as e:
                print(f"[CONTROLLER] Windows can't be asked ({e}): the browser's is used")
                self.get = None
                return []
            if there:
                self.empty.pop(i, None)
                found.append(as_a_browser(i, state))
            else:
                self.empty[i] = now
        return found


async def _tell(ws: web.WebSocketResponse, pads: Pads) -> None:
    said, at = None, 0.0
    loop = asyncio.get_running_loop()
    with ThreadPoolExecutor(1, "controller") as own:        # its own, so that long work elsewhere never holds a button up
        while not ws.closed:
            now = await loop.run_in_executor(own, pads.read)
            if now != said or loop.time() - at >= STILL_HERE:
                said, at = now, loop.time()
                await ws.send_json({"pads": now})
            await asyncio.sleep(EVERY)


async def serve(request: web.Request, here: tuple[str, ...], pads: Pads | None = None, on: bool = True) -> web.StreamResponse:
    """The page's socket. Only this computer's own page is told, and only where there is an XInput to read."""
    if request.remote not in ("127.0.0.1", "::1") or request.url.host not in here:
        return web.json_response({"error": "Only the computer the controller is on can use it"}, status=403)
    pads = pads or Pads()
    if pads.get is None or not on:
        return web.json_response({"error": "There is no controller to read here"}, status=404)
    ws = web.WebSocketResponse()
    await ws.prepare(request)
    telling = asyncio.create_task(_tell(ws, pads))
    try:
        async for _ in ws:
            pass
    finally:
        telling.cancel()
        with contextlib.suppress(asyncio.CancelledError, ConnectionError, RuntimeError):
            await telling
    return ws
