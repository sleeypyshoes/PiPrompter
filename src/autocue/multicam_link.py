"""The multicam engine, as the prompter sees it.

The multicam viewer (https://github.com/sleeypyshoes/multicam) is a separate program with its own
service, normally on port 8080 of the same Pi. The prompter only asks it how it stands here and
shows its own page full screen (``static/index.html``, ``camsShow``), and the ``multicam`` recorder
(``recorder.Multicam``) rolls and cuts every camera through it (``record_all``). Nothing here needs
the engine to be running: when it isn't, the answer says so and the prompter carries on.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import aiohttp

DEFAULT_URL = "http://127.0.0.1:8080"
SOURCE = "piprompter"           # who started a recording, as multicam reports it back (api 1 and on)
TEST_SOURCE = "piprompter-test"     # the same for "Test my cameras": not a read, and no freestyle shoot
TIMEOUT = 1.5
KEY_HEADER = "X-Multicam-Host-Key"


def host_key() -> str:
    """The key that says a request is the prompter's: multicam makes it, beside its own settings. "" if there is none."""
    try:
        key = (Path.home() / ".config" / "multicam" / "host.key").read_text(encoding="ascii").strip()
    except (OSError, ValueError):
        return ""
    return key if re.fullmatch(r"[0-9a-f]{64}", key) else ""


def key_headers(url: str) -> dict[str, str]:
    """
    What the prompter's own requests to multicam carry, for when its trust_localhost is off (an older one ignores it).
    Only to this same computer, never for a request passed on for a browser, and never followed elsewhere (allow_redirects).
    """
    key = host_key() if urlparse(url).hostname in ("127.0.0.1", "localhost", "::1") else ""
    return {KEY_HEADER: key} if key else {}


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
        "rotation": turned(cam), "enabled": cam.get("enabled") is not False,
        "driver": str(cam.get("driver") or ""),
        "width": state.get("width"), "height": state.get("height"),
    }


async def status(url: str, timeout: float = TIMEOUT) -> dict[str, Any]:
    """Whether the engine answers, its version and its cameras. Never raises."""
    out: dict[str, Any] = {"url": url, "port": port_of(url), "up": False, "version": "", "api": 0, "cameras": [], "problem": ""}
    try:
        limit, keyed = aiohttp.ClientTimeout(total=timeout), key_headers(url)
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
            async with session.get(f"{url}/api/state", headers=keyed, allow_redirects=False) as r:
                state = await r.json(content_type=None)
            out["cameras"] = [camera_of(c) for c in (state or {}).get("cameras") or [] if isinstance(c, dict)]
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, OSError):
        if not out["up"]:
            out["problem"] = "The multicam engine isn't running"
    return out


async def recording(url: str, before: bool = False, timeout: float = 2.0) -> bool:
    """
    Whether a camera of the multicam on this same computer is recording, whoever started it: asked of its cameras, as up to
    0.16 it doesn't say so in its ping. `before`: what was last known, which stands while it is too slow to answer.
    One that doesn't even take the call is gone, not slow: on Windows a closed port is only refused after 2 seconds.
    One on another computer is not asked: work here doesn't slow it. Never raises.
    """
    if urlparse(url).hostname not in ("127.0.0.1", "localhost", "::1"):
        return False
    try:
        async with (aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout, sock_connect=timeout / 2)) as session,
                    session.get(f"{url}/api/state", headers=key_headers(url), allow_redirects=False) as r):
            state = await r.json(content_type=None) if r.status == 200 else {}
        cameras = state.get("cameras") if isinstance(state, dict) else None
        return any(camera_of(c)["recording"] for c in cameras or [] if isinstance(c, dict))
    except aiohttp.ServerTimeoutError:
        return False
    except (asyncio.TimeoutError, TimeoutError):
        return before
    except (aiohttp.ClientError, ValueError, OSError, TypeError, AttributeError):
        return False


