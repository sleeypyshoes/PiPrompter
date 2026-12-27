"""
A finished session, handed to a computer on the same network.

The prompter lists what a recording's session is made of (the edit,
then the proxies, then the clips: the order Drive is sent in, and laid
out the same way) and serves each file. The computer's side is
`autocue.conform.pull`, which fetches them into a folder ready to edit
in. Nothing here needs the internet.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from . import projectfolder, suite, takelogs
from .safefile import LOCK

HERE_ONLY = ("jobs.json",)      # how far the work here is: nothing to the computer it is sent to
DEFAULTS: dict[str, object] = {"on": True, "to": "", "clips": True, "proxies": True}


def settings(saved: object) -> dict[str, object]:
    """What is saved, made whole and of the right kinds."""
    saved = saved if isinstance(saved, dict) else {}
    return {"on": bool(saved.get("on", True)), "to": str(saved.get("to") or "")[:80],
            "clips": bool(saved.get("clips", True)), "proxies": bool(saved.get("proxies", True))}


def files(session: Path, footage: Path | None = None, clips: bool = True, proxies: bool = True) -> list[tuple[str, Path]]:
    """
    Every file of a session as (where it goes in the folder, where it is
    here): the small ones first, so an editor can begin before the clips
    have arrived. The prompter's own copies of the sound (Session/run_*.wav)
    is left out, as it is from Drive: the edit uses the copies in Audio.
    Clips that lie in the shoot folder keep the folders they have there;
    ones kept apart from it are put in it as Drive has them.
    """
    from .conform.cameras import layout
    from .conform.cli import places
    from .deliver import OWN_COPIES
    found: dict[str, Path] = {}
    within = footage is not None and session in footage.parents

    def add(folder: Path, under: str) -> None:
        if not folder.is_dir():
            return
        for path in sorted(p for p in folder.rglob("*") if p.is_file()):
            inside = path.relative_to(folder)
            if path.name.endswith((".part", LOCK)) or path.name in HERE_ONLY and len(inside.parts) == 1:
                continue
            if within and footage in path.parents:
                continue                                # the clips come last, and only if they are wanted
            if not under and inside.parts[:-1][-1:] == ("Session",) and path.name.startswith(OWN_COPIES):
                continue
            found.setdefault("/".join(([under] if under else []) + list(inside.parts)), path)

    add(session, "")
    if footage is not None and footage.is_dir():
        # Each camera's clips in its own folder, where there are several (conform/cameras.py)
        clips_in = places(session)["footage"].relative_to(session).as_posix()
        filed = layout(footage)
        for wanted, proxy in ((proxies, True), (clips, False)):
            for item in filed:
                if wanted and item.proxy == proxy:
                    where = item.path.relative_to(footage).as_posix() if within else "/".join(filter(None, [item.into, item.path.name]))
                    found.setdefault(f"{clips_in}/{where}", item.path)
    return list(found.items())


def find(session: Path, footage: Path | None, wanted: str, clips: bool = True, proxies: bool = True) -> Path | None:
    """The file a computer asked for by its place in the folder: only ever one that is listed."""
    return next((path for inside, path in files(session, footage, clips, proxies) if inside == wanted), None)


STAMP = re.compile(r"\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}")
RAW_CLIPS = "Footage"       # where the clips it has already are listed, whatever their folder is called here


def raw(folder: Path, stamp: str, footage: Path | None = None) -> list[tuple[str, Path]]:
    """
    A recording whose edit isn't made, as it lies in the prompter's own folder, for a computer that takes it over
    and does the rest: its lines, its sound, multicam's logs of its takes (which camera rolled when, and every live
    cut), any clips it has already, and its session file last. A recording is one once its session file is there, so
    one that came across in part is no recording yet, and is carried on with. [] if it isn't one here.
    """
    session = folder / f"session_{stamp}.json"
    if not STAMP.fullmatch(stamp) or not session.is_file():
        return []
    found: list[tuple[str, Path]] = []
    for name in (f"lines_{stamp}.jsonl", f"cutlist_{stamp}.csv"):
        if (folder / name).is_file():
            found.append((name, folder / name))
    sound = folder / f"audio_{stamp}"
    if sound.is_dir():
        found += [(f"{sound.name}/{p.relative_to(sound).as_posix()}", p) for p in sorted(sound.rglob("*"))
                  if p.is_file() and not p.name.endswith((".part", LOCK))]
    found += [(f"{takelogs.FOLDER}/{p.name}", p) for p in takelogs.held(folder / takelogs.FOLDER, _takes(session))]
    if footage is not None and footage.is_dir():
        found += [(f"{RAW_CLIPS}/{p.relative_to(footage).as_posix()}", p) for p in sorted(footage.rglob("*"))
                  if p.is_file() and not p.name.endswith((".part", LOCK))]
    return [*found, (session.name, session)]


def _takes(session: Path) -> list[str]:
    try:
        about = json.loads(session.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return takelogs.ids(about.get("events") or []) if isinstance(about, dict) else []


def raw_about(folder: Path, stamp: str) -> dict[str, Any]:
    """What goes with an unfinished recording's files: what it was filmed for, and how far apart the clocks were at its takes."""
    session = folder / f"session_{stamp}.json"
    try:
        about = json.loads(session.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        about = {}
    about = about if isinstance(about, dict) else {}
    said = suite.read(folder / takelogs.FOLDER / takelogs.CLOCKS)
    clocks = {t: said[t] for t in _takes(session) if isinstance(said.get(t), dict)}
    return {"name": str(about.get("name") or "Untitled"), "takes": about.get("takes") or 0,
            **({"for": about["for"]} if isinstance(about.get("for"), dict) else {}), **({"clocks": clocks} if clocks else {})}


def find_raw(folder: Path, stamp: str, footage: Path | None, wanted: str) -> Path | None:
    """A file of an unfinished recording that a computer asked for by its place: only ever one that is listed."""
    return next((path for inside, path in raw(folder, stamp, footage) if inside == wanted), None)


def extras(media: Path) -> list[dict[str, Any]]:
    """
    What a project's own folder holds beside its recordings, for a computer that fetches the whole project: the
    copies of its scripts and Studio's Ready to edit. [{"id", "name", "folder", "files": [(where it goes in the
    project's folder, where it is here)]}], one for each project's folder, with or without such files.
    """
    found = []
    for folder in projectfolder.projects(media):
        about = projectfolder.about(folder)
        listed: list[tuple[str, Path]] = []
        for under in (projectfolder.SCRIPTS, projectfolder.EDIT):
            if (folder / under).is_dir():
                for path in sorted(p for p in (folder / under).rglob("*") if p.is_file()):
                    if path.name.endswith((".part", LOCK)) or path.name == projectfolder.LISTED:
                        continue        # which copy follows which script is this machine's own business
                    listed.append(("/".join([under, *path.relative_to(folder / under).parts]), path))
        found.append({"id": about["id"], "name": about["name"], "folder": folder.name, "files": listed})
    return found


def find_extra(media: Path, project: str, wanted: str) -> Path | None:
    """A project's script or edit that a computer asked for by its place: only ever one that is listed."""
    return next((path for e in extras(media) if e["id"] == project for inside, path in e["files"] if inside == wanted), None)
