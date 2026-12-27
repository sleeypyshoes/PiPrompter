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
        Edit/                 Studio's Ready to edit

A folder is known by the id in its small file, not by its name, so that
a project or part that is renamed, or put in another place in the
order, keeps the folder it was made with. Studio reads the same files.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from .safefile import write_safely

ROOT = "Projects"
PROJECT = "project.json"
PART = "part.json"
UNSORTED = "Unsorted"
EDIT = "Edit"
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


def project_dir(media: Path, project: str, name: str = "", make: bool = False) -> Path | None:
    """The folder of one of Studio's projects, by its id. `make`: made, called `name`, if there is none."""
    root = Path(media) / ROOT
    for folder in _dirs(root):
        if _read(folder / PROJECT, "project").get("id") == project:
            return folder
    if not make or not project:
        return None
    folder = _free(root, safe(name))
    folder.mkdir(parents=True)
    write_safely(folder / PROJECT, json.dumps({"format": "project", "version": VERSION, "id": project, "name": str(name or "")}, indent=2, ensure_ascii=False))
    return folder


def part_dir(folder: Path, project: str, part: str, name: str = "", number: int = 0, make: bool = False) -> Path | None:
    """The folder of one part in its project's folder, by its id. `number`: its place in the order, from 1, when it is made."""
    for each in _dirs(folder):
        if _read(each / PART, "part").get("id") == part:
            return each
    if not make or not part:
        return None
    made = _free(folder, f"{number} {safe(name)}" if number > 0 else safe(name))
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
        (folder / UNSORTED).mkdir(exist_ok=True)
        return folder / UNSORTED
    return part_dir(folder, project, str(filmed["part"]), str(filmed.get("part_name") or ""), number, make=True)


def under(media: Path, root: Path) -> tuple[str, str]:
    """(Its project's folder, its part's folder) for a recording's folder in Projects, as they are called: ("", "") for any other."""
    try:
        parts = Path(root).resolve().relative_to((Path(media) / ROOT).resolve()).parts
    except (OSError, ValueError):
        return "", ""
    return (parts[0], parts[1]) if len(parts) == 3 else ("", "")


def homes(media: Path) -> Iterator[Path]:
    """Every folder recordings are kept in: the sessions folder, then each part's (and each Unsorted)."""
    yield Path(media) / "sessions"
    for project in _dirs(Path(media) / ROOT):
        if (project / PROJECT).is_file():
            for each in _dirs(project):
                if each.name != EDIT:
                    yield each