async def phones_on(url: str, timeout: float = TIMEOUT) -> bool | None:
    """Whether multicam lets other devices in at all (its Phones and tablets switch). None if it doesn't say. Its answer holds the PIN: not kept."""
    try:
        async with (aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as session,
                    session.get(f"{url}/api/lan", headers=key_headers(url), allow_redirects=False) as r):
            on = (await r.json(content_type=None)).get("enabled") if r.status == 200 else None
        return on if isinstance(on, bool) else None
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, OSError, AttributeError):
        return None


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
        limit, keyed = aiohttp.ClientTimeout(total=timeout), key_headers(url)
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
            async with session.get(f"{url}/api/takes", headers=keyed, allow_redirects=False) as r:
                listed = await r.json(content_type=None)
            now = time.time() * 1000
            async with session.get(f"{url}/api/state", headers=keyed, allow_redirects=False) as r:
                state = await r.json(content_type=None) if r.status == 200 else {}
            turns = {c.get("id"): turned(c) for c in (state or {}).get("cameras") or [] if isinstance(c, dict)}
            for t in (listed or {}).get("takes") or []:
                if not isinstance(t, dict) or not t.get("id"):
                    continue
                began = (t.get("started") or {}).get("ts")
                ended = (t.get("ended") or {}).get("ts") or (now if t.get("recording") else began)
                if not isinstance(began, (int, float)) or ended < since_ms or began > until_ms:
                    continue
                async with session.get(f"{url}/api/takes/{t['id']}/cameras", headers=keyed, allow_redirects=False) as r:
                    got = await r.json(content_type=None) if r.status == 200 else {}
                cams = [{"id": c.get("id"), "name": c.get("name") or c.get("id"), "first": c.get("first_ts"),
                         "last": c.get("last_ts"), "frames": c.get("frames") or 0, "rotation": turns.get(c.get("id"), 0)}
                        for c in (got or {}).get("cameras") or [] if isinstance(c, dict) and c.get("id") and c.get("frames")]
                out["takes"].append({"id": t["id"], "from": began, "to": ended, "cameras": cams})
                if len(out["takes"]) >= MOST_TAKES:
                    break
            if not any(t["cameras"] for t in out["takes"]):
                # None kept: say so if it is because they are switched off there (0.13 on; off by default)
                async with session.get(f"{url}/api/take_pictures", headers=keyed, allow_redirects=False) as r:
                    kept = await r.json(content_type=None) if r.status == 200 else {}
                if isinstance(kept, dict) and kept.get("on") is False:
                    out["problem"] = "Review copies are off (multicam: Tools)"
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, OSError, TypeError):
        if not out["up"]:
            out["problem"] = "The multicam engine isn't running"
    return out


async def record_all(url: str, on: bool, timeout: float = 15.0, source: str = SOURCE) -> dict[str, str | None]:
    """Ask the engine to start (or stop) every connected camera at once.

    The engine answers once each camera has been sent the command, with an error per camera id
    (None where it went). Whether a camera is really recording is read from ``/api/state``
    afterwards, never taken from this answer. Raises on no answer.
    """
    limit = aiohttp.ClientTimeout(total=timeout)
    async with (aiohttp.ClientSession(timeout=limit) as session,
                session.post(f"{url}/api/record_all", json={"on": bool(on), "source": source},
                             headers=key_headers(url), allow_redirects=False) as r):
        data = await r.json(content_type=None)
    errors = (data or {}).get("errors") if isinstance(data, dict) else None
    return {str(k): (str(v) if v else None) for k, v in (errors or {}).items()}


async def speech(url: str, speaking: bool, quiet_for: float, camera: str = "", wide: str = "", timeout: float = TIMEOUT) -> bool:
    """Tell the engine whether somebody is speaking, so that its Auto cuts between sentences. False if it didn't take it. camera: the one
    of whoever is talking, if that is known; wide: the one that shows everybody. Never raises."""
    try:
        async with (aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as session,
                    session.post(f"{url}/api/speech", json={"speaking": speaking, "quiet_for": round(quiet_for, 2), **{k: v for k, v in (("camera", camera), ("wide", wide)) if v}},
                                 headers=key_headers(url), allow_redirects=False) as r):
            return r.status == 200
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError):
        return False


async def script_camera(url: str, camera_id: str | None, timeout: float = TIMEOUT) -> str:
    """The reader got to a mark for this camera (None: for Auto). The engine's word for what it did; "" if it didn't take it. Never raises."""
    try:
        async with (aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as session,
                    session.post(f"{url}/api/script_camera", json={"camera_id": camera_id} if camera_id else {"auto": True},
                                 headers=key_headers(url), allow_redirects=False) as r):
            data = await r.json(content_type=None) if r.status == 200 else None
            return str(data.get("result") or "") if isinstance(data, dict) else ""
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError):
        return ""


async def light_cue(url: str, look: str = "", seconds: float = 0.0, flash: bool = False, before: list[str] | None = None, read: str = "",
                    timeout: float = TIMEOUT) -> str:
    """
    Bring on a look saved in multicam, by its name, or a colour or an animation, or flash the lights once. "" if it did, else why not.
    ``before``: the marks before this one, where the reader didn't come past them: a colour stands on the look before it.
    ``read``: a name for the read this is in, so that lights_back() can undo all its marks at once. Never raises.
    """
    try:
        async with (aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as session,
                    session.post(f"{url}/api/lights/cue", json={"flash": True} if flash else {"look": look, "seconds": seconds, **({"before": before} if before else {}),
                                                                         **({"read": read} if read else {})},
                                 headers=key_headers(url), allow_redirects=False) as r):
            if r.status == 200:
                return ""
            if r.status in (404, 405):
                return "This Multicam is too old for light marks: update it"
            data = await r.json(content_type=None) if r.status == 400 else None
            return str((data or {}).get("error") or "Multicam didn't do it")
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError, AttributeError):
        return "Multicam isn't running"


