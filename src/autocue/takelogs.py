"""
Multicam's own log of each of its takes (its cameras, when it began and
ended, and every live switch), kept with our recordings and copied into
the shoot folder as Misc/Session/takes/<take id>.json.

They are fetched as each take ends, because multicam keeps only its
newest, and are never changed: the bytes are multicam's. An older
multicam, or none, has no logs to give, and nothing is said of it.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import aiohttp

from . import suite
from .multicam_link import TIMEOUT, key_headers

FOLDER = "multicam_takes"           # beside the recordings
CLOCKS = "clocks.json"              # in it: how far apart the two clocks were at each take, where they are two
MOST = 8 << 20                      # bytes; a log is a few thousand


def named(take: Any) -> bool:
    """Whether this can be a take's id, and so a file's name."""
    return isinstance(take, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", take) is not None


def ids(events: Iterable[Any]) -> list[str]:
    """The multicam takes a recording's events speak of, in order."""
    said = [e.get("take") if e.get("event") == "switch" else e.get("id") if e.get("event") in ("take_started", "take_ended") else None
            for e in events if isinstance(e, dict)]
    return list(dict.fromkeys(i for i in said if named(i)))


def whole(data: bytes, take: str) -> bool:
    """Whether this is that take's log, and the take is over."""
    try:
        log = json.loads(data.decode("utf-8"))
    except ValueError:
        return False
    return isinstance(log, dict) and log.get("id") == take and bool(log.get("ended"))


def _put(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    part.write_bytes(data)
    os.replace(part, path)


async def _clock(session: aiohttp.ClientSession, url: str, now: Callable[[], float]) -> tuple[str, int] | None:
    """(its name, the ms to add to its times to have ours), or None if it is this computer or doesn't say."""
    if urlparse(url).hostname in ("127.0.0.1", "localhost", "::1"):
        return None
    before = now()
    async with session.get(f"{url}/api/ping") as r:
        said = await r.json(content_type=None)
    middle = (before + now()) / 2
    if not isinstance(said, dict) or not isinstance(said.get("ts"), (int, float)) or isinstance(said["ts"], bool):
        return None
    name = said.get("machine")
    return (name, round(middle * 1000 - said["ts"])) if isinstance(name, str) and name and name != suite.machine() else None


async def keep(url: str, folder: Path, takes: Iterable[str], now: Callable[[], float] = time.time) -> list[str]:
    """Fetch the logs that are not here yet. `now`: the clock the recording goes by. Returns those fetched; never raises."""
    got: list[str] = []
    wanted = [t for t in takes if named(t) and not (folder / f"{t}.json").is_file()]
    if not wanted:
        return got
    with contextlib.suppress(aiohttp.ClientError, asyncio.TimeoutError, ValueError, OSError):
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=TIMEOUT * 2)) as session:
            for take in wanted:
                async with session.get(f"{url}/api/takes/{take}.json", headers=key_headers(url), allow_redirects=False) as r:
                    data = await r.content.read(MOST + 1) if r.status == 200 else b""
                    while data and len(data) <= MOST and (more := await r.content.read(MOST)):
                        data += more
                if len(data) <= MOST and whole(data, take):
                    await asyncio.to_thread(_put, folder / f"{take}.json", data)
                    got.append(take)
            apart = await _clock(session, url, now) if got else None
            if apart is not None:
                _put(folder / CLOCKS, json.dumps({**suite.read(folder / CLOCKS), **{t: dict([apart]) for t in got}}).encode())
    return got


def held(folder: Path, takes: Iterable[str]) -> list[Path]:
    """The logs that are here."""
    return [p for t in takes if named(t) and (p := folder / f"{t}.json").is_file()]


def clocks(folder: Path, takes: Iterable[str]) -> dict[str, int]:
    """{machine: ms to add}, as last measured at any of these takes."""
    said = suite.read(folder / CLOCKS)
    out: dict[str, int] = {}
    for t in takes:
        if isinstance(said.get(t), dict):
            out.update({str(k): v for k, v in said[t].items() if isinstance(v, int)})
    return out


def forget(folder: Path, takes: Iterable[str], recordings: Iterable[Path]) -> None:
    """A recording is being deleted, and its logs go with it, but for a take that is in another of the `recordings` too."""
    here = held(folder, takes)
    if not here:
        return
    others = ""
    for path in recordings:
        with contextlib.suppress(OSError):
            others += path.read_text(encoding="utf-8", errors="replace")
    for path in here:
        if f'"{path.stem}"' not in others:
            path.unlink(missing_ok=True)
