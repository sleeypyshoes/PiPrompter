"""
shoot.json: the index of a shoot folder that the suite's apps share
(GORILLAGEAR Studio). It says which folder is which camera, which
takes and sessions are in it and where, and copies nothing of what is
in them: the script and what was said are never in it.

Any app may add to it, one at a time (safefile.locked). What this one
doesn't know is kept as it is, it is saved in one step, and one made
by a newer version is left alone.
"""

from __future__ import annotations

import contextlib
import json
import uuid
from datetime import datetime
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from . import __version__
from .safefile import free_path, locked, write_safely

NAME = "shoot.json"
VERSION = 1
NEWER = "Made by a newer version, please update"


def inside(root: Path, said: Any) -> Path | None:
    """A path from a shoot.json, as a path here: None if it leads out of the folder."""
    if not isinstance(said, str) or not said or "\\" in said or PurePosixPath(said).is_absolute() or PureWindowsPath(said).drive:
        return None
    base = root.resolve()
    path = (base / said).resolve()
    return path if path == base or base in path.parents else None


def load(root: Path) -> dict[str, Any] | None:
    """The folder's index ({} if there is none), or None if it is there and can't be read. Raises ValueError for a newer version's."""
    try:
        text = (root / NAME).read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError):
        return None
    try:
        found = json.loads(text)
    except ValueError:
        return None
    if not isinstance(found, dict) or found.get("format") != "shoot":
        return None
    version = found.get("version")
    if not isinstance(version, int) or isinstance(version, bool) or version > VERSION:
        raise ValueError(NEWER)
    return found


def _joined(was: Any, new: list[dict[str, Any]], *keys: str) -> list[Any]:
    """A list with ours put in: over the entry with the same value for any of `keys`, keeping its id and what else is in it."""
    out = list(was) if isinstance(was, list) else []
    for entry in new:
        at = next((n for key in keys for n, old in enumerate(out) if isinstance(old, dict) and old.get(key) == entry.get(key)), None)
        if at is None:
            out.append(entry)
        else:
            out[at] = {**out[at], **entry, "id": out[at].get("id", entry.get("id"))}
    return out


def write(root: Path, name: str, began: float | None, fps: float, devices: list[dict[str, Any]],
          takes: list[dict[str, Any]], sessions: list[str], clocks: dict[str, int] | None = None, part: dict[str, str] | None = None) -> str:
    """Write the index, or add to the one that is there. `began`: seconds since 1970. Returns what to tell the person ("" if all is well)."""
    try:
        with locked(root / NAME):
            return _add(root, name, began, fps, devices, takes, sessions, clocks, part)
    except OSError as e:
        return f"{NAME} couldn't be written ({e.strerror or e})"


def _add(root: Path, name: str, began: float | None, fps: float, devices: list[dict[str, Any]],
         takes: list[dict[str, Any]], sessions: list[str], clocks: dict[str, int] | None, part: dict[str, str] | None) -> str:
    """write, with the file locked: it is read, added to and replaced with no other app in between."""
    try:
        was = load(root)
    except ValueError as e:
        return f"{NAME} was left as it is. {e}"
    said = ""
    if was is None:         # there, and no index we can read: kept, under another name
        aside = free_path(root / "shoot (not read).json")
        try:
            (root / NAME).rename(aside)
        except OSError as e:
            return f"{NAME} can't be read and was left as it is ({e.strerror or e})"
        was, said = {}, f"The {NAME} here couldn't be read: a new one was made, and it was kept as {aside.name}"
    started = None if began is None else {"at": datetime.fromtimestamp(began).astimezone().isoformat(timespec="milliseconds"), "ts": round(began * 1000)}
    whole = {**was, "format": "shoot", "version": VERSION}
    for key, value in (("id", str(uuid.uuid4())), ("name", name), ("started", started), ("fps", int(fps) if float(fps).is_integer() else fps),
                       ("for", part or None), ("made_by", {"app": "piprompter", "version": __version__})):
        if value is not None:
            whole.setdefault(key, value)        # whoever made the folder said it first
    whole["clocks"] = {**(was["clocks"] if isinstance(was.get("clocks"), dict) else {}), **(clocks or {})}
    whole["devices"] = _joined(was.get("devices"), devices, "folder", "id")
    whole["takes"] = _joined(was.get("takes"), takes, "id")
    old = was["sessions"] if isinstance(was.get("sessions"), list) else []
    whole["sessions"] = [*old, *(s for s in sessions if s not in old)]
    write_safely(root / NAME, json.dumps(whole, indent=2, ensure_ascii=False))
    return said


def renamed(root: Path, name: str) -> None:
    """The shoot has another name, given before anything was made in its folder."""
    with contextlib.suppress(OSError, ValueError), locked(root / NAME):
        was = load(root)
        if was:
            write_safely(root / NAME, json.dumps({**was, "name": name}, indent=2, ensure_ascii=False))


def index(root: Path, name: str, session: dict[str, Any], spoken: list[dict[str, Any]], cameras: list[dict[str, Any]],
          clocks: dict[str, int] | None = None) -> str:
    """
    The index of a session folder this app has made. session: the
    session file; spoken: its takes; cameras: its devices ({id, kind,
    name, folder}). The rest is found in the folder.
    """
    from .conform.cli import places
    where = places(root)

    def rel(path: Path) -> str:
        return path.relative_to(root).as_posix()
    began = [m["started"] for m in session.get("masters") or [] if isinstance(m, dict) and isinstance(m.get("started"), (int, float))] \
        or [t["at"] for t in spoken if isinstance(t.get("at"), (int, float))]
    devices = list(cameras)
    if where["audio"].is_dir() and any(where["audio"].rglob("*.wav")):
        devices.append({"id": "prompter-mic", "kind": "recorder", "name": "Prompter mic", "folder": rel(where["audio"])})
    logs = sorted((where["session"] / "takes").glob("*.json"))
    takes = [{"id": p.stem, "name": name if len(logs) == 1 else f"{name} {n}", "log": rel(p)} for n, p in enumerate(logs, start=1)]
    return write(root, name, min(began, default=None), session.get("fps") or 25, devices, takes,
                 [rel(p) for p in sorted(where["session"].glob("session_*.json"))], clocks, filmed_for(session))


def filmed_for(session: dict[str, Any]) -> dict[str, str] | None:
    """Which part of Studio's running order a session was filmed for, if any: how Studio puts it in its place, on any machine."""
    said = session.get("for")
    if not isinstance(said, dict) or not said.get("project") or not said.get("part"):
        return None
    return {key: str(said.get(key) or "") for key in ("project", "part", "project_name", "part_name")}
