"""
Projects: a label on each script and recording, and nothing more.

The files never move and are never renamed or deleted from here. Which
project each belongs to is in one file of its own, projects.json, beside
the saved scripts: a version from before projects never opens it, so
going back a version and forward again loses nothing.

A recording is known by its stamp, which never changes. A Google Drive
script is known by Drive's own id for it, whatever it is renamed to. Any
other script is known by where it is. If it is no longer there, a file
with exactly its text is the same script if it is also the same file on
the disk (renamed or moved) or has the same name (copied to another
folder). Where that doesn't settle it, such as two that fit, or the text
changed as well, nothing is guessed: the script shows in Unsorted, and
unmatched() says which it was.

GORILLAGEAR Studio keeps the projects of the whole suite, each with its
parts in order. While Studio is there, one of those is a project here as
well (from_studio): it is known by Studio's id for it, `studio`, and has a
copy of its parts. `filming` is the part being filmed, as Studio last said.
"""

from __future__ import annotations

import hashlib
import json
import logging
import secrets
import time
from collections.abc import Callable, Iterable
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any

from .safefile import clear_parts, write_safely

logger = logging.getLogger(__name__)

FILE = "projects.json"
SPARE = "projects.last.json"            # as it was one change ago: used if the other can't be read
BEFORE = "projects.before-folders.json" # which script was in which folder when folders became projects
VERSION = 1
UNSORTED = ""
ARCHIVE = "archive"          # the folder of projects that are put away: not one of data["groups"]
NOT_A_PROJECT = "freestyle"             # the folder freestyles are kept in: they are Unsorted
UNSAVED = "The projects couldn't be saved"
BLINK_S = 60.0                          # a program that saves by replacing a file leaves it gone for a moment

Ref = dict[str, str]                    # {"filename", "source"}, as everywhere else


def _named(name: object) -> str:
    return " ".join(str(name or "").split())[:80]


def _ref(ref: object) -> tuple[str, str] | None:
    if not isinstance(ref, dict) or not ref.get("filename"):
        return None
    return str(ref.get("source") or ""), str(ref["filename"])


def _film(film: object) -> dict[str, Any] | None:
    """The part being filmed as Studio says it, or None."""
    if not isinstance(film, dict) or not film.get("project") or not film.get("part") or not all(
            isinstance(film.get(k), (int, float)) for k in ("from", "until")):
        return None
    return {"project": str(film["project"]), "part": str(film["part"]), "from": film["from"], "until": film["until"]}


def _parts(parts: object) -> list[dict[str, Any]]:
    """A project's parts as Studio says them, with only what is shown here."""
    kept = []
    for x in parts if isinstance(parts, list) else []:
        if isinstance(x, dict) and x.get("id") and _named(x.get("name")):
            place = _ref(x.get("script"))
            kept.append({"id": str(x["id"]), "name": _named(x["name"]), "kind": str(x.get("kind") or "camera"), "day": str(x.get("day") or ""),
                         "recordings": x["recordings"] if isinstance(x.get("recordings"), int) else 0,
                         "script": {"source": place[0], "filename": place[1], "title": _named(x["script"].get("title")) or Path(place[1]).stem}
                         if place else None})
    return kept


