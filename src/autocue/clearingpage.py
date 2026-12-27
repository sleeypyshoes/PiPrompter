"""
Clearing uploaded sessions, and backing a project up, as the screens ask
for them (static/clearing.js draws both). What is safe to clear, and the
clearing, are in clearing.py: here is only who asks, and when not to.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from aiohttp import web

from .clearing import Clearing
from .pipeline import Pipeline
from .shootfolder import Shoots

if TYPE_CHECKING:
    from .server import WebServer

EVERY = 30.0                    # seconds between looks at whether something has just been sent
SCRIPTS = "Scripts"             # the folder in a project's own in the Drive that its scripts are backed up to


class ClearingPage:
    def __init__(self, server: WebServer) -> None:
        self.server = server
        self.here = Clearing(server.pipeline, server.shoots, server.delivery, server.media_dir, self.blocked, self._closing, self.tell)
        self.elsewhere: dict[str, Clearing] = {}        # a card or drive recordings were kept on before: its folder -> the same for it
        self.backups: dict[str, dict[str, Any]] = {}    # project -> how its backup is going
        self._tasks: set[asyncio.Task[Any]] = set()
        self._clearing = False
        server.line_check.cleared = self.cleared
        routes = server.app.router
        routes.add_get("/clearing", self._handle)
        routes.add_post("/clearing", self._handle_do)
        routes.add_get("/clearing.js", self._handle_script)

    # ---------------------------------------------------- what may be done now

    def cleared(self, stamp: str) -> bool:
        return bool(((self.server.pipeline.jobs.get(stamp) or {}).get("facts") or {}).get("cleared"))

    def blocked(self, stamp: str) -> str:
        """Why a recording must be left alone just now."""
        server, footage = self.server, self.server.footage
        if server.is_prompting or server.free.on:
            return "Stop the prompter first"
        if server.free.phase in ("transcribing", "tidying") and stamp == server.line_check.stamp:
            return "Its lines are still being made"
        now = time.time()
        if server.copying_out.get(stamp) or any(stamp in c["fetched"] and now - c.get("busy", 0.0) < 30
                                                for c in server.__dict__.get("computers", {}).values()):
            return "A computer is copying it"
        if any(row.get("stamp") == stamp for row in footage.waiting):
            return "A clip of it on the card has not been copied yet"
        if footage.receiving:
            return "Clips are still arriving over Wi-Fi"
        return ""

    def _closing(self, stamp: str) -> None:
        """The one open on the ready screen is put away: what is read next is a session of its own."""
        check = self.server.line_check
        if check.stamp == stamp and check.file is not None:
            check.close()

    def _places(self) -> dict[str, tuple[str, Clearing]]:
        """Each place recordings are kept, by its folder: (what it is called, its clearing)."""
        found: dict[str, tuple[str, Clearing]] = {}
        for place in self.server._places():
            folder = str(place["folder"])
            if place["active"]:
                found[folder] = (place["name"], self.here)
            elif (Path(folder) / "jobs.json").is_file():
                if folder not in self.elsewhere or self.elsewhere[folder].queue.stale():        # it has been in another prompter since
                    queue = Pipeline(folder, busy=self.server._recording_now)
                    queue.visiting = True
                    queue.lists.put = lambda *_a, **_k: None        # type: ignore[method-assign]
                    self.elsewhere[folder] = Clearing(queue, Shoots(queue.jobs, folder), self.server.delivery, folder,
                                                      lambda stamp: "Stop the prompter first" if self.server.is_prompting or self.server.free.on else "",
                                                      changed=self.tell)
                found[folder] = (place["name"], self.elsewhere[folder])
        if not any(clearing is self.here for _name, clearing in found.values()):         # a folder of the person's own choosing
            found[str(Path(self.server.media_dir).resolve())] = ("Recordings", self.here)
        self.elsewhere = {k: v for k, v in self.elsewhere.items() if k in found}        # one unplugged, or now in use, is read again
        return found

    # -------------------------------------------------------------- the screens

    def state(self) -> dict[str, Any]:
        """Every session with anything big left, wherever it is kept. (Reads the disk: on a thread.)"""
        shoots = [{**s, "place": folder, "where": name, "project": self.server.projects.of_recording(s["stamp"])}
                  for folder, (name, clearing) in self._places().items() for s in clearing.state()]
        return {"shoots": shoots, "offer": self.offer(), "drive": self.server.delivery.signed_in(), "backups": self.backups}

    def offer(self) -> dict[str, Any]:
        """What to ask about: sessions just sent, and found safe to clear."""
        stamps = [] if self._clearing else self.here.offer()
        return {"stamps": stamps, "names": [self.server.pipeline.jobs[s]["name"] for s in stamps],
                "bytes": sum(p.was[0] for s in stamps for p in self.here.looks[s].pieces)}

    def told(self) -> dict[str, Any]:
        """What every screen is told as it opens, and as it changes."""
        return {"offer": self.offer(), "backups": self.backups}

    async def tell(self) -> None:
        await self.server.broadcast({"type": "clearing", **self.told()})

    def start(self) -> None:
        async def watch() -> None:
            while True:
                await asyncio.sleep(EVERY)
                if not self._clearing and not self.server._recording_now():
                    self.here.look_out()
        self._watch = asyncio.create_task(watch())
        self._tasks.add(self._watch)

    async def _handle(self, _request: web.Request) -> web.Response:
        return web.json_response(await asyncio.to_thread(self.state), headers={"Cache-Control": "no-store"})

    async def _handle_script(self, _request: web.Request) -> web.StreamResponse:
        return web.FileResponse(Path(__file__).parent / "static" / "clearing.js",
                                headers={"Content-Type": "text/javascript; charset=utf-8", "Cache-Control": "no-cache"})

    async def _handle_do(self, request: web.Request) -> web.Response:
        """
        {do: "check" | "send" | "clear", shoots: [{place, stamp}]}, {do: "later"} (not asked about these again), or
        {do: "backup", project}. "check" with no list is every session that was sent.
        """
        try:
            data = await request.json()
        except ValueError:
            data = None
        do = data.get("do") if isinstance(data, dict) else None
        if do not in ("check", "send", "clear", "later", "backup"):
            return web.json_response({"error": "Bad request"}, status=400)
        if do == "later":
            self.here.later()
            await self.tell()
            return web.json_response({"ok": True})
        if self.server.is_prompting or self.server.free.on:
            return web.json_response({"error": "Stop the prompter first"}, status=409)
        if do == "backup":
            return await self._backup(str(data.get("project") or ""))
        places = await asyncio.to_thread(self._places)
        asked: dict[str, list[str]] = {}
        if do == "check" and not isinstance(data.get("shoots"), list):
            for folder, (_name, clearing) in places.items():
                asked[folder] = [s for s, job in clearing.queue.jobs.items()
                                 if (job["stages"]["deliver"]["state"] == "done" or job["facts"].get("cleared"))
                                 and (s not in clearing.looks or clearing.looks[s].state == "not") and clearing.pieces(s)]
        else:
            for one in data.get("shoots") if isinstance(data.get("shoots"), list) else []:
                folder, stamp = (str(one.get("place") or ""), str(one.get("stamp") or "")) if isinstance(one, dict) else ("", "")
                folder = folder or next(f for f, (_name, clearing) in places.items() if clearing is self.here)   # what was asked about
                if folder not in places or stamp not in places[folder][1].queue.jobs:
                    return web.json_response({"error": "That session is gone"}, status=404)
                asked.setdefault(folder, []).append(stamp)
        if do != "clear":
            for folder, stamps in asked.items():
                places[folder][1].ask(do, stamps)
            return web.json_response(await asyncio.to_thread(self.state))
        if self._clearing:
            return web.json_response({"error": "Already clearing"}, status=409)
        self._clearing = True
        freed, done, binned, kept = 0, 0, 0, []
        try:
            for folder, stamps in asked.items():
                clearing = places[folder][1]
                for stamp in dict.fromkeys(stamps):
                    if clearing is self.here:       # into the recycle bin: nothing is removed, and it can be restored
                        went, why = 0, await self._to_the_bin(stamp)
                        binned += not why
                    else:                           # on a drive that recordings were kept on before, which has no bin
                        went, why = await clearing.clear(stamp)
                    freed, done = freed + went, done + (not why)
                    if why:
                        kept.append({"name": clearing.queue.jobs[stamp]["name"], "why": why})
        finally:
            self._clearing = False
        await self.server.broadcast({"type": "line_check_state", **self.server.line_check.state()})
        await self.server._jobs_changed()
        await self.tell()
        return web.json_response({**await asyncio.to_thread(self.state), "freed": freed, "cleared": done, "binned": binned, "kept": kept})

    async def _to_the_bin(self, stamp: str) -> str:
        """An uploaded session deleted: only one just found safe. Returns why not."""
        look = self.here.looks.get(stamp)
        why = "It has not been checked" if look is None or look.state != "safe" else self.here.refused(stamp)
        if why:
            return why
        self._closing(stamp)
        await self.server.bin.put_recording(stamp)
        self.here.looks.pop(stamp, None)
        return ""

    # ------------------------------------------------------ backing a project up

    async def _backup(self, pid: str) -> web.Response:
        server = self.server
        if pid and server.projects.get(pid) is None:
            return web.json_response({"error": "That project is gone"}, status=404)
        if self.backups.get(pid, {}).get("state") == "working":
            return web.json_response({"error": "It is being backed up already"}, status=409)
        if server.delivery.settings["destination"] == "none" or not server.delivery.signed_in():
            return web.json_response({"error": "Set up Google Drive first (Settings, Post, Delivery)"}, status=409)
        self.backups[pid] = {"state": "working", "said": "Backing up to Google Drive"}
        task = asyncio.create_task(self._back_up(pid))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        await self.tell()
        return web.json_response(await asyncio.to_thread(self.state))

    async def _back_up(self, pid: str) -> None:
        """A project's own scripts, and every file of its sessions that is not on Google Drive yet."""
        server, began, bad = self.server, int(time.time()), []
        server.pipeline.sync(server._recordings_into())
        stamps = [r["stamp"] for r in server.line_check.recordings() if (r.get("project") or "") == pid and not r["cleared"]]
        scripts = 0
        try:
            try:
                scripts = await self._scripts_up(pid)
            except (OSError, RuntimeError) as e:
                bad.append(f"the scripts: {e}")
            self.here.ask("backup", stamps)
            await self.here.settled()
            for stamp in stamps:
                job = server.pipeline.jobs.get(stamp)
                if job is not None and (job["facts"].get("backed_up") or 0) < began:
                    look = self.here.looks.get(stamp)
                    bad.append(f"{job['name']}: {look.why if look is not None and look.why else 'it did not finish'}")
            what = " and ".join(f"{n} {word}{'' if n == 1 else 's'}" for n, word in ((len(stamps), "session"), (scripts, "script")) if n)
            self.backups[pid] = {"state": "stopped", "said": f"Not all backed up. {'. '.join(bad[:3])}"} if bad else \
                {"state": "done", "said": f"{what} backed up to Google Drive" if what else "There is nothing in it to back up"}
        except asyncio.CancelledError:
            self.backups.pop(pid, None)
            raise
        except Exception as e:
            self.backups[pid] = {"state": "stopped", "said": f"The backup stopped: {e}"}
            raise
        finally:
            with contextlib.suppress(Exception):
                await self.server._jobs_changed()
                await self.tell()

    async def _scripts_up(self, pid: str) -> int:
        """The scripts written here. Those from Google Drive are there already."""
        server = self.server
        groups: dict[Path, list[str]] = {}
        for item in server._get_sample_scripts()["saved"]:
            if (item.get("project") or "") == pid:
                path = Path(server.saved_dir) / item["filename"]
                groups.setdefault(path.parent, []).append(path.name)
        for folder, names in groups.items():
            under = folder.relative_to(server.saved_dir).as_posix().removeprefix(".")
            to = "/".join(filter(None, [server.delivery.settings["folder"], server.projects.folder_of(pid), SCRIPTS, under]))
            await server.delivery.put_files(folder, to, names, server.pipeline)
        return sum(len(names) for names in groups.values())

    async def stop(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        for clearing in (self.here, *self.elsewhere.values()):
            await clearing.stop()
