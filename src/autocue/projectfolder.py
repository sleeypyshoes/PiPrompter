"""
A project's own folder: Projects/<project>/<part>/<recording>, beside the
sessions folder. A recording filmed for a part of Studio's running order
is made straight into its part's folder, and is never moved afterwards:
its timelines point at the files in it.

    Projects/
      Potato history/         project.json says which project it is
        1 Intro/              part.json says which part it is
          2026-12-26 2319 Potato intro/
        Unsorted/             filmed for the project, with no part chosen
        Scripts/              a copy of each of the project's scripts
        Edit/                 Studio's Ready to edit

A folder is known by the id in its small file, not by its name, so that
a project or part that is renamed, or put in another place in the
order, keeps the folder it was made with. Studio reads the same files.

Where the projects are kept can be chosen in Studio (places): new ones
are then made there, somewhere easy to find, and the ones made in
Projects before stay where they are and are still found.
"""

from __future__ import annotations

import json
import re
import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from . import suite
from .safefile import write_safely

ROOT = "Projects"
PROJECT = "project.json"
PART = "part.json"
UNSORTED = "Unsorted"
EDIT = "Edit"
SCRIPTS = "Scripts"
# The folders at the top of a project's folder that hold no recordings: the edit, the scripts, a folder for each editor
# (Suhail, 29 Dec 2026), the finished videos, sounds, and what only the apps need. Studio keeps the same list (shoots.NotParts).
RECORDINGS = "Recordings"       # in a project laid out the newer way, the parts' folders are in this one
LOOSE = "Not in a part yet"     # and this, in it, is what Unsorted was
NOT_PARTS = (EDIT, SCRIPTS, RECORDINGS, "Premiere", "DaVinci Resolve", "Final Cut Pro", "Finished", "Sounds", "Sounds and music", "Studio's own files")
LISTED = "scripts.json"
VERSION = 1


