"""
The shoot folder of a recording: sessions/<date time name>/, laid out as
the suite's apps agree (conform/cli.py, places). It is made as soon as a
session ends, before there is an edit, so that the clips can be brought
straight into it and any other app finds the shoot whole.

    Footage/            the clips, a folder for each camera
    Misc/Session/       the session files, and multicam's logs of its takes
    shoot.json          its index (shoot.py)
    jobs.json           how far the work on it is (jobslist.py)
"""

from __future__ import annotations

import contextlib
import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import shoot, storage, takelogs


def called(stamp: str, name: str) -> tuple[str, str]:
    """(What its folder is called, what its files are called) for a recording of that stamp and name."""
    from .conform.cli import title
    plain = title({"name": name}, Path(".")) if re.sub(r'[<>:"/\\|?*\x00-\x1f .]', "", name) else "Untitled"
    when = re.match(r"(\d{4}-\d\d-\d\d)_(\d\d)-(\d\d)", stamp)
    return (f"{when.group(1)} {when.group(2)}{when.group(3)} {plain}" if when else f"{stamp} {plain}"), plain


TAKE = re.compile(r"Take (\d{1,4}) \(.+\)")


def take(edits: Path, stamp: str, root: Path | None = None) -> str | None:
    """
    What a recording's folder is called in a part's folder of a project laid out with Recordings (Suhail, 28 Dec
    2026: "name things the way he does"): "Take 2 (28 Dec 2026)", the part's next. Its part and its project are the
    folders above it, so the name needn't say them. root: the folder it has, whose take it keeps. None: `edits` is no
    such part's folder (the sessions folder, what is in no part yet, a project laid out the first way), and the
    recording is called by its date, time and name as before.
    """
    from . import projectfolder
    if edits.parent.name != projectfolder.RECORDINGS or projectfolder.above(edits) == edits.parent or not (edits / projectfolder.PART).is_file():
        return None
    if root is not None and TAKE.fullmatch(root.name):
        return root.name
    day = storage.take_day(stamp)
    try:
        taken = [int(m.group(1)) for p in edits.iterdir() if p.is_dir() and (m := TAKE.fullmatch(p.name))]
    except OSError:
        taken = []
    return f"Take {max(taken, default=0) + 1} ({day})"


def untouched(root: Path) -> bool:
    """Whether a shoot folder has nothing in it but what is made with it: no clips, no sound, no edit."""
    from .conform.cli import places
    where = places(root)
    return not storage.size(where["footage"]) and not any(any(root.rglob(kind)) for kind in ("*.xml", "*.wav", "*.prproj", "*.fcpxml", "*.srt"))


