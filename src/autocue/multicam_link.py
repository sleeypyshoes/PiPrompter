"""The multicam engine, as the prompter sees it.

The multicam viewer (https://github.com/sleeypyshoes/multicam) is a separate program with its own
service, normally on port 8080 of the same Pi. The prompter only asks it how it stands here and
shows its own page full screen (``static/index.html``, ``camsShow``), and the ``multicam`` recorder
(``recorder.Multicam``) rolls and cuts every camera through it (``record_all``). Nothing here needs
the engine to be running: when it isn't, the answer says so and the prompter carries on.
"""

from __future__ import annotations

import asyncio
from typing import Any
from urllib.parse import urlparse

import aiohttp

DEFAULT_URL = "http://127.0.0.1:8080"
SOURCE = "piprompter"           # who started a recording, as multicam reports it back (api 1 and on)
TIMEOUT = 1.5


def url_of(config: dict[str, Any] | None) -> str:
    """Where the engine is, from the ``multicam`` section of the settings file."""
    url = str((config or {}).get("url") or DEFAULT_URL).strip().rstrip("/")
    return url if urlparse(url).scheme in ("http", "https") else DEFAULT_URL


def port_of(url: str) -> int:
    """The engine's port, for a page to reach it on the same machine it reached the prompter on."""
    parsed = urlparse(url)
    return parsed.port or (443 if parsed.scheme == "https" else 80)


def _minutes(value: Any) -> int | None:
    """Whole minutes for a screen (the engine may give 621.4)."""
    try:
        return None if value is None else round(float(value))
    except (TypeError, ValueError):
        return None


def turned(cam: dict[str, Any]) -> int:
    """How far to turn a camera's picture on screen, in degrees clockwise (multicam 0.14 on). Only for looking at: never the footage."""
    turn = cam.get("rotation")
    return turn if isinstance(turn, int) and not isinstance(turn, bool) and turn in (90, 180, 270) else 0


def camera_of(cam: dict[str, Any]) -> dict[str, Any]:
    """One camera, as much as a screen needs to say how it stands."""
    state = cam.get("state") or {}
    storage = state.get("storage") or {}
    battery_time = state.get("battery_time") or cam.get("battery_time") or {}
    return {
        "id": cam.get("id"), "name": cam.get("name") or cam.get("id"),
        "connected": bool(state.get("connected")), "recording": bool(state.get("recording")),
        "battery": state.get("battery"), "batteryMinutes": _minutes(battery_time.get("minutes")),
        "cardMinutes": _minutes(storage.get("minutes")), "error": state.get("error") or "",
        "rotation": turned(cam),
    }


async def status(url: str, timeout: float = TIMEOUT) -> dict[str, Any]:
    """Whether the engine answers, its version and its cameras. Never raises."""
    out: dict[str, Any] = {"url": url, "port": port_of(url), "up": False, "version": "", "api": 0, "cameras": [], "problem": ""}
    try:
        limit = aiohttp.ClientTimeout(total=timeout)
        async with aiohttp.ClientSession(timeout=limit) as session:
            async with session.get(f"{url}/api/ping") as r:
                ping = await r.json(content_type=None)
            if not isinstance(ping, dict) or ping.get("app") != "multicam-viewer":
                out["problem"] = "Something else answers there, not the multicam engine"
                return out
            out["up"], out["version"] = True, str(ping.get("version") or "")
            # The link's contract version (multicam's docs/prompter.md); none before multicam 0.12
            api = ping.get("api")
            out["api"] = api if isinstance(api, int) and not isinstance(api, bool) else 0
            async with session.get(f"{url}/api/state") as r:
                state = await r.json(content_type=None)
            out["cameras"] = [camera_of(c) for c in (state or {}).get("cameras") or [] if isinstance(c, dict)]
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, OSError):
        if not out["up"]:
            out["problem"] = "The multicam engine isn't running"
    return out


async def version(url: str, timeout: float = TIMEOUT) -> dict[str, Any]:
    """
    For an update: the version it runs, the one installed, how its Sony helper stands, and whether a camera is
    recording. GET /api/version, or /api/ping before multicam 0.15. Empty if it isn't on this computer or doesn't answer.
    """
    if (urlparse(url).hostname or "") not in ("127.0.0.1", "localhost", "::1"):
        return {}
    now = await status(url, timeout)
    if not now["up"]:
        return {}
    out = {"version": now["version"], "recording": any(c["recording"] for c in now["cameras"])}
    try:
        limit = aiohttp.ClientTimeout(total=timeout)
        async with aiohttp.ClientSession(timeout=limit) as session, session.get(f"{url}/api/version") as r:
            more = await r.json(content_type=None) if r.status == 200 else None
        if isinstance(more, dict):
            helper = more.get("helper")
            out.update(installed=str(more.get("installed") or ""), helper=helper if isinstance(helper, dict) else {})
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, OSError):
        pass
    return out


