"""
PiPrompter as one app of the GORILLAGEAR Studio suite: what it can do,
and how the other apps on this computer find it.

suite-app.json says what it is (the same file is at the top of the
repo). Two small files in a folder the suite shares say that it is
installed and that it is running. Neither proves anything: whoever
finds one asks GET /api/ping before believing it. Nothing here is
needed for the prompter to work, so nothing here ever stops it.
"""

from __future__ import annotations

import contextlib
import json
import os
import socket
import sys
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from .safefile import free_path, locked, write_safely

APP = "piprompter"
API = 1                         # goes up when what this app's messages say changes
WAIT = 2.0                      # seconds for another app to let go of a shared file: the start waits for it
MANIFEST = Path(__file__).with_name("suite-app.json")
KNOWN = "projects_known"


def shared_folder() -> Path:
    """The folder every app of the suite uses on this computer, for this user."""
    chosen = os.environ.get("GORILLAGEAR_STUDIO_DIR")       # tests, and a second copy beside the real one
    if chosen:
        return Path(chosen)
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA")
        return (Path(base) if base else Path.home() / "AppData" / "Local") / "GorillaGear" / "Studio"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "GorillaGear" / "Studio"
    return Path.home() / ".local" / "share" / "gorillagear" / "studio"


def machine() -> str:
    """This computer's name, which its clock is known by."""
    return socket.gethostname().split(".")[0] or "this computer"


def manifest() -> dict[str, Any]:
    """The manifest, with the version that is running."""
    from . import __version__
    return {**json.loads(MANIFEST.read_text(encoding="utf-8")), "version": __version__, "api": API}


def machine_kind() -> str:
    """What sort of computer this is: pi, windows, mac or linux."""
    if sys.platform == "win32":
        return "windows"
    if sys.platform == "darwin":
        return "mac"
    with contextlib.suppress(OSError):
        if b"raspberry pi" in Path("/proc/device-tree/model").read_bytes().lower():
            return "pi"
    return "linux"


def one_program() -> bool:
    """Whether nothing may start another Python here: on an iPhone or iPad an app is one program (GORILLAGEAR Studio's app says so)."""
    return os.environ.get("GORILLAGEAR_ONE_PROGRAM", "") == "1"


def on_computer() -> bool:
    """Whether this is a Windows PC or a Mac: a computer a session can be edited on, not a Pi that sends it to one."""
    return machine_kind() in ("windows", "mac")


def ping(inside: bool = True, busy: list[str] | None = None, let_in: str = "", window: bool = True) -> dict[str, Any]:
    """
    The answer to GET /api/ping. `inside`: asked by a device that has been let in; any other is not told the process id.
    `busy`: what is going on that heavy work elsewhere must wait for (recording, prompting), and nothing else.
    `window`: false if it was started without one of its own, as Studio does.
    `let_in`: the page where a device can ask to come in, which then sends it on to multicam (its PIN page offers it).
    """
    from . import __version__
    return {"app": APP, "version": __version__, "api": API, **({"pid": os.getpid()} if inside else {}),
            "suite": 1, "id": APP, "machine": machine(), "machine_kind": machine_kind(), "busy": busy or [], "ts": round(time.time() * 1000),
            **({"let_in": let_in} if let_in else {}), **({} if window else {"window": False})}


def read(path: Path) -> dict[str, Any]:
    """One of the shared files ({} if it is not there or can't be read)."""
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
        return found if isinstance(found, dict) else {}
    except (OSError, ValueError):
        return {}


def only_screen() -> bool:
    """
    This machine has no desktop: its screen, if any, is the prompter's own and shows one page. A Pi with a prompter on it, not
    a phone or tablet running the suite in its app, which also says linux and has a way back of its own.
    """
    env = os.environ
    return sys.platform == "linux" and not (env.get("DISPLAY") or env.get("WAYLAND_DISPLAY") or env.get("GORILLAGEAR_OWN_CAMERA"))