def make(folder: Path, stamp: str, template: Path | None = None, home: Callable[[str, dict[str, Any]], Path | None] | None = None) -> Path:
    """
    A recording's shoot folder, made if there is none, with its session
    files as they are now. One that is there is found by the session file
    in it, whatever it is called: a recording has only one. home: given
    its stamp and its session, the folder a new one is made in (its part's, in its
    project's folder), or None for the sessions folder. One that is there
    stays where it is. Raises OSError.
    """
    from .conform.cli import copied, from_template, places
    session, lines = folder / f"session_{stamp}.json", folder / f"lines_{stamp}.jsonl"
    try:
        about = json.loads(session.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        about = {}
    if not session.is_file() and storage.edit_folder(folder, stamp) is None:
        raise FileNotFoundError(2, "no such session", str(session))
    about = about if isinstance(about, dict) else {}
    wanted, plain = called(stamp, str(about.get("name") or ""))
    root = storage.edit_folder(folder, stamp)
    edits = root.parent if root is not None else (home(stamp, about) if home is not None else None) or folder / "sessions"
    numbered = take(edits, stamp, root)
    if root is None:
        root = edits / numbered if numbered else storage.own_folder(edits, wanted, stamp)
    elif numbered:
        pass                                                    # a take keeps its number, whatever it is called since
    elif root.name != wanted and storage.given(folder, stamp) != root and untouched(root) and stamp in storage.whose(root):
        better = storage.own_folder(edits, wanted, stamp)       # renamed before anything was done with it
        if not better.exists():
            with contextlib.suppress(OSError):
                root = root.rename(better)
                shoot.renamed(root, plain)
    edits.mkdir(parents=True, exist_ok=True)
    if not root.exists():
        from_template(template, root, plain)
    where = places(root)
    where["session"].mkdir(parents=True, exist_ok=True)
    where["footage"].mkdir(parents=True, exist_ok=True)
    for path in (session, lines):
        if path.is_file():
            copied(path, where["session"] / path.name)
    events = [e for e in about.get("events") or [] if isinstance(e, dict)]
    logs = takelogs.held(folder / takelogs.FOLDER, takelogs.ids(events))
    for path in logs:
        (where["session"] / "takes").mkdir(exist_ok=True)
        copied(path, where["session"] / "takes" / path.name)
    spoken = []
    with contextlib.suppress(OSError, ValueError):
        spoken = [t for t in (json.loads(line) for line in lines.read_text(encoding="utf-8").splitlines() if line.strip()) if isinstance(t, dict)]
    said = shoot.index(root, plain, about, spoken, [], takelogs.clocks(folder / takelogs.FOLDER, takelogs.ids(events)))
    if said:
        print(f"[SHOOT] {said}")
    return root


def cameras_in(root: Path) -> list[dict[str, Any]]:
    """The cameras whose clips are in a shoot folder, for its index: each with the folder it really has."""
    from .conform import cameras
    from .conform.cards import CLIPS
    from .conform.cli import places
    footage = places(root)["footage"]
    out: dict[str, dict[str, Any]] = {}
    for item in sorted(cameras.layout(footage), key=lambda f: f.camera) if footage.is_dir() else []:
        if item.proxy or not item.camera or item.path.suffix.lower() not in CLIPS:
            continue
        folder = item.path.parent.relative_to(root).as_posix()
        about = cameras.about(item.path) if item.path.parent != footage else cameras.notes(footage).get("", {})
        out.setdefault(folder, {"id": str(about.get("multicam") or "") or f"camera-{item.camera.lower()}", "kind": "camera",
                                "name": str(about.get("name") or item.label or f"Camera {item.camera}"), "folder": folder})
    # Two folders of one camera are two entries: each needs an id of its own
    taken: set[str] = set()
    for entry in out.values():
        base, n = entry["id"], 2
        while entry["id"] in taken:
            entry["id"], n = f"{base}-{n}", n + 1
        taken.add(entry["id"])
    return list(out.values())


def footage_in(root: Path) -> None:
    """The clips are in: the index says which folder is which camera."""
    if (root / shoot.NAME).is_file() and (found := cameras_in(root)):
        said = shoot.write(root, root.name, None, 25, found, [], [])
        if said:
            print(f"[SHOOT] {said}")


def tidy(root: Path, folder: Path, stamp: str) -> None:
    """
    After an edit: the prompter's own copies of the runs (Session/run_...wav and its other versions) go, unless a
    timeline uses one. The originals are beside the recordings and the edit has its own in Audio; left here they would
    take the room twice, and be taken for one more recorder by whatever syncs the folder next.
    """
    from .conform.cli import places
    from .deliver import OWN_COPIES, media_named
    session = places(root)["session"]
    used = {name for within, name in media_named(root) if within == session.name}
    for path in list(session.glob("*.wav")):
        if path.name.startswith(OWN_COPIES) and path.name not in used and (folder / f"audio_{stamp}" / path.name).is_file():
            with contextlib.suppress(OSError):
                path.unlink()



class Shoots:
    """
    Every recording's shoot folder, by its stamp. Where one is is kept
    with its job, so that it is not looked for at each clip.

    Args:
        jobs: the queue's jobs ({stamp: job})
        folder: where recordings are kept
        template: the folder each shoot folder starts as a copy of, if there is one
    """

    def __init__(self, jobs: dict[str, dict[str, Any]], folder: Path | str, template: Path | None = None) -> None:
        self.jobs, self.folder, self.template = jobs, Path(folder), template
        self.home: Callable[[str, dict[str, Any]], Path | None] | None = None       # where a new one is made, if not with the sessions

    def root(self, stamp: str) -> Path | None:
        """A recording's shoot folder, if it has one."""
        facts = (self.jobs.get(stamp) or {}).get("facts", {})
        known = Path(facts["shoot"]) if facts.get("shoot") else None
        if known is not None and known.is_dir():
            return known
        found = storage.edit_folder(self.folder, stamp)
        if found is not None and stamp in self.jobs:
            facts["shoot"] = str(found)
        return found

    def ready(self, stamp: str) -> Path:
        """The same, made if there is none, and with the session files as they are now. Raises OSError."""
        root = make(self.folder, stamp, self.template, self.home)
        job = self.jobs.get(stamp)
        if job is not None:
            facts, was = job["facts"], job["facts"].get("shoot")
            facts["shoot"] = str(root)
            if was and facts.get("session") == was:
                facts["session"] = str(root)
        return root

    def clips(self, stamp: str, wanted: bool = False) -> Path:
        """Where its clips are. `wanted`: some are about to be put there, so its folder is made if it has none."""
        there = storage.clips_in(self.folder, stamp, self.root(stamp))
        if wanted and not there.is_dir():
            there = storage.clips_in(self.folder, stamp, self.ready(stamp))
            there.mkdir(parents=True, exist_ok=True)
        return there