async def lights_back(url: str, read: str, timeout: float = TIMEOUT) -> str:
    """
    That read is over: the lights go back to how they were before its first mark. "" if multicam took it, else why not
    (one from before 0.46.0 leaves them as the last mark set them). Never raises.
    """
    try:
        async with (aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as session,
                    session.post(f"{url}/api/lights/cue/end", json={"read": read}, headers=key_headers(url), allow_redirects=False) as r):
            if r.status == 200:
                return ""
            if r.status in (404, 405):
                return "This Multicam is too old to put the lights back after a read: update it"
            data = await r.json(content_type=None) if r.status == 400 else None
            return str((data or {}).get("error") or "Multicam didn't do it")
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError, AttributeError):
        return "Multicam isn't running"


async def looks(url: str, timeout: float = TIMEOUT) -> list[str] | None:
    """The names of the looks saved in multicam. None if it doesn't answer. Never raises."""
    try:
        async with (aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as session,
                    session.get(f"{url}/api/lights", headers=key_headers(url), allow_redirects=False) as r):
            data = await r.json(content_type=None) if r.status == 200 else None
            return [str(x["name"]) for x in data.get("looks") or [] if isinstance(x, dict) and x.get("name")] if isinstance(data, dict) else None
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError):
        return None


async def light_names(url: str, names: list[str], timeout: float = TIMEOUT) -> dict[str, Any] | None:
    """
    Which of these "[lights: ...]" can't be done, and what else one can say: {unknown: {name: why}, looks, colours, animations, lights}.
    A multicam from before colours and animations only has its looks. None if it doesn't answer. Never raises.
    """
    try:
        async with (aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as session,
                    session.post(f"{url}/api/lights/cue/check", json={"names": names}, headers=key_headers(url), allow_redirects=False) as r):
            if r.status == 200:
                data = await r.json(content_type=None)
                if isinstance(data, dict) and isinstance(data.get("unknown"), dict):
                    return {"unknown": data["unknown"], **{k: [str(x) for x in data.get(k) or []] for k in ("looks", "colours", "animations", "lights")}}
                return None
            if r.status not in (404, 405):
                return None
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError, TypeError):
        return None
    there = await looks(url, timeout)
    if there is None:
        return None
    known = {" ".join(x.split()).casefold() for x in there}
    return {"unknown": {n: f"There is no look called {n}" for n in names if " ".join(n.split()).casefold() not in known},
            "looks": there, "colours": [], "animations": [], "lights": []}


async def lending(url: str, answer: dict[str, Any] | None = None, timeout: float = 3.0) -> tuple[int, dict[str, Any]]:
    """
    Which machines use a camera of this one, or ask to: {asks, using, device, now}. With `answer`, {do, id}: what the
    person says to one that asks. An older multicam, or none running, lends nothing. Never raises.
    """
    try:
        limit, keyed = aiohttp.ClientTimeout(total=timeout), key_headers(url)
        async with aiohttp.ClientSession(timeout=limit) as session, session.request(
                "POST" if answer else "GET", f"{url}/api/lending", json=answer, headers=keyed, allow_redirects=False) as r:
            said = await r.json()
            if isinstance(said, dict) and (r.status == 200 or answer):
                return r.status, said
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError):
        pass
    return (502, {"error": "The cameras part of Studio isn't answering"}) if answer else (200, {"asks": [], "using": []})


async def picture(url: str, camera_id: str, timeout: float = 3.0) -> tuple[bytes, float | None, bool] | None:
    """
    A camera's newest picture (JPEG), how old it is in seconds where multicam
    says (after 0.15.2; else None), and whether the camera still sends any.
    None if there is no picture. Never raises.
    """
    from urllib.parse import quote
    try:
        limit, keyed = aiohttp.ClientTimeout(total=timeout), key_headers(url)
        async with aiohttp.ClientSession(timeout=limit) as session, session.get(f"{url}/snapshot/{quote(camera_id, safe='')}.jpg", headers=keyed, allow_redirects=False) as r:
            if r.status != 200:
                return None
            age, live = r.headers.get("X-Frame-Age-Ms"), r.headers.get("X-Frame-Live")
            data = await r.read()
        try:
            old = max(0.0, float(age) / 1000) if age is not None else None
        except ValueError:
            old = None
        return (data, old, live != "0") if data else None
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError):
        return None
