"""
The recycle bin, the prompter's half of it (Suhail, 27 Dec 2026: three choices, the same everywhere: Archive, Delete
and Delete permanently).

GORILLAGEAR Studio keeps the list of what is archived or deleted of projects, parts and recordings, as two linked
machines share it, and tells this app (`said`). What only this app knows it keeps itself, in bin.json beside the takes:
scripts, projects that aren't in Studio, and a recording Studio hasn't been told of yet.

A deleted recording stays exactly where it is and is only left out of the lists: a script, which is small, is put in
a folder of its own. Nothing here goes for good by itself. for_good() is the one place that removes a recording's
files, and it takes only what this app made or copied in: an editor's project, or anything a person put in the
folder, stays, and is said.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import secrets
import shutil
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from aiohttp import web

from . import leftovers, projectfolder, shoot, storage, suite
from .conform import cameras
from .jobslist import NAME as JOBS
from .safefile import LOCK, write_safely

if TYPE_CHECKING:
    from .server import WebServer

logger = logging.getLogger(__name__)

FILE = "bin.json"
SCRIPTS = "scripts_deleted"         # beside the takes: the scripts that are archived or deleted
CLIPS = "Deleted clips"             # beside the recordings, on their drive: the clips deleted one at a time
NONE_FOR = 20.0                     # seconds a recording found to have no id of Studio's is taken to have none
DELETED, ARCHIVED = "deleted", "archived"
STATES = (DELETED, ARCHIVED)
PROJECTS = {".prproj", ".drp", ".fcpxmld", ".fcpbundle", ".sesx", ".aep"}       # an editor's own: never removed
OURS = {shoot.NAME, JOBS, cameras.NOTE, "cleared.json", "part.json", leftovers.HOW_TO}


class Refused(Exception):
    """Why something can't be done, in words for the person."""


def _ours(root: Path, clips: set[Path]) -> list[Path]:
    """The files of a shoot folder that this app made or copied in, and nothing else."""
    from .conform.cli import places
    where = places(root)
    session, anysync = where["session"], where["session"].parent / "AnySync"
    made_in = {root, where["xml"], where["session"].parent, where["subtitles"]}
    sums = leftovers.noted(root)
    found = []
    for path in sorted(root.rglob("*")):
        if path.is_dir() and not path.is_symlink():
            continue
        inside = set(path.relative_to(root).parents)
        if leftovers.untouched(path, sums) or leftovers.NOISE.fullmatch(path.name):
            found.append(path)          # a Premiere project nobody has saved
            continue
        if path.suffix.lower() in PROJECTS or any(p.suffix.lower() in PROJECTS for p in inside):
            continue
        if (path in clips or session in path.parents or anysync in path.parents or path.name in OURS or path.name.endswith(LOCK)
                or (path.parent in made_in and storage.MADE_FILES.fullmatch(path.name))
                or (where["audio"] in path.parents or path.parent == root) and storage.OUR_SOUND.fullmatch(path.name)):
            found.append(path)
    return found


def for_good(root: Path, clips: set[Path]) -> tuple[int, list[str]]:
    """
    Remove from a shoot folder what this app put there. Returns (the bytes freed, what was left, by its place in the
    folder). With something left the folder's index stays with it; with nothing, the folder goes too. Raises Refused if
    one of ours couldn't be removed: what says which recording it is stays, so that it can be deleted again.
    """
    if not root.is_dir() or root.is_symlink():
        return 0, []
    ours, freed, held = _ours(root, clips), 0, ""
    keep = {p for p in root.rglob("*") if p.is_file() or p.is_symlink()} - set(ours)
    # The computer's own files go only with everything else, and the index and the session last
    ours = [p for p in ours if not (keep and (p == root / shoot.NAME or leftovers.NOISE.fullmatch(p.name)))]
    for path in sorted(ours, key=lambda p: (p == root / shoot.NAME, p.name.startswith("session_"))):
        if held and (path == root / shoot.NAME or path.name.startswith("session_")):
            continue
        try:
            size = path.lstat().st_size
            path.unlink()
            freed += size
        except FileNotFoundError:
            continue
        except OSError as e:
            logger.warning("Couldn't remove %s: %s", path, e)
            held = held or path.name
    for folder in sorted((p for p in root.rglob("*") if p.is_dir() and not p.is_symlink()), key=lambda p: -len(p.parts)):
        with contextlib.suppress(OSError):
            folder.rmdir()                  # only one with nothing in it goes
    if held:
        raise Refused(f"{held} couldn’t be removed. If it is open in another app, close it there, then delete this again")
    with contextlib.suppress(OSError):
        if not keep:
            (root / shoot.NAME).unlink(missing_ok=True)
            root.rmdir()
    return freed, sorted(p.relative_to(root).as_posix() for p in keep if p.exists())