def safe(name: object) -> str:
    """A name every system can keep a folder under."""
    plain = re.sub(r" {2,}", " ", re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", str(name or ""))).strip(" .")
    return plain[:80].strip(" .") or "Untitled"


def _read(path: Path, kind: str) -> dict[str, Any]:
    """What a folder's small file says, or {} if it has none we can read (or a newer version made it)."""
    try:
        said = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(said, dict) or said.get("format") != kind:
        return {}
    version = said.get("version")
    return said if isinstance(version, int) and not isinstance(version, bool) and version <= VERSION else {}


def _dirs(folder: Path) -> list[Path]:
    try:
        return sorted(p for p in folder.iterdir() if p.is_dir() and not p.name.startswith("."))
    except OSError:
        return []


def _free(parent: Path, name: str) -> Path:
    """A folder of that name in `parent` that isn't there yet (capitals apart, as Windows and a Mac see names)."""
    taken = {p.name.casefold() for p in _dirs(parent)}
    free, n = name, 1
    while free.casefold() in taken:
        n += 1
        free = f"{name} {n}"
    return parent / free


def parts_in(project: Path) -> list[Path]:
    """
    Every folder in a project's folder that a part's folder can be: those at its top, as all were at first, and those
    in its Recordings folder, where the newer layout keeps them. Which of them are parts is for the caller to say.
    """
    inside = project / RECORDINGS
    if (inside / PART).is_file():       # a part called Recordings: what is in it are its recordings
        return _dirs(project)
    return [p for p in _dirs(project) if p.name != RECORDINGS] + _dirs(inside)


def tucked(project: Path) -> bool:
    """
    Whether a project's folder keeps its parts' folders in Recordings (Suhail, 28 and 29 Dec 2026: the edits at the
    top, the rest tucked below). One made now does. One with a part's folder or an Unsorted at its top was laid out
    the first way and stays so, until the person has it tidied: nothing of theirs is moved for this.
    """
    inside = project / RECORDINGS
    if (inside / PART).is_file():
        return False
    return not any(p.name == UNSORTED or (p / PART).is_file() for p in _dirs(project))


def above(part: Path) -> Path:
    """The project's folder a part's folder (or Unsorted) is in: the one above it, or above the Recordings folder it is in."""
    part = Path(part)
    inside = part.parent.name == RECORDINGS and not (part.parent / PROJECT).is_file() and not (part.parent / PART).is_file()
    return part.parent.parent if inside else part.parent


DEEPEST = 8  # how many folders inside each other are looked into for a project's folder


def _found(place: Path, deep: int = 1) -> Iterator[Path]:
    """
    Every project's folder in a place, however deep in folders of the
    person's own (a show, with a folder for each series). Such a folder
    is any that is no project's and no recording's: nothing marks it.
    Nothing inside a project's folder or a recording is looked for.
    """
    for folder in _dirs(place):
        if (folder / PROJECT).is_file():
            yield folder
        elif deep < DEEPEST and not (folder / "shoot.json").is_file():
            yield from _found(folder, deep + 1)


def places(media: Path) -> list[Path]:
    """
    The folders the projects' own folders are in. The first is where a new
    one is made: the place chosen in Studio (the suite's shoots.json says it
    under "projects"), if one is, and otherwise Projects beside the sessions.
    Projects is always among them, for the projects that were made there.
    """
    own = Path(media) / ROOT
    chosen = suite.read(suite.shared_folder() / "shoots.json").get("projects")
    if not isinstance(chosen, str) or not chosen.strip() or not Path(chosen).is_absolute():
        return [own]
    there = Path(chosen)
    try:
        same = there.resolve() == own.resolve()
    except OSError:
        same = False
    return [own] if same else [there, own]


def project_dir(media: Path, project: str, name: str = "", make: bool = False) -> Path | None:
    """The folder of one of Studio's projects, by its id. `make`: made, called `name`, if there is none."""
    roots = places(media)
    for root in roots:
        for folder in _found(root):
            if _read(folder / PROJECT, "project").get("id") == project:
                return folder
    if not make or not project:
        return None
    root = roots[0]
    folder = _free(root, safe(name))
    folder.mkdir(parents=True)
    write_safely(folder / PROJECT, json.dumps({"format": "project", "version": VERSION, "id": project, "name": str(name or "")}, indent=2, ensure_ascii=False))
    return folder


def part_dir(folder: Path, project: str, part: str, name: str = "", number: int = 0, make: bool = False) -> Path | None:
    """The folder of one part in its project's folder, by its id. `number`: its place in the order, from 1, when it is made."""
    for each in parts_in(folder):
        if _read(each / PART, "part").get("id") == part:
            return each
    if not make or not part:
        return None
    made = _free(folder / RECORDINGS if tucked(folder) else folder, f"{number} {safe(name)}" if number > 0 else safe(name))
    made.mkdir(parents=True)
    write_safely(made / PART, json.dumps({"format": "part", "version": VERSION, "project": project, "id": part, "name": str(name or "")}, indent=2, ensure_ascii=False))
    return made


def home(media: Path, filmed: object, number: int = 0) -> Path | None:
    """
    The folder a new recording's own folder is made in. filmed: what
    its session says it was filmed for ({project, part, project_name,
    part_name}); with a project and no part it is the project's
    Unsorted. None: it is no project's, and goes with the sessions.
    Raises OSError.
    """
    if not isinstance(filmed, dict) or not filmed.get("project"):
        return None
    project = str(filmed["project"])
    folder = project_dir(media, project, str(filmed.get("project_name") or ""), make=True)
    assert folder is not None
    if not filmed.get("part"):
        loose = folder / RECORDINGS / LOOSE if tucked(folder) else folder / UNSORTED
        loose.mkdir(parents=True, exist_ok=True)
        return loose
    return part_dir(folder, project, str(filmed["part"]), str(filmed.get("part_name") or ""), number, make=True)


def under(media: Path, root: Path) -> tuple[str, str]:
    """(Its project's folder, its part's folder) for a recording's folder in Projects, as they are called: ("", "") for any other."""
    for place in places(media):
        try:
            parts = Path(root).resolve().relative_to(place.resolve()).parts
        except (OSError, ValueError):
            continue
        # The project's folder can be in folders of the person's own, so it is found by what it holds, not by how deep it is
        project = above(Path(root).parent)
        if project == Path(root).parent.parent and Path(root).parent.name == RECORDINGS and not (Path(root).parent / PART).is_file():
            continue        # a part's own folder in Recordings, not a recording in one
        if 3 <= len(parts) <= DEEPEST + 3 and (project / PROJECT).is_file():
            return project.name, parts[-2]
    return "", ""


def said(root: Path) -> dict[str, Any] | None:
    """
    Whose folder a recording's folder is in, read from the small files above it: {"project": {"id", "name", "folder"},
    "part": {"id", "name", "folder"} or None for Unsorted}. None: it is in no project's folder. What a computer that
    fetches the recording needs to keep it in the same place there (`fetched`).
    """
    root = Path(root)
    whole = above(root.parent)
    project = _read(whole / PROJECT, "project")
    if not project.get("id") or (root.parent.name == RECORDINGS and whole == root.parent.parent and not (root.parent / PART).is_file()):
        return None
    part = _read(root.parent / PART, "part")
    if not part.get("id") and root.parent.name not in (UNSORTED, LOOSE):
        return None
    return {"project": {"id": str(project["id"]), "name": str(project.get("name") or ""), "folder": whole.name},
            "part": {"id": str(part["id"]), "name": str(part.get("name") or ""), "folder": root.parent.name} if part.get("id") else None}


def fetched(base: Path, told: object, make: bool = False) -> Path | None:
    """
    Where a recording fetched from another machine is kept on this one, from what that machine `said` of it: its part's
    folder in its project's folder in `base`, known by the same ids and called as they are there. `make`: the folders
    and their small files are made. A folder of the project's name that says nothing (made by an earlier version, with
    sessions straight in it) becomes the project's; one that is another project's is left alone. None: nothing we can go by.
    """
    try:
        about, part = told["project"], told["part"]        # type: ignore[index]
        pid, name = str(about["id"])[:80], safe(about.get("folder") or about.get("name"))
        inner = None if part is None else (str(part["id"])[:80], safe(part.get("folder") or part.get("name")), str(part.get("name") or "")[:120])
    except (KeyError, TypeError, AttributeError):
        return None
    if not pid or (inner is not None and not inner[0]):
        return None
    base = Path(base)
    folder = next((f for f in _dirs(base) if _read(f / PROJECT, "project").get("id") == pid), None)
    if folder is None:
        wanted = base / name
        folder = wanted if not wanted.exists() or (wanted.is_dir() and not (wanted / PROJECT).exists()) else _free(base, name)
        if make:
            folder.mkdir(parents=True, exist_ok=True)
            write_safely(folder / PROJECT, json.dumps({"format": "project", "version": VERSION, "id": pid, "name": str(about.get("name") or "")[:120]}, indent=2, ensure_ascii=False))
    if inner is None:
        return folder / RECORDINGS / LOOSE if tucked(folder) else folder / UNSORTED
    made = next((f for f in parts_in(folder) if _read(f / PART, "part").get("id") == inner[0]), None)
    if made is None:
        within = folder / RECORDINGS if tucked(folder) else folder
        wanted = within / inner[1]
        made = wanted if not wanted.exists() or (wanted.is_dir() and not any(wanted.iterdir())) else _free(within, inner[1])
        if make:
            made.mkdir(parents=True, exist_ok=True)
            write_safely(made / PART, json.dumps({"format": "part", "version": VERSION, "project": pid, "id": inner[0], "name": inner[2]}, indent=2, ensure_ascii=False))
    return made


def homes(media: Path) -> Iterator[Path]:
    """Every folder recordings are kept in: the sessions folder, then each part's (and each Unsorted)."""
    yield Path(media) / "sessions"
    for place in places(media):
        for project in _found(place):
            for each in parts_in(project):
                # A part that happens to be called Finished says by its part.json that it is a part
                if each.name not in NOT_PARTS or (each / PART).is_file():
                    yield each


def _mark(path: Path) -> list[int]:
    st = path.stat()
    return [st.st_mtime_ns, st.st_size]


def projects(media: Path) -> list[Path]:
    """Each project's own folder under the media folder: the ones that say which project they are."""
    return [f for place in places(media) for f in _found(place) if _read(f / PROJECT, "project").get("id")]


def about(folder: Path) -> dict[str, str]:
    """Which project a folder says it is: {"id", "name"}, empty strings if it says nothing."""
    said = _read(Path(folder) / PROJECT, "project")
    return {"id": str(said.get("id") or ""), "name": str(said.get("name") or "")}


def fetched_scripts(folder: Path) -> list[Path]:
    """The scripts in a project's folder that no script of this machine is known to have been copied from."""
    there = Path(folder) / SCRIPTS
    listed = _read(there / LISTED, "scripts").get("files")
    ours = {str(v.get("name")) for v in listed.values() if isinstance(v, dict)} if isinstance(listed, dict) else set()
    if not there.is_dir():
        return []
    return [p for p in sorted(there.iterdir()) if p.is_file() and p.name != LISTED and p.name not in ours
            and not p.name.endswith(".part") and "(changed here)" not in p.name]


def copied(scripts: Path, path: Path) -> bool:
    """Whether a file in a project's Scripts is a copy this app made, as it made it."""
    listed = _read(scripts / LISTED, "scripts").get("files")
    try:
        mark = _mark(path)
    except OSError:
        return False
    return isinstance(listed, dict) and any(isinstance(v, dict) and v.get("name") == path.name and v.get("copy") == mark for v in listed.values())


def follows(folder: Path, key: str, copy: Path, source: Path) -> None:
    """Note that a copy in a project's Scripts is the copy of one of this machine's scripts, so it isn't made twice."""
    there = Path(folder) / SCRIPTS
    listed = _read(there / LISTED, "scripts").get("files")
    files: dict[str, Any] = dict(listed) if isinstance(listed, dict) else {}
    files[key] = {"name": copy.name, "from": _mark(source), "copy": _mark(copy)}
    write_safely(there / LISTED, json.dumps({"format": "scripts", "version": VERSION, "files": files}, indent=2, ensure_ascii=False))


def keep_scripts(media: Path, project: str, name: str, scripts: list[tuple[str, Path]]) -> int:
    """
    Keep a copy of each of a project's scripts in its folder's Scripts,
    so that the folder holds the whole project when it is backed up or
    carried to another machine. scripts: [(the script's label, which a
    new name doesn't change, its file)]. The prompter's own file stays
    the one that is read and edited; a copy follows it, and its new
    name. Nothing is ever deleted here: the copy of a script that has
    gone stays, and one that somebody changed in this folder is kept
    beside the new one, as "... (changed here)". How many were written.
    Raises OSError.
    """
    there = project_dir(media, project)
    if not scripts and (there is None or not (there / SCRIPTS).is_dir()):
        return 0                            # nothing to keep: a folder isn't made for it
    folder = project_dir(media, project, name, make=True)
    assert folder is not None
    folder = folder / SCRIPTS
    folder.mkdir(exist_ok=True)
    listed = _read(folder / LISTED, "scripts").get("files")
    files: dict[str, Any] = {k: v for k, v in listed.items() if isinstance(v, dict) and isinstance(v.get("name"), str)} if isinstance(listed, dict) else {}
    before, written = json.dumps(files, sort_keys=True), 0
    for key, source in scripts:
        try:
            mark = _mark(source)
        except OSError:
            continue                        # gone since it was listed
        entry = files.get(key)
        copy = folder / entry["name"] if entry else None
        ours = copy is not None and copy.is_file() and _mark(copy) == entry.get("copy")
        wanted = safe(source.stem) + (source.suffix or ".md")
        if copy is not None and copy.is_file() and not ours:
            # Changed in this folder: theirs is kept under a name that says so, and ours is written afresh
            copy.rename(_free_file(folder, f"{copy.stem} (changed here){copy.suffix}"))
            copy = None
        if copy is not None and ours and copy.name != wanted:
            renamed = _free_file(folder, wanted)
            copy.rename(renamed)
            copy = renamed
            files[key] = {**entry, "name": copy.name, "copy": _mark(copy)}
        if copy is None or not copy.is_file():
            copy = _free_file(folder, wanted)
        elif entry.get("from") == mark:
            continue                        # as it was
        shutil.copyfile(source, copy)
        files[key] = {"name": copy.name, "from": mark, "copy": _mark(copy)}
        written += 1
    if json.dumps(files, sort_keys=True) != before:
        write_safely(folder / LISTED, json.dumps({"format": "scripts", "version": VERSION, "files": files}, indent=2, ensure_ascii=False))
    return written


def _free_file(folder: Path, name: str) -> Path:
    """A file of that name in `folder` that isn't there yet (capitals apart)."""
    try:
        taken = {p.name.casefold() for p in folder.iterdir()}
    except OSError:
        taken = set()
    stem, _, ext = name.rpartition(".")
    free, n = name, 1
    while free.casefold() in taken:
        n += 1
        free = f"{stem} {n}.{ext}"
    return folder / free
