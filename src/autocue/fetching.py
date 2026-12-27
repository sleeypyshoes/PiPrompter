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

import ipaddress
import shutil
import threading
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

    def start(self, address: object, project: object) -> str | None:
        """Begin fetching a project (by Studio's id for it, or its name). Returns why not, if it can't begin."""
        pi, wanted = near(address), str(project or "").strip()[:200]
        if pi is None:
            return "That isn't the address of a machine on this network"
        if not wanted:
            return "Which project?"
        with self._lock:
            if self._state.get("going"):
                return "A project is being fetched already"
            self._state = {"going": True, "project": wanted, "from": pi, "done": 0, "total": 0, "rate": 0, "said": "Asking the other machine ...",
                           "error": "", "recordings": 0, "scripts": 0}
        threading.Thread(target=self._run, args=(pi, wanted), daemon=True, name="fetch-project").start()
        return None

    def _set(self, **changes: Any) -> None:
        with self._lock:
            self._state.update(changes)

    def _run(self, pi: str, wanted: str) -> None:
        base = Path(self.server.media_dir) / projectfolder.ROOT
        try:
            base.mkdir(parents=True, exist_ok=True)
            folders = pull.pull_project(pi, base, wanted, lambda text: self._set(said=str(text).strip()),
                                        lambda done, total, rate: self._set(done=done, total=total, rate=round(rate)))
            scripts = self._take_scripts(base, wanted)
            self._set(going=False, recordings=len(folders), scripts=scripts,
                      said=f"Fetched: {len(folders)} recording{'s' if len(folders) != 1 else ''}"
                           + (f" and {scripts} script{'s' if scripts != 1 else ''}" if scripts else "") + ".")
        except pull.NothingReady as e:
            self._set(going=False, error=str(e))
        except SystemExit as e:
            self._set(going=False, error=str(e.code))
        except Exception as e:      # shown where it was asked for, not lost on a thread
            self._set(going=False, error=f"The fetch stopped ({e}).")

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
