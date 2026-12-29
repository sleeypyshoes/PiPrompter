"""
What the apps make in a project's folder besides a recording's own files, so that deleting one permanently leaves no
folder with nothing of the person's in it (Suhail, 29 Dec 2026).

An editor's project is somebody's work once they have saved it, and is never removed. One that is still exactly as
AnySync made it is nobody's: a blank one, known by what is in it wherever it has been moved to, or one that AnySync
filled, known by the sum it noted in the recording (Misc/AnySync/made.json).
"""

from __future__ import annotations

import contextlib
import gzip
import hashlib
import json
import logging
import re
import zlib
from pathlib import Path

from . import projectfolder, shoot
from .safefile import LOCK, write_safely

logger = logging.getLogger(__name__)

NOISE = re.compile(r"Thumbs\.db|desktop\.ini|\.DS_Store|\._.*", re.IGNORECASE)        # what Windows and a Mac put in any folder
HOW_TO = "HOW TO OPEN IN RESOLVE.txt"                                                  # AnySync's
MADE = "made.json"
BLANK_BYTES = 200_000               # a blank project is 45 KB unpacked: a bigger one isn't read whole to find out
# AnySync's blank Premiere projects (2026, 2027), without the two paths that differ in each
BLANKS = {"6067239cc764641ce7da7d800df130aaefc53968abff0a0081f94de8c9e7f8ba", "61ad07e39c1f9ee5242f07880377d6906945afd4cfec427dc9098f62e7889fde"}
PATHS = re.compile(rb"(<project\.settings\.lastknown(?:goodprojectpath|parentdirectorypathaboveprojectpath)>)[^<>]*")


def noted(root: Path) -> set[str]:
    """The sums of the Premiere projects AnySync filled for a recording, as it left them."""
    from .conform.cli import places
    with contextlib.suppress(OSError, ValueError, AttributeError, TypeError):
        said = json.loads((places(root)["session"].parent / "AnySync" / MADE).read_text(encoding="utf-8"))
        return {str(one["sha256"]) for one in said["projects"]} if said.get("format") == "made" else set()
    return set()


def _filled(path: Path, sums: set[str]) -> bool:
    """Whether a file is, to the byte, a project AnySync filled for the recording these sums are of."""
    if not sums:
        return False
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        while block := f.read(1 << 20):
            digest.update(block)
    return digest.hexdigest() in sums


def untouched(path: Path, sums: set[str]) -> bool:
    """Whether a Premiere project is as AnySync made it, with nothing of the person's in it. One that is open isn't, nor one we can't read."""
    if path.suffix.lower() != ".prproj" or path.is_symlink() or path.with_suffix(".prlock").exists():
        return False
    try:
        if _filled(path, sums):
            return True
        with gzip.open(path) as f:
            text = f.read(BLANK_BYTES + 1)
    except (OSError, EOFError, zlib.error):
        return False
    return len(text) <= BLANK_BYTES and hashlib.sha256(PATHS.sub(rb"\1", text)).hexdigest() in BLANKS


def _same(path: Path, others: list[Path]) -> bool:
    size = path.stat().st_size
    return any(p.stat().st_size == size and p.read_bytes() == path.read_bytes() for p in others)


def cuts(root: Path) -> list[Path]:
    """
    A recording's cut in the editors' folders at the top of its project (AnySync's partCut): the timelines that are still
    copies of the recording's own, and the Premiere project if nobody has saved it.
    """
    from .conform.cli import places
    where = places(root)
    try:
        note = json.loads((where["session"].parent / "AnySync" / "cut.json").read_text(encoding="utf-8"))
        name = note["name"] if note.get("format") == "cut" else ""
    except (OSError, ValueError, AttributeError, TypeError, KeyError):
        return []
    project = projectfolder.above(root.parent)
    if not isinstance(name, str) or not name or name != projectfolder.safe(name) or not (project / projectfolder.PROJECT).is_file():
        return []
    found, sums = [], noted(root)
    premiere = project / "Premiere" / f"{name}.prproj"
    if premiere.is_file() and untouched(premiere, sums):
        found.append(premiere)
    # Beside an empty one that somebody saved, AnySync puts the filled one with a number. Only its sum says it is this
    # recording's: a blank one of that name may be another part's.
    for path in premiere.parent.glob("*.prproj"):
        if re.fullmatch(re.escape(name) + r" \d{1,3}", path.stem) and not path.with_suffix(".prlock").exists():
            with contextlib.suppress(OSError):
                if not path.is_symlink() and _filled(path, sums):
                    found.append(path)
    for folder, ending in ("DaVinci Resolve", ".xml"), ("Final Cut Pro", ".fcpxml"):
        copy = project / folder / f"{name}{ending}"
        with contextlib.suppress(OSError):
            if copy.is_file() and _same(copy, [p for p in where["xml"].glob("*") if p.suffix.lower() == ending]):
                found.append(copy)
    return found


