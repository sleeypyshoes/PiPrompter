"""
Which Google Drive scripts have been brought into the scripts here.

Every script in the Drive folder has a copy here (drive_sync.py), but only
the imported ones are in the lists; the rest are in the import list alone.
An imported script goes on following Drive. Nothing here writes to Drive.

One that is edited here becomes a script of the user's own, `mine`, and
stands in the list for the Drive one. `base` marks the Drive text it was
made from: once Drive's text is another, both have been changed and the
user is asked which to use. Neither is ever written over.

Kept in a file of its own beside the projects: a version from before
imports never opens it.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from .safefile import clear_parts, write_safely

logger = logging.getLogger(__name__)

FILE = "drive-imports.json"
VERSION = 1


def mark(text: str) -> str:
    """A mark of a script's text, its line endings and the space around it apart."""
    return hashlib.sha256(text.replace("\r\n", "\n").strip().encode("utf-8")).hexdigest()[:32]


class DriveImports:
    def __init__(self, folder: Path | str, wall: Callable[[], float] = time.time) -> None:
        self.folder, self.wall = Path(folder), wall
        self.read_only = False
        self.settled = False            # False until the scripts already in use have been looked for, once
        self.scripts: dict[str, dict[str, Any]] = {}
        self._load()

    def _load(self) -> None:
        clear_parts(self.folder, (FILE,))
        path = self.folder / FILE
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or not isinstance(data.get("scripts"), dict):
                raise ValueError("not a list of imports")
        except FileNotFoundError:
            return
        except OSError as e:
            logger.warning("Drive imports can't be read: %s", e)
            self.read_only = True       # not damaged as far as anybody knows: not to be written over
            return
        except ValueError as e:
            # The scripts in a project or with a recording are found again (settle); the file is kept to look at
            logger.warning("Drive imports are damaged: %s", e)
            try:
                path.replace(self.folder / f"{path.stem}.damaged-{int(self.wall())}.json")
            except OSError:
                self.read_only = True
            return
        self.scripts = {str(k): v for k, v in data["scripts"].items() if isinstance(v, dict) and v.get("filename")}
        self.settled = True
        self.read_only = not isinstance(data.get("version"), int) or data["version"] > VERSION

    def save(self) -> bool:
        if self.read_only:
            return False
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            write_safely(self.folder / FILE, json.dumps({"version": VERSION, "scripts": self.scripts}, ensure_ascii=False, indent=1))
        except OSError as e:
            logger.warning("Drive imports couldn't be saved: %s", e)
            return False
        return True

    def settle(self, used: Iterable[str], paths: dict[str, str]) -> None:
        """Once: the Drive scripts that are in a project or have a recording stay in the lists."""
        if self.settled or self.read_only:
            return
        for fid in used:
            if fid in paths:
                self.scripts.setdefault(fid, {"filename": paths[fid], "at": round(self.wall())})
        self.settled = self.save()

    def add(self, fid: str, filename: str) -> bool:
        if self.read_only or fid in self.scripts:
            return False
        self.scripts[fid] = {"filename": filename, "at": round(self.wall())}
        if not self.save():
            del self.scripts[fid]
            return False
        return True

    def drop(self, fid: str) -> dict[str, Any] | None:
        """Out of the lists. What restore() needs to undo it."""
        if self.read_only or fid not in self.scripts:
            return None
        held = self.scripts.pop(fid)
        if not self.save():
            self.scripts[fid] = held
            return None
        return held

    def restore(self, fid: str, held: dict[str, Any]) -> bool:
        if self.read_only or fid in self.scripts:
            return False
        self.scripts[fid] = held
        return self.save()

    def edited(self, fid: str, mine: str, base: str, recordings: list[str]) -> None:
        """It has been edited here: `mine` stands for it, with the recordings that were its."""
        if fid in self.scripts and not self.read_only:
            self.scripts[fid].update(mine=mine, base=base, recordings=recordings)
            self.save()

    def of_mine(self, filename: str) -> str | None:
        """The Drive script that a saved script was made from by editing it."""
        return next((fid for fid, e in self.scripts.items() if e.get("mine") == filename), None)

    def moved(self, old: str, new: str) -> None:
        """A saved script was renamed or moved here."""
        fid = self.of_mine(old)
        if fid and not self.read_only:
            self.scripts[fid]["mine"] = new
            self.save()