class Bin:
    def __init__(self, server: WebServer) -> None:
        self.server = server
        self.folder = Path(server.takes_dir)
        self.data: dict[str, Any] = {"version": 1, "recordings": {}, "scripts": {}, "projects": {}, "told": {}, "clips": {}}
        with contextlib.suppress(OSError, ValueError):
            was = json.loads((self.folder / FILE).read_text(encoding="utf-8"))
            if isinstance(was, dict):
                self.data.update({k: v for k, v in was.items() if isinstance(v, type(self.data.get(k)))})
        self._ids: dict[str, str] = {}      # each recording's id in its shoot folder's index, once known: it never changes
        self._none: dict[str, float] = {}   # those with none yet, and when that was seen: looking for its folder is slow
        self._busy = asyncio.Lock()
        server.line_check.hidden = self.gone
        server.pipeline.hidden = self.gone
        server.footage.moved_out = lambda: {i for c in self.data["clips"].values() if not c.get("files") for i in c.get("ids") or ()}
        server.footage.binned = lambda: {i for c in self.data["clips"].values() for i in c.get("ids") or ()}
        routes = server.app.router
        routes.add_get("/bin", self._handle)
        routes.add_post("/bin", self._handle_do)
        routes.add_post("/bin/about", self._handle_about)

    def _save(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        write_safely(self.folder / FILE, json.dumps(self.data, ensure_ascii=False))
        self.server._storage_changed()

    # ---------------------------------------------------------- recordings

    def id_of(self, stamp: str) -> str:
        """What the rest of the suite knows a recording by ("" for one with no shoot folder yet)."""
        if stamp not in self._ids:
            root = self.server.shoots.root(stamp)
            found: dict[str, Any] | None = None
            if root is not None:
                with contextlib.suppress(OSError, ValueError):
                    found = shoot.load(root)
            if not found or not found.get("id"):
                return ""
            self._ids[stamp] = str(found["id"])
        return self._ids[stamp]

    def stamp_of(self, which: object) -> str:
        """A recording by its stamp, or by the id the suite knows it by."""
        jobs = self.server.pipeline.jobs
        return str(which) if str(which) in jobs else next((s for s in list(jobs) if which and self.id_of(s) == which), "")

    def state_of(self, stamp: str) -> str:
        """"" for one that is in the lists, or how it is out of them."""
        own = self.data["recordings"].get(stamp)
        if own:
            return str(own.get("state") or DELETED)
        told = self.data["told"]
        if not told or time.monotonic() - self._none.get(stamp, -NONE_FOR) < NONE_FOR:
            return ""                   # asked of every recording at each look: one Studio has never known is not looked for each time
        sid = self.id_of(stamp)
        if not sid:
            self._none[stamp] = time.monotonic()
        return str(told.get(sid) or "")

    def gone(self, stamp: str) -> bool:
        return bool(self.state_of(stamp))

    async def put_recording(self, stamp: str, state: str = DELETED, by: str = "") -> None:
        """A recording archived or deleted here. Studio keeps it, if it is there; `by`: what it went with."""
        sid = "" if by else self.id_of(stamp)
        if sid:
            _said, why = await suite.ask_studio(f"recordings/{sid}/bin", {"do": "delete" if state == DELETED else "archive"})
            if not why:
                self.data["told"][sid] = state
                self._none.clear()
                self.data["recordings"].pop(stamp, None)
                self._save()
                return
        self.data["recordings"][stamp] = {"at": round(time.time() * 1000), "state": state, **({"with": by} if by else {})}
        self._save()

    def forget_recording(self, stamp: str) -> None:
        """Its files have gone for good."""
        if self.data["recordings"].pop(stamp, None):
            self._save()

    async def restore_recording(self, stamp: str) -> None:
        """Undo, on the prompter's own screens. Studio is asked, if it is Studio that keeps it."""
        if self.data["recordings"].pop(stamp, None):
            self._save()
            return
        sid = self.id_of(stamp)
        if not sid or sid not in self.data["told"]:
            raise Refused("That session isn't in the recycle bin any more")
        _said, why = await suite.ask_studio(f"recordings/{sid}/bin", {"do": "restore"})
        if why:
            raise Refused(why)
        self.data["told"].pop(sid, None)
        self._save()

    async def _put_away(self, stamps: list[str]) -> None:
        """These have just left the lists: nothing more is done for them, and the one open is closed."""
        check = self.server.line_check
        for stamp in stamps:
            await self.server.pipeline.pause(stamp)
            if check.stamp == stamp and check.results and not self.server.is_prompting:
                check.close()

    # --------------------------------------------------------------- clips

    async def delete_clip(self, ask: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
        """
        A clip out of the Footage list, as its row said (footlist.off). Returns what is said of it, and what undoes it.
        One with a recording to itself takes that with it. Raises Refused.
        """
        server, footage, how = self.server, self.server.footage, str(ask.get("how") or "")
        stamp, key, ident = (str(ask.get(k) or "") for k in ("stamp", "key", "id"))
        if how == "stop":
            name = Path(str(ask.get("file") or "")).name
            if why := footage.stop_coming(str(ask.get("account") or ""), str(ask.get("file") or "")):
                raise Refused(why)
            return f"{name} was stopped", None
        if how == "clear":
            if why := footage.clear_cut_off(str(ask.get("name") or "")):
                raise Refused(why)
            return f"{ask['name']} was cleared", None
        if how == "forget":
            footage.allow([ident])
            return f"{ask.get('name') or 'The clip'} is off the list", None
        job = server.pipeline.jobs.get(stamp)
        if job is not None and not self.gone(stamp) and footage.alone(stamp, ident, key) and (key in (job["facts"].get("footage") or {}) if key else ident):
            other = [s for s, st in job["stages"].items() if s != "ingest" and st["state"] == "running"]
            if other or server.copying_out.get(stamp) or (server._recording_now() and stamp == server.line_check.stamp):
                raise Refused("Something is being done with it: wait for that, then delete it")
            name = Path(key).name if key else next((r["name"] for r in footage.coming()["rows"] if r.get("id") == ident), "The clip")
            await self.put_recording(stamp)
            await self._put_away([stamp])
            footage._look_for_strays()
            return f"{name} is in the recycle bin", {"recording": stamp}
        if how == "clip":
            bid = secrets.token_hex(6)
            place = Path(server.media_dir) / CLIPS / bid
            why, kept = footage.take_out(stamp, key, place)
            if why:
                raise Refused(why)
            kept["place"] = str(place)
            kept["in"] = str((job or {}).get("name") or "")
        elif how == "leave":
            why, about = footage.leave(ident)
            if why:
                raise Refused(why)
            if not about["ours"]:
                return f"{about['name']} stays on the card and isn't copied", {"take": ident}
            bid = secrets.token_hex(6)          # it lies where it came in, and is only left out
            kept = {"name": about["name"], "camera": about["camera"], "ids": [ident], "bytes": about["bytes"], "files": about["files"]}
        else:
            raise Refused("That wasn't understood")
        self.data["clips"][bid] = {**kept, "at": round(time.time() * 1000), "state": DELETED}
        self._save()
        return f"{kept['name']} is in the recycle bin", {"clip": bid}

    async def undo_clip(self, back: dict[str, Any]) -> None:
        if "recording" in back:
            await self.restore_recording(back["recording"])
        elif "clip" in back:
            self.restore_clip(back["clip"])
        elif "take" in back:
            self.server.footage.allow([back["take"]])
        await self.server.footage.scan()

    def restore_clip(self, bid: str) -> None:
        about, footage = self.data["clips"].get(bid), self.server.footage
        if about is None:
            raise Refused("That clip isn't in the bin any more")
        if about.get("files"):
            if not Path(about["files"][0]).is_file():
                raise Refused("That clip isn't on this machine any more")
            footage.allow(about["ids"])
            footage._look_for_strays()
        else:
            if self.gone(about["stamp"]):
                raise Refused("The session it was in is deleted too: restore that first")
            place = Path(about["place"])
            if why := footage.put_in(about, place):
                raise Refused(why)
            shutil.rmtree(place, ignore_errors=True)        # its empty folders
        del self.data["clips"][bid]
        self._save()

    def _clip_for_good(self, bid: str) -> int:
        """A deleted clip's files, gone. It is still not wanted, so a card doesn't bring it back. Returns the bytes freed."""
        about, freed = self.data["clips"][bid], 0
        place = Path(about.get("place") or self.folder / CLIPS / bid)
        if about.get("files"):
            paths = [Path(f) for f in about["files"]]
            if cameras.fingerprint(paths[0]) not in about["ids"]:
                paths = []                              # another clip lies there now
        else:
            paths = [place / (its.get("folder") or "") / name for name, its in about["clips"]]
        for path in reversed(paths):                    # the clip itself last: with it still there, this can be tried again
            with contextlib.suppress(FileNotFoundError):
                size = path.stat().st_size
                path.unlink()
                freed += size
        if not about.get("files"):
            shutil.rmtree(place, ignore_errors=True)
        del self.data["clips"][bid]
        self._save()
        return freed

    # ------------------------------------------------------------- scripts

    def script(self, bid: object) -> dict[str, Any] | None:
        found = self.data["scripts"].get(str(bid))
        return found if isinstance(found, dict) else None

    def keep_script(self, filename: str, words: bytes, edited: tuple[int, int], project: str, state: str = DELETED,
                    by: str = "", drive: Any = None) -> str:
        """A script's words, kept before its file goes. What to restore it by."""
        (self.folder / SCRIPTS).mkdir(parents=True, exist_ok=True)
        bid = secrets.token_hex(6)
        (self.folder / SCRIPTS / f"{bid}.md").write_bytes(words)
        self.data["scripts"][bid] = {"at": round(time.time() * 1000), "state": state, "filename": filename, "edited": list(edited),
                                     "project": project, **({"with": by} if by else {}), **({"drive": drive} if drive else {})}
        self._save()
        return bid

    def forget_script(self, bid: str) -> None:
        self.data["scripts"].pop(bid, None)
        self._save()
        (self.folder / SCRIPTS / f"{bid}.md").unlink(missing_ok=True)

    async def restore_script(self, bid: str) -> dict[str, str]:
        """A script back where it was, in its project, and its recordings and parts are its again."""
        server, about = self.server, self.script(bid)
        file = self.folder / SCRIPTS / f"{bid}.md"
        if about is None or not file.is_file():
            raise Refused("That script isn't in the bin any more")
        was = str(about["filename"])
        place = server.saved_dir / was
        place.parent.mkdir(parents=True, exist_ok=True)
        target = server._new_saved_file(place.stem, place.parent)
        target.write_bytes(file.read_bytes())
        with contextlib.suppress(OSError, TypeError, ValueError):
            os.utime(target, ns=tuple(about["edited"]))
        ref = server._saved_ref(target)
        if ref["filename"] != was:              # its name was taken in the meantime
            old = {"filename": was, "source": "saved"}
            server.line_check.rename_ref(old, ref, target.stem)
            server._parts_follow(old, ref)
        project = about.get("project") or ""
        server.projects.put_script(ref, project if server.projects.get(project) else "")
        drive = about.get("drive")
        if drive and drive[1]:
            server.imports.restore(drive[0], {**drive[1], "mine": ref["filename"]})
        del self.data["scripts"][bid]
        self._save()
        file.unlink(missing_ok=True)
        return ref

    # ------------------------------------------------------------ projects

    def goes_with(self, pid: object, parts: list[dict[str, Any]] | None = None, but: str = "") -> list[str]:
        """The saved scripts that go when a project does: its own, and its parts', but for any that a part elsewhere uses."""
        projects = self.server.projects
        project = projects.get(pid) or {}
        listed = {ref["filename"] for x in parts if (ref := x.get("script")) and ref.get("source") == "saved"} if parts is not None else set()
        if parts is None:
            root = self.server.saved_dir.resolve()
            for _key, path in projects.scripts_in(pid):
                with contextlib.suppress(ValueError):
                    listed.add(path.resolve().relative_to(root).as_posix())
            listed |= {x["script"]["filename"] for x in project.get("parts") or [] if x.get("script") and x["script"].get("source") == "saved"}
        used = {x["script"]["filename"] for p in projects.listed() if parts is not None or p["id"] != pid
                for x in p.get("parts") or [] if x.get("script") and x["script"].get("source") == "saved" and x["id"] != but}
        return sorted(f for f in listed - used if self.server._saved_file(f) is not None)

    async def _scripts_go(self, names: list[str], by: str, state: str) -> None:
        for name in names:
            await self.server.put_script_away(name, state, by)

    async def _scripts_back(self, by: str) -> None:
        for bid in [b for b, s in self.data["scripts"].items() if s.get("with") == by]:
            with contextlib.suppress(Refused, OSError):
                await self.restore_script(bid)

    async def delete_project(self, pid: str, sid: str = "", state: str = DELETED) -> dict[str, Any]:
        """
        A project out of the lists, with its scripts and recordings. `sid`: Studio's id, for one that Studio deleted: then
        the recordings Studio knows are its own to say.
        """
        projects, by = self.server.projects, f"project:{pid}"
        names = self.goes_with(pid)
        labelled = [s for s, its in projects.data["recordings"].items() if its == pid and not self.gone(s) and not (sid and self.id_of(s))]
        for stamp in labelled:
            self.data["recordings"][stamp] = {"at": round(time.time() * 1000), "state": state, "with": by}
        await self._scripts_go(names, by, state)
        held = projects.remove(pid)
        if held is None:
            raise Refused("That project isn't there any more")
        self.data["projects"][pid] = {"at": round(time.time() * 1000), "state": state, "name": held["project"]["name"], "studio": sid, "held": held}
        self._save()
        await self._put_away(labelled)
        return {"name": held["project"]["name"], "scripts": len(names), "recordings": len(held["recordings"])}

    async def restore_project(self, pid: str) -> None:
        about = self.data["projects"].get(pid)
        if about is None:
            raise Refused("That project isn't in the bin any more")
        if self.server.projects.get(pid) is None and not self.server.projects.put_back(about["held"]):
            raise Refused("The projects couldn't be saved")
        del self.data["projects"][pid]
        by = f"project:{pid}"
        for stamp in [s for s, r in self.data["recordings"].items() if r.get("with") == by]:
            del self.data["recordings"][stamp]
        self._save()
        await self._scripts_back(by)

    # ---------------------------------------------------- what Studio says

    async def said(self, listed: object, told: object) -> bool:
        """
        Studio's list has come: {"recordings": {id: state}, "projects": [ids], "parts": [{"id", "script"}]} are out of the
        lists. Called before the projects are taken in. A Studio from before the bin says nothing of it, and nothing is done.
        True if anything changed.
        """
        if not isinstance(told, dict) or not isinstance(listed, list):
            return False
        async with self._busy:
            server, before = self.server, json.dumps(self.data, sort_keys=True)
            there = {str(p.get("id")): p for p in listed if isinstance(p, dict)}
            shown = {s for s in server.pipeline.jobs if not self.gone(s)}
            recordings = told.get("recordings")
            if isinstance(recordings, dict):
                self.data["told"] = {str(k): v for k, v in recordings.items() if v in STATES}
                self._none.clear()
            deleted = {str(p) for p in told.get("projects") or []}
            for pid, about in list(self.data["projects"].items()):
                if about.get("studio") and about["studio"] in there:
                    with contextlib.suppress(Refused):
                        await self.restore_project(pid)
            for sid in deleted - set(there):
                mine = server.projects.by_studio(sid)
                if mine is not None:
                    with contextlib.suppress(Refused):
                        await self.delete_project(mine["id"], sid)
            # A part's script goes with it, unless something else uses it, and comes back with it
            parts = {str(x["id"]): x for x in told.get("parts") or [] if isinstance(x, dict) and x.get("id")}
            alive = {str(x.get("id")) for p in there.values() for x in p.get("parts") or [] if isinstance(x, dict)}
            for part, about in parts.items():
                await self._scripts_go(self.goes_with(None, [about], part), f"part:{part}", DELETED)
            for by in {str(s.get("with")) for s in self.data["scripts"].values() if str(s.get("with") or "").startswith("part:")}:
                if by[5:] in alive:
                    await self._scripts_back(by)
            await self._put_away([s for s in shown if self.gone(s)])
            if json.dumps(self.data, sort_keys=True) == before:
                return False
            self._save()
        return True

    async def hand_over(self) -> None:
        """A recording deleted while Studio was closed: Studio keeps it from now on."""
        for stamp, about in list(self.data["recordings"].items()):
            if not about.get("with") and self.id_of(stamp):
                await self.put_recording(stamp, str(about.get("state") or DELETED))

    # -------------------------------------------------------- what there is

    def _about(self, stamp: str) -> dict[str, Any]:
        """The room a recording takes here, how long it is, and whether it is on Google Drive too."""
        server, job = self.server, self.server.pipeline.jobs.get(stamp) or {}
        root, sound = server.shoots.root(stamp), Path(server.media_dir) / f"audio_{stamp}"
        size = sum(storage.size(p) or 0 for p in (root, sound) if p is not None and p.exists())
        about = server.line_check.read_recording(stamp) or {}
        masters = [m for m in about.get("masters") or [] if isinstance(m, dict)]
        facts = job.get("facts") or {}
        sent = (job.get("stages") or {}).get("deliver", {}).get("state") == "done" or bool(facts.get("cleared")) or \
            (facts.get("backed_up") or 0) > (about.get("updated") or 0)
        return {"stamp": stamp, "name": str(job.get("name") or about.get("name") or "Untitled"), "bytes": size,
                "seconds": round(sum(float(m.get("seconds") or 0) for m in masters)), "drive": bool(sent),
                "recording": self._now(stamp), "doing": server.pipeline.doing(stamp),
                "busy": self._now(stamp) or bool(server.pipeline.doing(stamp))}      # for a Studio from before the two above

    def _now(self, stamp: str) -> bool:
        """Whether a recording is the one being read or recorded this moment."""
        return bool(self.server._recording_now() and stamp == self.server.line_check.stamp)

    def listed(self) -> list[dict[str, Any]]:
        """What this app has out of the lists by itself. (Reads the disk: on a thread.)"""
        out = []
        for bid, s in self.data["scripts"].items():
            if not s.get("with"):
                out.append({"kind": "script", "id": bid, "name": Path(str(s["filename"])).stem, "at": s["at"], "state": s["state"],
                            "bytes": storage.size(self.folder / SCRIPTS / f"{bid}.md") or 0})
        for pid, p in self.data["projects"].items():
            if not p.get("studio"):
                by = f"project:{pid}"
                its = [self._about(s) for s, r in self.data["recordings"].items() if r.get("with") == by]
                out.append({"kind": "project", "id": pid, "name": p["name"], "at": p["at"], "state": p["state"], "recordings": len(its),
                            "bytes": sum(r["bytes"] for r in its), "seconds": sum(r["seconds"] for r in its), "drive": all(r["drive"] for r in its),
                            "scripts": sum(s.get("with") == by for s in self.data["scripts"].values())})
        for stamp, r in self.data["recordings"].items():
            if not r.get("with"):
                out.append({**self._about(stamp), "kind": "recording", "id": stamp, "at": r["at"], "state": r["state"]})
        for bid, c in self.data["clips"].items():
            if not c.get("files") or Path(c["files"][0]).is_file():
                out.append({"kind": "clip", "id": bid, "name": c["name"], "at": c["at"], "state": c["state"], "bytes": c["bytes"], "in": c.get("in") or ""})
        return sorted(out, key=lambda e: -e["at"])

    async def _handle(self, _request: web.Request) -> web.Response:
        only_here = [{"id": p["id"], "name": p["name"], "archived": bool(p.get("archived"))}
                     for p in self.server.projects.listed() if not p.get("studio")]
        return web.json_response({"items": await asyncio.to_thread(self.listed), "only_here": only_here}, headers={"Cache-Control": "no-store"})

    async def _handle_about(self, request: web.Request) -> web.Response:
        """{recordings: [ids], projects: [ids], parts: [{id, script}]}: each recording's size and so on, and the scripts that would go."""
        data = await self.server._recorder_body(request) or {}
        self.server._jobs_state()               # one just made, or from before a restart, may not have its job yet
        stamps = {str(r): self.stamp_of(r) for r in data.get("recordings") or []}
        about = {r: await asyncio.to_thread(self._about, s) for r, s in stamps.items() if s}
        scripts: set[str] = set()
        for pid in data.get("projects") or []:
            mine = self.server.projects.by_studio(pid) or self.server.projects.get(pid)
            if mine is None:
                continue
            scripts |= set(self.goes_with(mine["id"]))
            if not mine.get("studio"):          # Studio can't say which recordings are in it
                its = [s for s, p in self.server.projects.data["recordings"].items() if p == mine["id"] and s in self.server.pipeline.jobs and not self.gone(s)]
                about.update({s: await asyncio.to_thread(self._about, s) for s in its})
        for part in data.get("parts") or []:
            if isinstance(part, dict):
                scripts |= set(self.goes_with(None, [part], str(part.get("id"))))
        return web.json_response({"recordings": about, "scripts": sorted(Path(s).stem for s in scripts)}, headers={"Cache-Control": "no-store"})

    # ------------------------------------------------------------- for good

    async def _recording_for_good(self, stamp: str) -> dict[str, Any]:
        server = self.server
        if not self.gone(stamp) or self.state_of(stamp) == ARCHIVED:
            raise Refused("It isn't in the recycle bin")
        if server.is_prompting or server.free.on:
            raise Refused("Stop the prompter first")
        if server.copying_out.get(stamp):
            raise Refused("Another computer is copying it now: wait for that, then delete it")
        await server.pipeline.drop(stamp)
        facts = (server.pipeline.jobs.get(stamp) or {}).get("facts") or {}
        root, footage, media = server.shoots.root(stamp), server.shoots.clips(stamp), Path(server.media_dir)
        clips = {footage / str(f.get("in") or "") / str(f.get("folder") or "") / Path(key).name
                 for key, f in (facts.get("footage") or {}).items() if isinstance(f, dict)}
        sid = self.id_of(stamp)
        # Its clips aren't to come back from the card, as clips of no session. What a camera sent of them and was not filed yet goes too
        unwanted = await asyncio.to_thread(server.footage.idents, stamp)
        sent = [files for ident in unwanted for card, files in [server.footage.files_of(ident)] if card is not None and card.get("inbox")]

        def remove() -> tuple[int, list[str]]:
            also_cut = leftovers.cuts(root) if root is not None else []
            size = storage.size(media / f"audio_{stamp}") or 0 if (media / f"audio_{stamp}").exists() else 0
            freed, left = for_good(root, clips) if root is not None else (0, [])
            if root is None or root not in footage.parents:         # clips from before they were kept in the shoot folder
                more, also = for_good(footage, clips)
                freed, left = freed + more, left + also
            for path in [p for files in sent for p in files] + also_cut:
                with contextlib.suppress(OSError):
                    more = path.stat().st_size
                    path.unlink()
                    freed += more
            if root is not None and not root.exists():
                leftovers.climb(root.parent)
            return freed + size, left
        freed, left = await asyncio.to_thread(remove)
        server.footage.refuse(unwanted)
        for bid in [b for b, c in self.data["clips"].items() if c.get("stamp") == stamp]:
            freed += self._clip_for_good(bid)
        server.line_check.delete_recording(stamp)
        server.projects.put_recording(stamp, "")
        self.data["recordings"].pop(stamp, None)
        if sid and not left:
            self.data["told"].pop(sid, None)
        self._ids.pop(stamp, None)
        self._save()
        return {"freed": freed, "left": left, "folder": str(root) if left and root is not None else ""}

    async def for_good(self, kind: str, which: str) -> dict[str, Any]:
        """Something in the bin, gone from this machine. With a project, its scripts and the recordings that only this app knows."""
        out: dict[str, Any] = {"freed": 0, "left": [], "folder": ""}
        if kind == "script":
            if self.script(which) is None or self.data["scripts"][which]["state"] == ARCHIVED:
                raise Refused("It isn't in the recycle bin")
            self.forget_script(which)
            return out
        if kind == "clip":
            if which not in self.data["clips"]:
                raise Refused("It isn't in the recycle bin")
            return {**out, "freed": self._clip_for_good(which)}
        if kind == "recording":
            stamp = self.stamp_of(which)
            if not stamp:
                raise Refused("It isn't on this machine now")
            return await self._recording_for_good(stamp)
        pid = next((p for p, a in self.data["projects"].items() if which in (p, a.get("studio"))), "")
        if kind == "project" and not pid:
            raise Refused("It isn't in the recycle bin")
        by = f"project:{pid}" if kind == "project" else f"part:{which}"
        if kind == "project" and self.data["projects"][pid]["state"] == ARCHIVED:
            raise Refused("It isn't in the recycle bin")
        for stamp in [s for s, r in self.data["recordings"].items() if r.get("with") == by]:
            one = await self._recording_for_good(stamp)
            out = {"freed": out["freed"] + one["freed"], "left": out["left"] + one["left"], "folder": one["folder"] or out["folder"]}
        for bid in [b for b, s in self.data["scripts"].items() if s.get("with") == by]:
            self.forget_script(bid)
        if kind == "project":
            known = str(self.data["projects"][pid].get("studio") or pid)
            del self.data["projects"][pid]
        self._save()
        if kind == "project":
            left = await asyncio.to_thread(self._folder_for_good, known)
            if left:
                out = {**out, "left": out["left"] + left, "folder": str(projectfolder.project_dir(Path(self.server.media_dir), known) or "")}
        return out

    def _folder_for_good(self, project: str) -> list[str]:
        """The project's own folder goes, if nothing in it is anybody's. What was left, but for recordings that are kept."""
        folder, shoots = projectfolder.project_dir(Path(self.server.media_dir), project), self.server.shoots
        if folder is None:
            return []
        kept = {root for s in list(self.server.pipeline.jobs) if (root := shoots.root(s)) is not None}
        return [p.relative_to(folder).as_posix() for p in leftovers.project_for_good(folder) if not kept.intersection(p.parents)]

    async def _handle_do(self, request: web.Request) -> web.Response:
        """
        {do: "delete" | "archive" | "restore" | "forever", kind: "script" | "project" | "recording" | "part", id}, from
        Studio on this computer, which has asked the person. A script to delete or archive is given by its filename.
        """
        server = self.server
        if not server._only_studio_here(request):
            return web.json_response({"error": "Only Studio on this computer can do that"}, status=403)
        data = await server._recorder_body(request) or {}
        do, kind, which = (str(data.get(k) or "") for k in ("do", "kind", "id"))
        out: dict[str, Any] = {}
        server._jobs_state()
        try:
            async with self._busy:
                if do in ("delete", "archive"):
                    state = DELETED if do == "delete" else ARCHIVED
                    if kind == "script":
                        about = self.script(which)
                        if about is not None:           # archived before, and deleted now, or the other way round
                            about.update(state=state, at=round(time.time() * 1000))
                            self._save()
                            out = {"id": which}
                        else:
                            out = {"id": await server.put_script_away(which, state)}
                    elif kind == "recording" and (stamp := self.stamp_of(which)):       # one that Studio doesn't know
                        if self._now(stamp):
                            raise Refused("It is being recorded now: stop the recording first")
                        self.data["recordings"][stamp] = {"at": round(time.time() * 1000), "state": state}
                        self._save()
                        await self._put_away([stamp])
                    elif kind == "project" and which in self.data["projects"]:
                        self.data["projects"][which].update(state=state, at=round(time.time() * 1000))
                        self._save()
                    elif kind == "project" and server.projects.get(which) is not None:
                        out = await self.delete_project(which, state=state)
                    else:
                        raise Refused("That isn't there any more")
                elif do == "restore":
                    if kind == "script":
                        out = {**await self.restore_script(which)}
                    elif kind == "project":
                        await self.restore_project(which)
                    elif kind == "clip":
                        self.restore_clip(which)
                    elif kind == "recording" and self.data["recordings"].pop(which, None):
                        self._save()
                    else:
                        raise Refused("That isn't in the bin any more")
                elif do == "forever":
                    out = await self.for_good(kind, which)
                else:
                    raise Refused("That wasn't understood")
        except Refused as e:
            return web.json_response({"error": str(e)}, status=409)
        except OSError as e:
            logger.warning("The bin: %s", e)
            return web.json_response({"error": "The disk couldn't be written to, so it may not all be done"}, status=409)
        await server._projects_changed()
        await server.broadcast({"type": "line_check_state", **server.line_check.state()})
        await server._jobs_changed()
        return web.json_response({**out, "done": True})