class Projects:
    def __init__(self, folder: Path | str, roots: Callable[[], dict[str, Path | None]],
                 drive_ids: Callable[[], dict[str, str] | None] = lambda: None,
                 clock: Callable[[], float] = time.monotonic, wall: Callable[[], float] = time.time) -> None:
        self.folder = Path(folder)
        self.roots, self.drive_ids = roots, drive_ids   # where each source's files are; Drive's id -> path (None: no Drive)
        self.clock, self.wall = clock, wall
        self.write_in_thread = False
        self.problem = ""               # said once to the screens: why labels can't be kept
        self.read_only = False
        self._writer: ThreadPoolExecutor | None = None
        self._written: Future[None] | None = None
        self._texts: dict[tuple[str, int, int], str] = {}
        self._missing: dict[str, float] = {}
        self._last = ""
        self.data = self._empty()
        self.going: set[str] = set()        # made here, and being told to Studio at this moment
        self._load()

    # ------------------------------------------------------------ its file

    @staticmethod
    def _empty() -> dict[str, Any]:
        return {"version": VERSION, "current": UNSORTED, "projects": [], "groups": [], "scripts": {}, "recordings": {},
                "folders": None, "filming": None, "let_go": []}

    def _read(self, name: str) -> tuple[dict[str, Any] | None, str]:
        for left in range(4, -1, -1):
            try:
                text = (self.folder / name).read_text(encoding="utf-8")
                break
            except FileNotFoundError:
                raise
            except OSError:
                # On Windows another program (a virus check, OneDrive) may hold it for a moment
                if not left:
                    raise
                time.sleep(0.15)
        data = json.loads(text)
        if not isinstance(data, dict):
            raise ValueError("not a list of projects")
        data = {**self._empty(), **data}
        for key, kind in (("projects", list), ("groups", list), ("scripts", dict), ("recordings", dict), ("let_go", list)):
            if not isinstance(data[key], kind):
                raise ValueError(f"no {key} in it")
        data["projects"] = [p for p in data["projects"] if isinstance(p, dict) and p.get("id") and p.get("name")]
        data["groups"] = [g for g in data["groups"] if isinstance(g, dict) and g.get("id") and g.get("name")]
        data["scripts"] = {k: v for k, v in data["scripts"].items() if isinstance(v, dict) and v.get("filename")}
        return data, text

    def _load(self) -> None:
        clear_parts(self.folder, (FILE, SPARE, BEFORE))
        for name in (FILE, SPARE):
            try:
                data, text = self._read(name)
            except FileNotFoundError:
                continue
            except OSError as e:
                # Not damaged as far as anybody knows: writing now could lose every label
                self.read_only, self.problem = True, "The projects can't be read just now. Nothing is lost: restart to try again"
                logger.warning("Projects: %s can't be read: %s", name, e)
                return
            except ValueError as e:
                logger.warning("Projects: %s is damaged: %s", name, e)
                self._set_aside(name)
                self.problem = "The list of projects was damaged"
                continue
            assert data is not None
            self.data, self._last = data, text
            if self.problem:
                self.problem = "The list of projects was damaged: the one before it is in use"
            if not isinstance(data["version"], int) or data["version"] > VERSION:
                self.read_only, self.problem = True, "These projects were made by a newer version: they can be seen, not changed"
            return

    def _set_aside(self, name: str) -> None:
        """A damaged file is kept, under another name."""
        path = self.folder / name
        try:
            path.replace(self.folder / f"{path.stem}.damaged-{int(self.wall())}.json")
        except OSError as e:
            logger.warning("Projects: couldn't set %s aside: %s", name, e)

    def _save(self) -> None:
        if self.read_only:
            return
        text = json.dumps(self.data, ensure_ascii=False, indent=1)
        if text == self._last:
            return
        before, self._last = self._last, text

        def work() -> None:
            try:
                self.folder.mkdir(parents=True, exist_ok=True)
                if before:
                    write_safely(self.folder / SPARE, before)
                write_safely(self.folder / FILE, text)
                if self.problem == UNSAVED:
                    self.problem = ""
            except OSError as e:
                self.problem = UNSAVED
                logger.warning("Projects: couldn't save: %s", e)
        if not self.write_in_thread:
            work()
            return
        if self._writer is None:
            self._writer = ThreadPoolExecutor(max_workers=1, thread_name_prefix="projects")
        self._written = self._writer.submit(work)

    def settle(self) -> None:
        """Wait until every change so far is on the drive."""
        written, self._written = self._written, None
        if written is not None:
            written.result()

    # --------------------------------------------------------- the projects

    def listed(self) -> list[dict[str, Any]]:
        return [dict(p) for p in self.data["projects"]]

    def get(self, pid: object) -> dict[str, Any] | None:
        return next((p for p in self.data["projects"] if p["id"] == pid), None)

    def folder_of(self, pid: object) -> str:
        """What its folder is called on Drive and on a computer: the name it was made with, so a new name splits nothing."""
        project = self.get(pid)
        return str(project.get("folder") or project["name"]) if project else ""

    def named(self, name: object) -> dict[str, Any] | None:
        wanted = _named(name).casefold()
        return next((p for p in self.data["projects"] if p["name"].casefold() == wanted), None)

    @property
    def current(self) -> str:
        """The project new things go into (Unsorted if there is none, or it has gone)."""
        pid = self.data["current"]
        return pid if self.get(pid) else UNSORTED

    def choose(self, pid: str) -> bool:
        if self.read_only or (pid != UNSORTED and self.get(pid) is None):
            return False
        self.data["current"] = pid
        self._save()
        return True

    # ---- Studio's projects, and their parts

    def by_studio(self, sid: object) -> dict[str, Any] | None:
        return next((p for p in self.data["projects"] if sid and p.get("studio") == sid), None)

    def part(self, pid: object, part: object) -> dict[str, Any] | None:
        return next((x for x in (self.get(pid) or {}).get("parts") or [] if x["id"] == part), None)

    def from_studio(self, listed: object, filming: object = None) -> bool:
        """
        Studio's projects as they are now, newest first, and the part being filmed. Only the first
        time is one made here under the same name that project: after that they are two, or a new one would be given the
        old one's scripts and recordings (and one on its way to Studio just now is itself: `going`). One deleted here stays away
        until a part of it is filmed. One that has gone from Studio is an ordinary project again, which is joined to it
        should it come back, or goes too if nothing is in it. True if another part is being filmed than before: its project is then in use.
        """
        if self.read_only or not isinstance(listed, list):
            return False
        d = self.data
        film = _film(filming)
        there = {str(p["id"]): p for p in listed if isinstance(p, dict) and p.get("id") and _named(p.get("name"))}
        if film is not None and film["project"] not in there:
            film = None
        d["let_go"] = [sid for sid in d["let_go"] if sid in there and not (film and film["project"] == sid)]
        for old in [p for p in d["projects"] if p.get("studio") and p["studio"] not in there]:
            old["studio_was"] = old["studio"]
            for key in ("studio", "parts", "studio_archived"):
                old.pop(key, None)
            if not any(e.get("project") == old["id"] for e in d["scripts"].values()) and old["id"] not in d["recordings"].values():
                d["projects"].remove(old)
        first = not (d.get("studio_met") or d.get("put_away"))
        d["studio_met"] = True
        for sid, told in reversed(there.items()):       # those made last come last, as here
            if sid in d["let_go"]:
                continue
            name = _named(told["name"])
            mine = self.by_studio(sid)
            if mine is None:
                same = self.named(name)
                known = same is not None and not same.get("studio") and (first or same["id"] in self.going)
                mine = next((p for p in d["projects"] if p.get("studio_was") == sid and not p.get("studio")), None) \
                    or (same if known and same is not None else self._add(self._free_name(name)))
                mine.pop("studio_was", None)
            elif mine["name"] != name:
                mine["name"] = self._free_name(name, mine)
            mine["studio"], mine["parts"] = sid, _parts(told.get("parts"))
            # Put away or brought back in Studio: it is so here too. Only a change there counts, so that one put away
            # here while Studio was closed stays away. A Studio from before the Archive says nothing of it
            if isinstance(told.get("archived"), bool) and told["archived"] != mine.get("studio_archived", False):
                mine["studio_archived"] = told["archived"]
                if told["archived"]:
                    mine["archived"] = True
                else:
                    mine.pop("archived", None)
        was, d["filming"] = d["filming"], film
        new = film is not None and film != was
        if new and film is not None:
            d["current"] = (self.by_studio(film["project"]) or {}).get("id", UNSORTED)
        self._save()
        return new

    def link(self, pid: str, sid: str) -> None:
        """A project made here has been made in Studio too."""
        project = self.get(pid)
        if project is not None and not self.read_only:
            project["studio"] = sid
            project.setdefault("parts", [])
            self._save()

    def _free_name(self, name: str, but: dict[str, Any] | None = None) -> str:
        """Two of Studio's may be called the same. Here each name is one project's."""
        taken = {p["name"].casefold() for p in self.data["projects"] if p is not but}
        free, n = name, 1
        while free.casefold() in taken:
            n += 1
            free = f"{name[:75]} {n}"
        return free

    @property
    def filming(self) -> dict[str, Any] | None:
        """The part being filmed now: {project, part, from, until}, by Studio's ids."""
        film = _film(self.data["filming"])
        project = self.by_studio(film["project"]) if film else None
        if film is None or project is None or self.wall() * 1000 >= film["until"] or self.part(project["id"], film["part"]) is None:
            return None
        return film

    def filmed_for(self) -> dict[str, Any] | None:
        """What a recording begun now says about itself: the part it is for, and which press of Film this."""
        film = self.filming
        if film is None:
            return None
        project = self.by_studio(film["project"]) or {}
        part = self.part(project.get("id"), film["part"]) or {}
        return {"project": film["project"], "part": film["part"], "project_name": project.get("name", ""),
                "part_name": part.get("name", ""), "from": film["from"]}

    def parts_with(self, ref: object) -> list[tuple[str, str]]:
        """Which parts have a script: [(Studio's id of the project, the part's)]."""
        place = _ref(ref)
        return [(str(p["studio"]), x["id"]) for p in self.data["projects"] if p.get("studio")
                for x in p.get("parts") or [] if place is not None and _ref(x.get("script")) == place]

    def make(self, name: object) -> str | None:
        """A new project's id; one of that name already there is that one."""
        name = _named(name)
        if not name or self.read_only:
            return None
        there = self.named(name)
        if there is not None:
            return str(there["id"])
        made = self._add(name)
        self._save()
        return str(made["id"])

    def _add(self, name: str) -> dict[str, Any]:
        # Its folder on Drive and the computer: the name it was made with, whatever it is called later
        used = {str(p.get("folder") or "").casefold() for p in self.data["projects"]}
        folder, n = name, 1
        while folder.casefold() in used:
            n += 1
            folder = f"{name} {n}"
        made = {"id": self._new_id(), "name": name, "folder": folder, "made": round(self.wall())}
        self.data["projects"].append(made)
        return made

    def _new_id(self) -> str:
        taken = {x["id"] for x in self.data["projects"] + self.data["groups"]}
        while (new := secrets.token_hex(4)) in taken:
            pass
        return new

    # ---- folders of projects, one deep: only how the list is laid out

    def group(self, gid: object) -> dict[str, Any] | None:
        return next((g for g in self.data["groups"] if g["id"] == gid), None)

    def make_group(self, name: object) -> str | None:
        name = _named(name)
        if not name or self.read_only:
            return None
        there = next((g for g in self.data["groups"] if g["name"].casefold() == name.casefold()), None)
        if there is None:
            there = {"id": self._new_id(), "name": name}
            self.data["groups"].append(there)
            self._save()
        return str(there["id"])

    def rename_group(self, gid: str, name: object) -> bool:
        group, name = self.group(gid), _named(name)
        if self.read_only or group is None or not name or any(
                g is not group and g["name"].casefold() == name.casefold() for g in self.data["groups"]):
            return False
        group["name"] = name
        self._save()
        return True

    def remove_group(self, gid: str) -> bool:
        """The projects in it stay, in no folder."""
        group = self.group(gid)
        if self.read_only or group is None:
            return False
        self.data["groups"].remove(group)
        for project in self.data["projects"]:
            if project.get("group") == gid:
                del project["group"]
        self._save()
        return True

    def put_in_group(self, pid: str, gid: str) -> bool:
        """Into a folder of projects, or out of them all (""). The Archive is one: a project keeps its own folder while it is there."""
        project = self.get(pid)
        if self.read_only or project is None or (gid and gid != ARCHIVE and self.group(gid) is None):
            return False
        if gid == ARCHIVE:
            project["archived"] = True
        elif project.pop("archived", None) and not gid:
            pass                            # brought back: to the folder it was in
        elif gid:
            project["group"] = gid
        else:
            project.pop("group", None)
        self._save()
        return True

    def put_away(self) -> int:
        """
        Once, when Studio's projects first arrive: the projects made
        here before, which Studio doesn't have, go into the Archive
        (Suhail, 26 Dec 2026). Not the one in use. Nothing in them
        changes, and each can be brought back. How many went.
        """
        d = self.data
        if self.read_only or d.get("put_away") or not any(p.get("studio") for p in d["projects"]):
            return 0
        old = [p for p in d["projects"] if not p.get("studio") and not p.get("archived") and p["id"] != d["current"]]
        for project in old:
            project["archived"] = True
        d["put_away"] = True
        self._save()
        return len(old)

    def state(self) -> dict[str, Any]:
        """What the screens show."""
        film = self.filming
        return {"filming": {**film, "in": (self.by_studio(film["project"]) or {}).get("id")} if film else None,
                "current": self.current, "problem": self.problem, "readOnly": self.read_only,
                "projects": [{"id": p["id"], "name": p["name"],
                              "group": ARCHIVE if p.get("archived") else p.get("group", "") if self.group(p.get("group")) else "",
                              **({"archived": True} if p.get("archived") else {}),
                              **({"studio": p["studio"], "parts": p.get("parts") or []} if p.get("studio") else {})}
                             for p in self.data["projects"]],
                # The Archive is shown as a folder of projects, last, that can't be renamed or removed
                "groups": [*(dict(g) for g in self.data["groups"]),
                           *([{"id": ARCHIVE, "name": "Archive", "archive": True}] if self.data["projects"] else [])],
                "unmatched": self.unmatched()}

    def rename(self, pid: str, name: object) -> bool:
        """Its id and its folder stay as they are."""
        project, name = self.get(pid), _named(name)
        same = self.named(name)
        if self.read_only or project is None or not name or (same is not None and same["id"] != pid):
            return False
        project["name"] = name
        self._save()
        return True

    def remove(self, pid: str) -> dict[str, Any] | None:
        """Take a project away: what was in it is Unsorted. What put_back() needs to undo it."""
        project = self.get(pid)
        if self.read_only or project is None:
            return None
        d = self.data
        held = {"project": project, "at": d["projects"].index(project), "current": d["current"] == pid,
                "scripts": {k: v for k, v in d["scripts"].items() if v.get("project") == pid},
                "recordings": [s for s, p in d["recordings"].items() if p == pid]}
        d["projects"].remove(project)
        if project.get("studio"):
            d["let_go"].append(project["studio"])
        for key in held["scripts"]:
            del d["scripts"][key]
        for stamp in held["recordings"]:
            del d["recordings"][stamp]
        if held["current"]:
            d["current"] = UNSORTED
        self._save()
        return held

    def put_back(self, held: dict[str, Any]) -> bool:
        """Undo remove(). Whatever has been put in another project since stays there."""
        project, d = held["project"], self.data
        if self.read_only or self.get(project["id"]) is not None:
            return False
        if self.named(project["name"]) is not None:
            project = {**project, "name": f"{project['name']} (put back)"}
        d["projects"].insert(held["at"], project)
        d["let_go"] = [sid for sid in d["let_go"] if sid != project.get("studio")]
        there = {self._place(e) for e in d["scripts"].values()}
        for key, entry in held["scripts"].items():
            if self._place(entry) not in there:
                d["scripts"][key] = entry
        for stamp in held["recordings"]:
            d["recordings"].setdefault(stamp, project["id"])
        if held["current"] and d["current"] == UNSORTED:
            d["current"] = project["id"]
        self._save()
        return True

    # ----------------------------------------------------------- recordings

    def of_recording(self, stamp: object) -> str:
        pid = self.data["recordings"].get(str(stamp), UNSORTED)
        return pid if self.get(pid) else UNSORTED

    def put_recording(self, stamp: str, pid: str) -> bool:
        if self.read_only or (pid != UNSORTED and self.get(pid) is None):
            return False
        if pid == UNSORTED:
            self.data["recordings"].pop(stamp, None)
        else:
            self.data["recordings"][stamp] = pid
        self._save()
        return True

    # -------------------------------------------------------------- scripts

    @staticmethod
    def _place(entry: dict[str, Any]) -> tuple[str, str]:
        return str(entry.get("source") or ""), str(entry["filename"])

    def _file(self, place: tuple[str, str]) -> Path | None:
        root = self.roots().get(place[0])
        return root / place[1] if root is not None else None

    def _text(self, path: Path) -> str | None:
        """A mark of a file's text (its line endings apart), worked out again only once the file has changed."""
        try:
            st = path.stat()
            key = (str(path), st.st_mtime_ns, st.st_size)
            if key not in self._texts:
                if len(self._texts) > 5000:
                    self._texts.clear()
                self._texts[key] = hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()[:32]
            return self._texts[key]
        except OSError:
            return None

    @staticmethod
    def _number(path: Path) -> int:
        """The disk's own number for a file: it stays when the file is renamed, moved or written in (and can be used again)."""
        try:
            return path.stat().st_ino
        except OSError:
            return 0

    def _drive_id(self, place: tuple[str, str]) -> str:
        if place[0] != "extras":
            return ""
        return next((fid for fid, path in (self.drive_ids() or {}).items() if path == place[1]), "")

    def _key(self, place: tuple[str, str]) -> str | None:
        """The label of the script that is at a place now."""
        fid = self._drive_id(place)
        if fid:
            return f"drive:{fid}" if f"drive:{fid}" in self.data["scripts"] else None
        return next((k for k, e in self.data["scripts"].items()
                     if self._place(e) == place and not e.get("lost") and not k.startswith("drive:")), None)

    def of_script(self, ref: object) -> str:
        place = _ref(ref)
        key = self._key(place) if place else None
        pid = self.data["scripts"][key].get("project") if key else UNSORTED
        return str(pid) if self.get(pid) else UNSORTED

    def put_script(self, ref: object, pid: str, by: str = "") -> bool:
        place = _ref(ref)
        path = self._file(place) if place else None
        if self.read_only or place is None or path is None or (pid != UNSORTED and self.get(pid) is None):
            return False
        key = self._key(place)
        if pid == UNSORTED:
            if key:
                del self.data["scripts"][key]
        else:
            text = self._text(path)
            if text is None:
                return False
            fid = self._drive_id(place)
            key = f"drive:{fid}" if fid else key or secrets.token_hex(6)
            self.data["scripts"][key] = {"source": place[0], "filename": place[1], "text": text, "file": self._number(path), "project": pid,
                                         **({"by": by} if by else {})}
        # Put somewhere by hand: a label this place lost earlier is settled
        for old in [k for k, e in self.data["scripts"].items() if e.get("lost") and self._place(e) == place]:
            del self.data["scripts"][old]
        self._save()
        return True

    def scripts_in(self, pid: object) -> list[tuple[str, Path]]:
        """A project's scripts: [(its label, which a new name doesn't change, its file as it is now)]."""
        found = []
        for key, entry in self.data["scripts"].items():
            path = None if entry.get("lost") or entry.get("project") != pid else self._file(self._place(entry))
            if path is not None and path.is_file():
                found.append((key, path))
        return found

    def moved(self, old: object, new: object) -> None:
        """The app itself renamed or moved a script."""
        was, now = _ref(old), _ref(new)
        key = self._key(was) if was else None
        if key and now:
            self.data["scripts"][key].update(source=now[0], filename=now[1])
            self._save()

    def edited(self, ref: object) -> None:
        """The app itself wrote a script: it is known by its new text."""
        place = _ref(ref)
        key = self._key(place) if place else None
        path = self._file(place) if place else None
        text = self._text(path) if key and path else None
        if key and text and self.data["scripts"][key].get("text") != text:
            self.data["scripts"][key]["text"] = text
            self._save()

    def deleted(self, ref: object) -> str:
        """The app itself deleted a script. The project it was in, for Undo."""
        pid = self.of_script(ref)
        if pid:
            self.put_script(ref, UNSORTED)
        return pid

    def follow(self) -> None:
        """
        Look where every labelled script is now. Called whenever the list
        of scripts is made, so it is quick while nothing has moved.
        """
        entries, now = self.data["scripts"], self.clock()
        if not entries or self.read_only:
            return
        roots = {source: root for source, root in self.roots().items() if root is not None and root.is_dir()}
        drive = self.drive_ids()
        astray: list[str] = []
        for key, e in entries.items():
            root = roots.get(e.get("source") or "")
            if root is None:
                continue                                # the folder isn't there at all: say nothing about what is in it
            if key.startswith("drive:"):
                path = (drive or {}).get(key[6:])
                if path:
                    e["filename"] = path
                    e.pop("lost", None)
                elif drive is not None:                 # gone from Drive (or not listed just now): its id says when it is back
                    e.setdefault("lost", round(self.wall()))
                continue
            path, was = root / e["filename"], self._missing.get(key)
            text = self._text(path) if path.is_file() else None
            if text is None:
                if path.is_file():
                    continue                            # there, but it can't be read just now
                if not e.get("lost"):
                    self._missing.setdefault(key, now)
                astray.append(key)
                continue
            back = not e.get("lost") if was is None else now - was <= BLINK_S
            if text == e.get("text") or (back and not self._took_its_name(e, path, roots, drive)):
                self._missing.pop(key, None)
                e.update(text=text, file=self._number(path))
                e.pop("lost", None)
            else:
                astray.append(key)
        if astray:
            self._find(astray, roots, drive)
        self._save()

    def _loose(self, source: str, roots: dict[str, Path], drive: dict[str, str] | None) -> Iterable[tuple[str, str]]:
        """The scripts of a source that have no label."""
        root = roots[source]
        labelled = {self._place(e) for k, e in self.data["scripts"].items() if not e.get("lost")}
        drives = set((drive or {}).values()) if source == "extras" else set()
        for path in root.rglob("*.md"):
            rel = path.relative_to(root)
            if any(part.startswith(".") for part in rel.parts) or rel.as_posix() in drives:
                continue
            if (source, rel.as_posix()) not in labelled:
                yield source, rel.as_posix()

    def _took_its_name(self, entry: dict[str, Any], path: Path, roots: dict[str, Path], drive: dict[str, str] | None) -> bool:
        """Another script is where this one was, and this one, its text and its place on the disk the same, is elsewhere."""
        if self._number(path) == entry.get("file"):
            return False
        source = str(entry.get("source") or "")
        return any(self._number(roots[source] / name) == entry.get("file") and self._text(roots[source] / name) == entry.get("text")
                   for _, name in self._loose(source, roots, drive))

    def _find(self, astray: list[str], roots: dict[str, Path], drive: dict[str, str] | None) -> None:
        entries = self.data["scripts"]
        new = [key for key in astray if not entries[key].get("lost")]
        for key in new:                                 # none of them holds its old place while they are looked for
            entries[key]["lost"] = round(self.wall())
        places: dict[tuple[str, str], list[str]] = {}
        for source in {str(entries[k].get("source") or "") for k in astray}:
            for _, name in self._loose(source, roots, drive):
                places.setdefault((source, self._text(roots[source] / name) or ""), []).append(name)

        # The same text, and either the same file on the disk (renamed or moved) or the same name (copied there)
        could: dict[str, list[str]] = {}
        for key in astray:
            e = entries[key]
            root = roots[str(e.get("source") or "")]
            same = places.get((str(e.get("source") or ""), str(e.get("text"))), [])
            itself = [n for n in same if self._number(root / n) == e.get("file")]
            could[key] = itself or [n for n in same if Path(n).name == Path(e["filename"]).name]
        for key in astray:
            e = entries[key]
            source = str(e.get("source") or "")
            if len(could[key]) == 1 and not any(could[key][0] in could[k] for k in astray
                                                if k != key and str(entries[k].get("source") or "") == source):
                e.update(filename=could[key][0], file=self._number(roots[source] / could[key][0]))
                e.pop("lost", None)
                self._missing.pop(key, None)
            elif key in new:
                logger.warning("Projects: a script can't be matched (%d files it could be): it is in Unsorted", len(could[key]))

    def unmatched(self) -> list[dict[str, str]]:
        """The labels whose script can't be found: what it was called, and its project."""
        return [{"key": k, "name": Path(e["filename"]).stem, "project": str(e.get("project") or "")}
                for k, e in self.data["scripts"].items() if e.get("lost") and self.get(e.get("project"))]

    def let_go(self, key: str) -> None:
        """Told which it was, or that it was deleted: the label isn't looked for any more."""
        if not self.read_only and self.data["scripts"].get(key, {}).get("lost"):
            del self.data["scripts"][key]
            self._save()

    # ------------------------------------------- folders, turned into projects

    def _in_folders(self, recordings: Iterable[dict[str, Any]]) -> dict[str, Any]:
        """What each folder of saved scripts holds now: its scripts, and the recordings made of them."""
        root = self.roots().get("saved")
        folders: dict[str, dict[str, list[str]]] = {}
        if root is not None and root.is_dir():
            for folder in sorted(d for d in root.iterdir() if d.is_dir() and not d.name.startswith(".")):
                folders[folder.name] = {"scripts": sorted(f"{folder.name}/{f.name}" for f in folder.glob("*.md") if f.is_file()),
                                        "recordings": []}
        for r in recordings:
            place = _ref(r.get("script"))
            if place and place[0] == "saved" and "/" in place[1]:
                name = place[1].split("/", 1)[0]
                if name in folders:
                    folders[name]["recordings"].append(str(r["stamp"]))
        return folders

    def folders_plan(self, recordings: Iterable[dict[str, Any]]) -> dict[str, Any]:
        """What from_folders() would do, in numbers only."""
        folders = self._in_folders(recordings)
        turned = [v for k, v in folders.items() if k.casefold() != NOT_A_PROJECT]
        rest = [v for k, v in folders.items() if k.casefold() == NOT_A_PROJECT]
        return {"projects": len(turned), "scripts": sum(len(v["scripts"]) for v in turned),
                "recordings": sum(len(v["recordings"]) for v in turned),
                "freestyles left in Unsorted": sum(len(v["scripts"]) for v in rest)}

    def from_folders(self, recordings: Iterable[dict[str, Any]]) -> bool:
        """
        Once: each folder of saved scripts becomes a project of its name.
        How it was is written down first; no file is touched.
        """
        if self.read_only or self.data["folders"] is not None:
            return False
        folders = self._in_folders(recordings)
        turned = {k: v for k, v in folders.items() if k.casefold() != NOT_A_PROJECT}
        if turned:
            try:
                self.folder.mkdir(parents=True, exist_ok=True)
                write_safely(self.folder / BEFORE, json.dumps({"at": round(self.wall()), "folders": folders,
                                                               "projects": self.data}, ensure_ascii=False, indent=1))
            except OSError as e:
                logger.warning("Projects: folders left as they are, how they were couldn't be kept: %s", e)
                return False
        made = []
        for name, held in turned.items():
            new = self.named(name) is None
            pid = self.make(name)
            if pid is None:
                continue
            if new:
                made.append(pid)
            for filename in held["scripts"]:
                if not self.of_script({"source": "saved", "filename": filename}):
                    self.put_script({"source": "saved", "filename": filename}, pid, by="folders")
            for stamp in held["recordings"]:
                self.data["recordings"].setdefault(stamp, pid)
        self.data["folders"] = {"state": "done", "at": round(self.wall()), "projects": made,
                                "recordings": sorted(s for v in turned.values() for s in v["recordings"])}
        self._save()
        return True

    def undo_folders(self) -> bool:
        """
        Take back what from_folders() did, and don't do it again. What has
        been put in a project by hand since stays, and so does its project.
        """
        done = self.data["folders"]
        if self.read_only or not isinstance(done, dict) or done.get("state") != "done":
            return False
        d, made = self.data, set(done.get("projects") or [])
        d["scripts"] = {k: e for k, e in d["scripts"].items() if e.get("by") != "folders"}
        for stamp in done.get("recordings") or []:
            if d["recordings"].get(stamp) in made:
                del d["recordings"][stamp]
        used = {e.get("project") for e in d["scripts"].values()} | set(d["recordings"].values())
        d["projects"] = [p for p in d["projects"] if p["id"] not in made or p["id"] in used]
        d["current"] = self.current
        d["folders"] = {"state": "undone", "at": round(self.wall())}
        self._save()
        return True