PICTURES_API = 2       # the first multicam (0.12.0) to keep a camera's pictures during a take
MOST_TAKES = 12


async def take_pictures(url: str, since_ms: float, until_ms: float, timeout: float = 4.0) -> dict[str, Any]:
    """
    multicam's takes that overlap since..until (ms since 1970), each with the cameras it kept
    pictures of, for a camera beside the sound in the review. Never raises.
    """
    import time
    out: dict[str, Any] = {"url": url, "port": port_of(url), "up": False, "api": 0, "takes": [], "problem": ""}
    try:
        limit = aiohttp.ClientTimeout(total=timeout)
        async with aiohttp.ClientSession(timeout=limit) as session:
            async with session.get(f"{url}/api/ping") as r:
                ping = await r.json(content_type=None)
            if not isinstance(ping, dict) or ping.get("app") != "multicam-viewer":
                out["problem"] = "The multicam engine isn't running"
                return out
            api = ping.get("api")
            out["up"], out["api"] = True, api if isinstance(api, int) and not isinstance(api, bool) else 0
            if out["api"] < PICTURES_API:
                out["problem"] = "This multicam keeps no camera pictures of a take (it needs version 0.12 or later)"
                return out
            async with session.get(f"{url}/api/takes") as r:
                listed = await r.json(content_type=None)
            now = time.time() * 1000
            async with session.get(f"{url}/api/state") as r:
                state = await r.json(content_type=None) if r.status == 200 else {}
            turns = {c.get("id"): turned(c) for c in (state or {}).get("cameras") or [] if isinstance(c, dict)}
            for t in (listed or {}).get("takes") or []:
                if not isinstance(t, dict) or not t.get("id"):
                    continue
                began = (t.get("started") or {}).get("ts")
                ended = (t.get("ended") or {}).get("ts") or (now if t.get("recording") else began)
                if not isinstance(began, (int, float)) or ended < since_ms or began > until_ms:
                    continue
                async with session.get(f"{url}/api/takes/{t['id']}/cameras") as r:
                    got = await r.json(content_type=None) if r.status == 200 else {}
                cams = [{"id": c.get("id"), "name": c.get("name") or c.get("id"), "first": c.get("first_ts"),
                         "last": c.get("last_ts"), "frames": c.get("frames") or 0, "rotation": turns.get(c.get("id"), 0)}
                        for c in (got or {}).get("cameras") or [] if isinstance(c, dict) and c.get("id") and c.get("frames")]
                out["takes"].append({"id": t["id"], "from": began, "to": ended, "cameras": cams})
                if len(out["takes"]) >= MOST_TAKES:
                    break
            if not any(t["cameras"] for t in out["takes"]):
                # None kept: say so if it is because they are switched off there (0.13 on; off by default)
                async with session.get(f"{url}/api/take_pictures") as r:
                    kept = await r.json(content_type=None) if r.status == 200 else {}
                if isinstance(kept, dict) and kept.get("on") is False:
                    out["problem"] = "Review copies are off (multicam: Tools)"
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, OSError, TypeError):
        if not out["up"]:
            out["problem"] = "The multicam engine isn't running"
    return out


async def record_all(url: str, on: bool, timeout: float = 15.0) -> dict[str, str | None]:
    """Ask the engine to start (or stop) every connected camera at once.

    The engine answers once each camera has been sent the command, with an error per camera id
    (None where it went). Whether a camera is really recording is read from ``/api/state``
    afterwards, never taken from this answer. Raises on no answer.
    """
    limit = aiohttp.ClientTimeout(total=timeout)
    async with (aiohttp.ClientSession(timeout=limit) as session,
                session.post(f"{url}/api/record_all", json={"on": bool(on), "source": SOURCE}) as r):
        data = await r.json(content_type=None)
    errors = (data or {}).get("errors") if isinstance(data, dict) else None
    return {str(k): (str(v) if v else None) for k, v in (errors or {}).items()}
