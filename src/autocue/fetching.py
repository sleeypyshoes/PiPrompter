"""
A whole project fetched from another machine on the same network.

GORILLAGEAR Studio asks for it (its Fetch button on a project): this
prompter then takes the project's finished recordings, its scripts and
its edit from the prompter on the other machine, into the project's own
folder here (projectfolder.py), by the same ids, so Studio here lists
each recording under the same part. The fetching itself is
`conform.pull`; here it is started, watched and tidied up after.

Nothing on the other machine is changed, and nothing here is replaced
that was changed here.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import json
import shutil
import socket
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from . import projectfolder
from .conform import pull


def near(address: object) -> str | None:
    """
    The address of a prompter on this network, tidied, or None: only ever a machine on the home network or this one,
    by its number or a name with no dots or ending in .local, so that nothing is fetched from the internet.
    """
    try:
        url = urlparse(str(address or "").strip())
        host, port = url.hostname or "", url.port
    except ValueError:
        return None
    if url.scheme != "http" or not host or url.username or url.password:
        return None
    try:
        ip = ipaddress.ip_address(host)
        if not (ip.is_private or ip.is_loopback or ip.is_link_local):
            return None
    except ValueError:
        if "." in host and not host.lower().endswith(".local"):
            return None
    return f"http://{'[' + host + ']' if ':' in host else host}:{port or pull.PORT}"


def others() -> list[dict[str, str]]:
    """
    The prompters on this computer's own networks, other than this one: [{"address", "name", "kind"}], by name. A
    tablet or phone is found only while its Studio is on its screen and other devices are let in to it.
    """
    own = set(pull.own_addresses())
    near_by = sorted({f"{a.rsplit('.', 1)[0]}.{n}" for a in own for n in range(1, 255)} - own)

    def ask(ip: str) -> dict[str, str] | None:
        try:
            with socket.create_connection((ip, pull.PORT), timeout=0.6):
                pass
            with urllib.request.urlopen(f"http://{ip}:{pull.PORT}/api/ping", timeout=2) as r:
                said = json.loads(r.read().decode("utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(said, dict) or said.get("app") != "piprompter":
            return None
        return {"address": f"http://{ip}:{pull.PORT}", "name": str(said.get("machine") or ip)[:80], "kind": str(said.get("machine_kind") or "")[:20]}

    if not near_by:
        return []
    with ThreadPoolExecutor(min(200, len(near_by))) as pool:
        return sorted((found for found in pool.map(ask, near_by) if found), key=lambda f: (f["name"].casefold(), f["address"]))


CLOUD = "cloud"         # in place of an address: the person's own cloud, which this prompter answers for (server, /cloud/handover)


def there(address: object, cloud: str | None = None) -> dict[str, Any]:
    """
    What the prompter at an address has to fetch, for the person to choose from before anything is copied:
    {"from", "projects": [{"id", "name", "finished", "unfinished"}], "loose": {"finished", "unfinished"}, "bytes"},
    or {"error"} with why not. Unfinished: recordings whose edit isn't made, which are taken over to carry on with here.
    """
    pi = cloud if address == CLOUD else near(address)
    if pi is None:
        return {"error": "That isn't the address of a machine on this network"}
    try:
        said = pull.asked(pi, ask=True)
    except SystemExit as e:
        return {"error": str(e.code)}
    found = [s for s in said.get("sessions") or [] if isinstance(s, dict)]
    raw = pull.raw_of(said)
    projects: dict[str, dict[str, Any]] = {}

    def project(pid: object, name: object) -> dict[str, Any] | None:
        if not pid:
            return None
        entry = projects.setdefault(str(pid), {"id": str(pid), "name": "", "finished": 0, "unfinished": 0})
        entry["name"] = entry["name"] or str(name or "")[:200]
        return entry

    for p in said.get("projects") or []:
        if isinstance(p, dict) and p.get("files"):
            project(p.get("id"), p.get("name"))
    loose = {"finished": 0, "unfinished": 0}
    for s in found:
        about = (s.get("home") or {}).get("project") or {}
        (project(about.get("id"), about.get("name")) or loose)["finished"] += 1
    for r in raw:
        film = r.get("for") if isinstance(r.get("for"), dict) else {}
        (project(film.get("project"), film.get("project_name")) or loose)["unfinished"] += 1
    size = sum(int(x.get("bytes") or 0) for x in (*found, *raw))
    out = {"from": CLOUD if address == CLOUD else pi, "projects": sorted(projects.values(), key=lambda p: p["name"].casefold()), "loose": loose, "bytes": size}
    if said.get("why") and not found and not raw:
        out["error"] = str(said["why"])
    return out


AWAY = 600.0        # seconds without a byte before a fetch that had begun is given up
AGAIN = 4.0         # seconds between two tries while the other machine is quiet


class Fetching:
    """One fetch at a time, on a thread, with how far it has got."""

    def __init__(self, server: Any) -> None:
        self.server = server
        self._lock = threading.Lock()
        self._state: dict[str, Any] = {"going": False}

    def state(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._state)

    def new_scripts(self) -> bool:
        """Whether a fetch that has ended brought scripts in that the screens haven't been told of yet. True once."""
        with self._lock:
            new = not self._state.get("going") and bool(self._state.get("scripts")) and not self._state.get("shown")
            if new:
                self._state["shown"] = True
            return new

    def start(self, address: object, project: object, everything: bool = False, loop: asyncio.AbstractEventLoop | None = None,
              cloud: str | None = None) -> str | None:
        """
        Begin fetching a project (by Studio's id for it, or its name), or with `everything` all that the other machine
        gives. Returns why not, if it can't begin. `loop`: the prompter's own, which is told of each recording taken over.
        """
        pi, wanted = cloud if address == CLOUD else near(address), "" if everything else str(project or "").strip()[:200]
        if pi is None:
            return "That isn't the address of a machine on this network"
        if not wanted and not everything:
            return "Which project?"
        with self._lock:
            if self._state.get("going"):
                return "A project is being fetched already"
            self._state = {"going": True, "project": wanted, "from": pi, "done": 0, "total": 0, "rate": 0, "said": "Asking the other machine ...",
                           "error": "", "recordings": 0, "scripts": 0, "taken": 0}
        threading.Thread(target=self._run, args=(pi, wanted, loop), daemon=True, name="fetch-project").start()
        return None

    def _set(self, **changes: Any) -> None:
        with self._lock:
            self._state.update(changes)

    def _run(self, pi: str, wanted: str, loop: asyncio.AbstractEventLoop | None = None) -> None:
        """
        All of it, begun again from where it stopped for as long as the other machine only went quiet: a phone or a
        tablet answers while its Studio is on the screen, and not otherwise. It is given up after AWAY without a byte.
        """
        reached, last = False, time.monotonic()
        while True:
            before = self.state().get("moved", 0)
            try:
                self._once(pi, wanted, loop)
                return
            except pull.NothingReady as e:
                self._set(going=False, error=str(e))
                return
            except (OSError, SystemExit) as e:
                why = str(e.code) if isinstance(e, SystemExit) else f"The fetch stopped ({e})."
                reached = reached or bool(self.state().get("reached"))
                if self.state().get("moved", 0) != before:
                    last = time.monotonic()
                if not reached or time.monotonic() - last > AWAY:
                    self._set(going=False, error=why if not reached else
                              "The other device stopped answering. Open Studio on it, keep it on the screen, and press Fetch again: it carries on from where it stopped.")
                    return
                self._set(said="Waiting for the other device. Keep Studio open on its screen.", rate=0)
                time.sleep(AGAIN)
            except Exception as e:      # shown where it was asked for, not lost on a thread
                self._set(going=False, error=f"The fetch stopped ({e}).")
                return

    def _once(self, pi: str, wanted: str, loop: asyncio.AbstractEventLoop | None) -> None:
        server = self.server
        base = projectfolder.places(Path(server.media_dir))[0]
        base.mkdir(parents=True, exist_ok=True)
        said = pull.asked(pi, ask=True)
        self._set(reached=True)
        found = [s for s in said.get("sessions") or [] if isinstance(s, dict)]
        raw = pull.raw_of(said, wanted or None)
        if wanted:
            projects = [wanted]
        else:               # every project it has a folder for, or a finished session of
            ids = [str(p.get("id") or "") for p in said.get("projects") or [] if isinstance(p, dict)]
            ids += [str(((s.get("home") or {}).get("project") or {}).get("id") or "") for s in found]
            projects = list(dict.fromkeys(i for i in ids if i))
        loose = [] if wanted else [s for s in found if not (s.get("home") or {}).get("project")]
        if not wanted and not found and not raw and not any((pull.extras_of(said, p) or {}).get("files") for p in projects):
            raise pull.NothingReady(str(said.get("why") or "") or "Nothing to fetch there yet: no recording, and no project's scripts or edit.")

        def say(text: object) -> None:
            self._set(said=str(text).strip())

        def progress(done: int, total: int, rate: float) -> None:
            with self._lock:
                self._state.update(done=done, total=total, rate=round(rate), moved=self._state.get("moved", 0) + 1)

        folders: list[Path] = []
        for project in projects:
            try:
                folders += pull.pull_project(pi, base, project, say, progress)
            except pull.NothingReady:
                if wanted and not raw:
                    raise
        for s in loose:     # finished, and in no project: with the sessions, as it is there
            folders.append(pull.pull(pi, Path(server.media_dir) / "sessions", s["stamp"], say, found, progress))
        whole, done, began = sum(f["size"] for r in raw for f in r["files"] if isinstance(f.get("size"), int)), 0, time.monotonic()

        def moved(n: int) -> None:
            nonlocal done
            done += n
            progress(done, whole, done / max(0.5, time.monotonic() - began))

        for entry in raw:
            say(f"Taking over {entry.get('name') or entry['stamp']} ...")
            film, number = entry.get("for"), entry.get("number")
            if isinstance(film, dict) and film.get("part") and isinstance(number, int) and not isinstance(number, bool) and 0 < number < 1000:
                # Its part's folder, numbered as on the machine it comes from: Studio here may not know the project yet
                with contextlib.suppress(OSError):
                    projectfolder.home(Path(server.media_dir), film, number)
            if pull.pull_raw(pi, Path(server.line_check.out_dir), entry, lambda stamp: self._on_loop(loop, self._clips(stamp)), say, moved):
                with self._lock:        # kept as it goes: what came before the other machine went quiet counts too
                    self._state["taken"] = self._state.get("taken", 0) + 1
            self._on_loop(loop, self._arrived(entry))
        scripts = sum(self._take_scripts(base, p) for p in projects)
        taken = int(self.state().get("taken", 0))
        self._set(going=False, recordings=len(folders), scripts=scripts, taken=taken, said=self._summary(len(folders), taken, scripts))

    @staticmethod
    def _summary(finished: int, taken: int, scripts: int) -> str:
        parts = [f"{n} {word}{'s' if n != 1 else ''}{more}" for n, word, more in
                 ((finished, "recording", ""), (taken, "recording", " to carry on with here"), (scripts, "script", "")) if n]
        return "Fetched: " + (", ".join(parts[:-1]) + " and " + parts[-1] if len(parts) > 1 else parts[0]) + "." if parts else "Everything there is here already."

    @staticmethod
    def _on_loop(loop: asyncio.AbstractEventLoop | None, work: Any) -> Any:
        """Run on the prompter's own loop what touches its recordings, and wait for it. With no loop (a test), here."""
        if loop is None or not loop.is_running():
            return asyncio.run(work)
        return asyncio.run_coroutine_threadsafe(work, loop).result(60)

    async def _clips(self, stamp: str) -> Path | None:
        """The folder a recording's clips go in, once it is here: its shoot folder is made for them."""
        server = self.server
        server.pipeline.sync(server._recordings_into())
        if stamp not in server.pipeline.jobs:
            return None
        try:
            return await asyncio.to_thread(server.shoots.clips, stamp, True)
        except OSError:
            return None

    async def _arrived(self, entry: dict[str, Any]) -> None:
        """
        A recording that was taken over is one of this prompter's: it is listed, put in its project if Studio has told
        this prompter of it, given its folder, and from here After filming does as it is set: the cards go in here.
        """
        server, stamp = self.server, str(entry["stamp"])
        server.pipeline.sync(server._recordings_into())
        job = server.pipeline.jobs.get(stamp)
        if job is None:
            return
        film = entry.get("for") if isinstance(entry.get("for"), dict) else {}
        mine = server.projects.by_studio(film.get("project")) if film.get("project") else None
        if mine is not None and not server.projects.of_recording(stamp):        # in no project here yet
            server.projects.put_recording(stamp, mine["id"])
        job["facts"].setdefault("taken_from", str(self.state().get("from") or ""))
        server.pipeline.sync(server._recordings_into())
        server._shoot_folder_soon(stamp)
        await server._jobs_changed()

    def _take_scripts(self, base: Path, wanted: str) -> int:
        """
        The scripts that came with the project become scripts of this prompter, in that project: each is copied into
        its saved scripts under its own name. One of that name that is here already is left as it is. How many came in.
        """
        server, low = self.server, wanted.casefold()
        folder = next((f for f in projectfolder.projects(Path(server.media_dir))
                       if low in (projectfolder.about(f)["id"].casefold(), projectfolder.about(f)["name"].casefold())), None)
        mine = server.projects.by_studio(projectfolder.about(folder)["id"]) if folder is not None else None
        if folder is None or mine is None:
            return 0                    # Studio hasn't told this prompter of the project yet: the copies wait in its folder
        taken = 0
        Path(server.saved_dir).mkdir(parents=True, exist_ok=True)       # a machine that has saved no script yet
        for copy in projectfolder.fetched_scripts(folder):
            target = Path(server.saved_dir) / copy.name
            if copy.suffix.lower() not in (".md", ".txt") or target.exists():
                continue
            shutil.copyfile(copy, target)
            ref = server._saved_ref(target)
            if server.projects.put_script(ref, mine["id"], by="fetched"):
                key = next((k for k, path in server.projects.scripts_in(mine["id"]) if path == target), None)
                if key:
                    projectfolder.follows(folder, key, copy, target)
                taken += 1
        return taken