def bare(folder: Path) -> bool:
    """Remove a folder with nothing in it but what a computer puts in any folder. Whether it went."""
    try:
        inside = list(folder.iterdir())
        if any(p.is_dir() or not NOISE.fullmatch(p.name) for p in inside):
            return False
        for path in inside:
            path.unlink()
        folder.rmdir()
    except OSError:
        return False
    return True


def climb(part: Path) -> None:
    """A recording's folder has gone: so do the part's folder it was in, or Unsorted, and Recordings, if nothing else is in them. Never the project's own."""
    project = projectfolder.above(part)
    if not (project / projectfolder.PROJECT).is_file():
        return
    says = part / projectfolder.PART
    with contextlib.suppress(OSError):
        if says.is_file() and all(p == says or (p.is_file() and NOISE.fullmatch(p.name)) for p in part.iterdir()):
            kept = says.read_text(encoding="utf-8")
            says.unlink()
            if not bare(part):
                write_safely(says, kept)        # something was put in it just now
        elif part.name in (projectfolder.UNSORTED, projectfolder.LOOSE):
            bare(part)
    if part.parent != project:
        bare(part.parent)
    for name in ("Premiere", "DaVinci Resolve", "Final Cut Pro"):
        bare(project / name)


def _ours(folder: Path, path: Path) -> bool:
    """Whether a file of a project's folder is the apps' own, with no footage, sound or work in it."""
    inside, top = path.relative_to(folder).parts, path.parent
    if path.is_symlink():
        return False
    if len(inside) == 1 and path.name == projectfolder.PROJECT or path.name.endswith(LOCK) or NOISE.fullmatch(path.name):
        return True
    if path.name in (projectfolder.PART, shoot.NAME, "jobs.json", HOW_TO) or untouched(path, set()):
        return True             # what a recording deleted before left behind. One that is still kept has its session in it, which isn't ours to say
    if inside[0] == projectfolder.EDIT and len(inside) == 2:        # Studio's Ready to edit, which it can make again
        names = {projectfolder.safe(projectfolder.about(folder)["name"]), folder.name}
        return path.suffix.lower() == ".xml" and any(re.fullmatch(re.escape(n) + r"( \d+)?", path.stem) for n in names if n)
    if inside[0] == projectfolder.SCRIPTS and len(inside) == 2:     # copies of the prompter's scripts, but for one changed here
        return path.name == projectfolder.LISTED or projectfolder.copied(top, path)
    return False


def project_for_good(folder: Path) -> list[Path]:
    """
    A project deleted permanently: its folder goes if nothing in it is anybody's. With one file that is, all of it stays
    as it is, so that what is left still says what it was. Returns the files that kept it.
    """
    if folder.is_symlink() or not (folder / projectfolder.PROJECT).is_file():
        return []
    files = [p for p in folder.rglob("*") if p.is_symlink() or not p.is_dir()]
    if theirs := sorted(p for p in files if not _ours(folder, p)):
        return theirs
    try:
        for path in sorted(files, key=lambda p: p == folder / projectfolder.PROJECT):       # what says whose it is, last
            path.unlink()
        for inside in sorted((p for p in folder.rglob("*") if p.is_dir()), key=lambda p: -len(p.parts)):
            inside.rmdir()
        folder.rmdir()
    except OSError as e:
        logger.warning("Couldn't remove all of %s: %s", folder, e)
    return []