async def studio(show: bool = False) -> dict[str, Any]:
    """
    GORILLAGEAR Studio, if it is running on this computer: {port, open}, or {}. `open`: other devices may use it too.
    `show`: also ask it to bring its own window forward, and say in `shown` whether it did.
    """
    import asyncio

    import aiohttp
    port = read(shared_folder() / "running" / "hub.json").get("port")
    if not isinstance(port, int) or not 0 < port < 65536:
        return {}
    at = f"http://127.0.0.1:{port}/api/"
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=4 if show else 2, sock_connect=1)) as http:
            async with http.get(at + "ping", allow_redirects=False) as r:
                said = await r.json(content_type=None)
            if not isinstance(said, dict) or said.get("id") != "hub":
                return {}
            found = {"port": port, "open": said.get("open") is True}
            if show:
                async with http.post(at + "window/show", json={}, allow_redirects=False) as r:
                    found["shown"] = r.status == 200
            return found
    except (aiohttp.ClientError, asyncio.TimeoutError, TimeoutError, ValueError, OSError):
        return {}


async def ask_studio(path: str, send: dict[str, Any] | None = None) -> tuple[dict[str, Any], str]:
    """
    Something only Studio can do, on this computer: (its answer, "") or ({}, why not, in words for the person). With nothing
    to `send` it is only looked up.
    """
    import asyncio

    import aiohttp
    port = (await studio()).get("port")
    if not port:
        return {}, "GORILLAGEAR Studio isn't open. It keeps the projects and their parts"
    try:
        async with (aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20, sock_connect=1)) as http,
                    http.request("GET" if send is None else "POST", f"http://127.0.0.1:{port}/api/{path}", json=send, allow_redirects=False) as r):
            said = await r.json(content_type=None)
            said = said if isinstance(said, dict) else {}
            return (said, "") if r.status == 200 else ({}, str(said.get("error") or "Studio couldn't do that").rstrip("."))
    except (aiohttp.ClientError, asyncio.TimeoutError, TimeoutError, ValueError, OSError):
        return {}, "Studio didn't answer"


async def recording_elsewhere(before: str = "") -> str:
    """
    Which other app of the suite, running on this computer, says it is recording or prompting ("" if none). `before`: what
    was last said. One too slow to answer counts as it did then: a weak machine is slowest while it records.
    """
    import asyncio

    import aiohttp

    async def ask(name: str, port: int) -> str:
        try:
            async with (aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=2, sock_connect=1)) as http, http.get(f"http://127.0.0.1:{port}/api/ping") as r):
                said = await r.json(content_type=None)
        except aiohttp.ServerTimeoutError:
            return ""                       # nobody takes the call: gone, not slow (Windows refuses a closed port only after 2 seconds)
        except (asyncio.TimeoutError, TimeoutError):
            return name if name == before else ""
        except (aiohttp.ClientError, ValueError, OSError):
            return ""
        busy = said.get("busy") if isinstance(said, dict) else None
        return name if isinstance(busy, list) and {"recording", "prompting"} & {str(b) for b in busy} else ""
    try:
        files = [p for p in sorted((shared_folder() / "running").glob("*.json")) if p.stem != APP]
    except OSError:
        return ""
    there = [(p.stem, port) for p in files if isinstance(port := read(p).get("port"), int) and 0 < port < 65536]
    return next((name for name in await asyncio.gather(*(ask(*each) for each in there)) if name), "")


def _write(path: Path, change: Callable[[dict[str, Any]], dict[str, Any]]) -> None:
    """`change`: from what is in the file to what is to be, with the file locked in between."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with locked(path, WAIT):
            write_safely(path, json.dumps(change(read(path)), indent=1))
    except OSError as e:
        print(f"[SUITE] couldn't write {path.name}: {e}")


def _spelling(folder: str) -> str:
    """A folder's name as this system tells folders apart: a slash at the end never matters, capitals only on some."""
    plain = os.path.normcase(os.path.normpath(folder))
    return plain.casefold() if sys.platform == "darwin" else plain


def no_shoots() -> bool:
    """Is there nothing on the list Studio looks through, or no list that can be read?"""
    found = read(shared_folder() / "shoots.json")
    return not found.get("folders")


def list_shoots(folder: Path, told: bool = False) -> bool:
    """
    Put the folder the shoots are kept in on the list Studio looks through
    (shoots.json), unless it is there already. True once it is on it. The
    list is the whole suite's: one made by a newer version is left exactly
    as it is, and so is all else that is in it. One that can't be read at
    all shows no recordings to anybody, so it is set aside and begun again.
    A folder the person took off the list stays off: Studio notes those
    under "removed" since 0.22.0. Before that nothing was noted, so one
    that was there before and is gone (`told`) is taken for such a folder.
    """
    path, own = shared_folder() / "shoots.json", os.path.abspath(folder)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with locked(path, WAIT):
            try:
                there = json.loads(path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                there = {}
            except ValueError:
                aside = free_path(path.with_name("shoots-damaged.json"))
                os.replace(path, aside)
                print(f"[SUITE] {path.name} couldn't be read: it is kept as {aside.name}, and a new one is begun")
                there = {}
            if not isinstance(there, dict):
                raise ValueError("it isn't a list of folders")
            version, folders = there.get("version", 1), there.get("folders", [])
            if type(version) is not int or version > 1:
                raise ValueError("a newer version made it")
            if not isinstance(folders, list) or not all(isinstance(f, str) for f in folders):
                raise ValueError("it isn't a list of folders")
            removed = there.get("removed", [])
            off = isinstance(removed, list) and _spelling(own) in [_spelling(f) for f in removed if isinstance(f, str)]
            add = _spelling(own) not in map(_spelling, folders) and not off and not told
            # "projects_known" tells Studio that this prompter looks for projects in the place chosen there
            # (the line "projects", see projectfolder.places). Studio chooses no place until it has seen it.
            if add or there.get(KNOWN) is not True:
                write_safely(path, json.dumps({**there, "version": version, KNOWN: True,
                                               "folders": [*folders, own] if add else folders}, indent=1))
    except (OSError, ValueError) as e:
        print(f"[SUITE] couldn't add the sessions to {path.name}, so it was left as it is: {e}")
        return False
    return True


class Presence:
    """
    This copy's two files. `launch`: the program and arguments that open
    it, [] for a service that is always running, None for a copy run
    from its source, which is not said to be installed.
    """

    def __init__(self, launch: list[str] | None) -> None:
        self.launch = launch
        self.installed_file = shared_folder() / "apps" / f"{APP}.json"
        self.running_file = shared_folder() / "running" / f"{APP}.json"

    def opened(self, port: int) -> None:
        """At every start."""
        if self.launch is not None:
            now = manifest()

            def installed(old: dict[str, Any]) -> dict[str, Any]:
                same = old.get("version") == now["version"] and old.get("launch") == self.launch
                return {**now, "launch": self.launch, "installed_at": (old.get("installed_at") if same else None)
                        or datetime.now().astimezone().isoformat(timespec="seconds")}
            _write(self.installed_file, installed)
        _write(self.running_file, lambda _old: {"port": port, "pid": os.getpid()})

    def closed(self) -> None:
        """On closing. Another copy's file is left as it is."""
        if read(self.running_file).get("pid") != os.getpid():
            return
        with contextlib.suppress(OSError), locked(self.running_file, WAIT):
            if read(self.running_file).get("pid") == os.getpid():       # still ours, now that no other can write it
                self.running_file.unlink(missing_ok=True)

    def uninstalled(self) -> None:
        """This copy is being removed. Another copy's file is left as it is."""
        with contextlib.suppress(OSError), locked(self.installed_file, WAIT):
            if self.launch is not None and read(self.installed_file).get("launch") == self.launch:
                self.installed_file.unlink(missing_ok=True)


def this_copy() -> Presence:
    """How this copy was started: an installed program, a service (the Pi's), or from its source."""
    if getattr(sys, "frozen", False):
        return Presence([sys.executable])
    if sys.platform.startswith("linux") and os.environ.get("INVOCATION_ID"):       # started by systemd
        return Presence([])
    return Presence(None)
