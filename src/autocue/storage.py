"""
Where recordings are kept: the takes folder on the Pi's own card, or a
folder on a drive plugged into it (a USB SSD is the better home for
footage). This finds the drives, measures the room, and picks the
folder at start-up.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .suite import on_computer

FOLDER = "Autocue"                  # the folder made on a drive
LOW = 5e9                           # less room than this is worth a warning
KINDS = ("ext4", "ext3", "exfat", "vfat", "ntfs", "ntfs3", "fuseblk", "btrfs", "xfs", "f2fs")
PLACES = ("/media/", "/mnt/", "/run/media/")


def space(path: Path | str) -> tuple[int, int]:
    """(free, total) bytes where a folder is (or would be): zeros if it cannot be told."""
    at = Path(path)
    while not at.exists() and at != at.parent:
        at = at.parent
    try:
        usage = shutil.disk_usage(at)
    except OSError:
        return 0, 0
    return usage.free, usage.total


def own_card() -> str:
    """What the place recordings are kept in, where no drive is chosen, is called."""
    return "The computer's own drive" if on_computer() else "The Pi's own card"


def drives(mounts: str | None = None) -> list[dict[str, Any]]:
    """The drives plugged in that can be written to: where each is, its name and its room."""
    real = mounts is None
    if mounts is None:
        try:
            mounts = Path("/proc/mounts").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return []
    found = []
    for line in mounts.splitlines():
        parts = line.split()
        if len(parts) < 4:
            continue
        where = parts[1].replace("\\040", " ")
        if parts[2] not in KINDS or not where.startswith(PLACES) or "rw" not in parts[3].split(","):
            continue
        if real and not os.path.isdir(where):
            continue
        free, total = space(where)
        found.append({"path": where, "name": Path(where).name, "free": free, "total": total,
                      "writable": os.access(where, os.W_OK)})
    return found


def mount_drives(run: Any = subprocess.run) -> list[str]:
    """
    Mount the USB drives that are plugged in and not mounted (the Pi has
    no desktop to do it): called at start-up when the folder chosen is
    on a drive that is not there yet. A camera's card is never mounted to
    write to: each is looked at first. Returns the devices mounted.
    """
    from .conform.cards import card_at
    from .ingest import LSBLK, usb_filesystems
    try:
        listed = run(["lsblk", "-J", "-b", "-o", LSBLK], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return []
    todo = [v["dev"] for v in usb_filesystems(listed.stdout, KINDS) if not v["mount"]]
    done = []
    for dev in todo:
        try:
            mount = ["udisksctl", "mount", "--no-user-interaction", "-b", dev]
            looked = run([*mount, "-o", "ro"], capture_output=True, text=True, timeout=20)
            if looked.returncode:
                continue
            if card_at(str(looked.stdout or "").strip().split(" at ", 1)[-1].rstrip(".")) is None:
                run(["udisksctl", "unmount", "--no-user-interaction", "-b", dev], capture_output=True, text=True, timeout=20)
                if run(mount, capture_output=True, text=True, timeout=20).returncode:
                    continue
            done.append(dev)
        except (OSError, subprocess.SubprocessError):
            pass
    return done


def choose(wanted: str | None, default: str) -> tuple[str, str]:
    """
    The folder to use at start-up: the one asked for if it is there and
    can be written to, otherwise the default, with why. A folder on a
    drive that is not plugged in is never made on the card in its place.
    """
    if not wanted:
        return default, ""
    folder = Path(wanted)
    try:
        if not folder.parent.is_dir():
            mount_drives()
        if not folder.parent.is_dir():
            return default, f"The drive for {wanted} is not plugged in: recording to {own_card()[0].lower() + own_card()[1:]}"
        folder.mkdir(exist_ok=True)
        probe = folder / ".autocue-write-test"
        probe.write_bytes(b"")
        probe.unlink()
    except OSError as e:
        return default, f"Can't write to {wanted} ({e.strerror or e}): recording to {own_card()[0].lower() + own_card()[1:]}"
    return str(folder), ""


# ------------------------------------------------- what is kept, and clearing it

PARTS = ("sound", "footage", "edit", "all")


def size(path: Path | str, until: float | None = None) -> int | None:
    """The bytes a file or a folder takes (None if it could not be counted by the time given)."""
    import time
    total = 0
    try:
        if not os.path.isdir(path) or os.path.islink(path):
            return os.lstat(path).st_size
        for root, _dirs, files in os.walk(path):
            if until is not None and time.monotonic() > until:
                return None
            for name in files:
                with contextlib.suppress(OSError):
                    total += os.lstat(os.path.join(root, name)).st_size
    except OSError:
        return 0
    return total


def whose(folder: Path) -> set[str]:
    """The recordings a session folder was made for, by the session files in it (none in a very old one)."""
    return {p.stem[len("session_"):] for p in (*folder.glob("session_*.json"), *folder.glob("*/session_*.json"), *folder.glob("*/*/session_*.json"))}


def own_folder(edits: Path, name: str, stamp: str) -> Path:
    """
    Where a recording's session folder goes: `name` ("2026-12-22 2214 Script"), unless that is another recording's,
    made in the same minute. Then with the seconds, and a number if need be: an edit never takes another's place.
    """
    day, clock, *rest = name.split(" ", 2)
    seconds = stamp[-2:] if re.fullmatch(r"[\d_-]{19}", stamp) else ""
    tries = [name, " ".join([day, clock + seconds, *rest])] + [f"{name} ({n})" for n in range(2, 100)]
    for each in tries:
        there = whose(edits / each) if (edits / each).is_dir() else set()
        if not there or stamp in there:
            break
    return edits / each


def given(folder: Path, stamp: str) -> Path | None:
    """The shoot folder a recording was given by another app, as an interview by link has one that Studio made (interview.py)."""
    try:
        into = json.loads((folder / f"session_{stamp}.json").read_text(encoding="utf-8")).get("into")
    except (OSError, ValueError, AttributeError):
        return None
    return Path(into) if isinstance(into, str) and into and Path(into).is_dir() else None


MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def take_day(stamp: str) -> str:
    """The day in a take's folder name, "Take 2 (28 Dec 2026)", for a recording of that stamp."""
    when = re.match(r"(\d{4})-(\d\d)-(\d\d)", stamp)
    return f"{int(when.group(3))} {MONTHS[int(when.group(2)) - 1]} {when.group(1)}" if when and 1 <= int(when.group(2)) <= 12 else stamp


def edit_folder(folder: Path, stamp: str) -> Path | None:
    """
    The session folder made for a recording (named by its date, time and script), if there is one: with the sessions,
    or in its part's folder in its project's (projectfolder.py).
    """
    day, _, clock = stamp.partition("_")
    start = f"{day} {clock[:2]}{clock[3:5]}"
    try:
        from .projectfolder import homes
        near = [p for home in homes(folder) if home.is_dir() for p in sorted(home.iterdir()) if p.is_dir() and p.name.startswith(start)]
        said = {p: whose(p) for p in near}
        # A take in a part's folder (shootfolder.take) is called by its number and its day: that day's are looked into
        day = f"({take_day(stamp)})"
        takes = (p for home in homes(folder) if home.is_dir() for p in sorted(home.iterdir()) if p.is_dir() and p.name.startswith("Take ") and p.name.endswith(day))
        # Two made in the same minute begin alike: the one with this recording's own file in it
        return next((p for p in near if stamp in said[p]), None) or next((p for p in takes if stamp in whose(p)), None) or given(folder, stamp) or \
            next((p for p in near if not said[p] and p.name.startswith(start + " ")), None)
    except OSError:
        return None


def clips_in(folder: Path, stamp: str, root: Path | None = None) -> Path:
    """
    Where a recording's clips are: in the Footage folder of its shoot folder, so that the shoot is whole. One whose
    clips were brought in before that (footage_<stamp> beside the recordings) keeps them there. `root`: its shoot
    folder, if that is known.
    """
    from .conform.cli import places
    before = folder / f"footage_{stamp}"
    if before.is_dir():
        return before
    root = root if root is not None and root.is_dir() else edit_folder(folder, stamp)
    return places(root)["footage"] if root is not None else before


def parts(folder: Path, stamp: str) -> dict[str, Path | None]:
    """Where each part of a recording is kept in a prompter's folder. The footage may lie inside the edit's folder: the shoot folder."""
    root = edit_folder(folder, stamp)
    return {"sound": folder / f"audio_{stamp}", "footage": clips_in(folder, stamp, root), "edit": root}


def kept(folder: Path | str) -> list[dict[str, Any]]:
    """The recordings in a prompter's folder and the room each part takes, the latest first."""
    folder = Path(folder)
    out = []
    try:
        files = sorted(folder.glob("session_*.json"), reverse=True)
    except OSError:
        return []
    for path in files:
        stamp = path.stem[len("session_"):]
        try:
            about = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            about = {}
        if not isinstance(about, dict):
            about = {}
        where = parts(folder, stamp)
        sizes = {name: (size(at) or 0) if at is not None and at.exists() else 0 for name, at in where.items()}
        if where["edit"] is not None and where["footage"] is not None and where["edit"] in where["footage"].parents:
            sizes["edit"] = max(0, sizes["edit"] - sizes["footage"])        # the clips inside it are counted as the footage
        out.append({"stamp": stamp, "name": str(about.get("name") or "Untitled"), "takes": about.get("takes") or 0,
                    **sizes, "total": sum(sizes.values())})
    return out


# What this app and AnySync make in a shoot folder, and can make again. A Premiere project is not among it: it may hold work
MADE_FOLDERS = ("xml", "subtitles", "proxies", "resolve", "davinci", "davinci resolve", "final cut", "final cut pro", "fcp", "fcpx")
MADE_FILES = re.compile(r"READ ME FIRST\.txt|Report\.txt|Open in (Premiere|Audition) \(Windows\)\.bat|.*\.(srt|xml|fcpxml|csv)", re.IGNORECASE)
# The rest of the names of an edit's files, after the script's: those of one made before a rename
MADE_AGAIN = re.compile(r" - (Synced|Cutdown|Premiere|Audition|Takes|cut list)\.(xml|srt|csv)| - (Sound|Voiceover) [123] \w+(, part \d+)?\.wav", re.IGNORECASE)
OUR_SOUND = re.compile(r".* - Sound [123] \w+(, part \d+)?\.wav|(clean_|enhanced_)?run_.*\.wav|.* prompter mic\.wav|.* in step\.wav|.* - Voiceover [123] \w+\.wav|Room tone\.wav", re.IGNORECASE)

FILMED = {".wav", ".mp3", ".m4a", ".aac", ".flac", ".aif", ".aiff", ".mp4", ".mov", ".mxf", ".m4v", ".mts", ".avi", ".braw", ".insv", ".lrv"}      # sound or film: not ours, it is someone's


def _clear_edit(folder: Path, stamp: str, root: Path) -> int:
    """
    Take the edit out of a shoot folder and leave the shoot: its clips, its index, its session files, any project an
    editor has begun, and whatever this app doesn't know. Only what can be made again goes. Returns the bytes freed.
    """
    from .conform.cli import places
    where, freed = places(root), 0
    shoot = any((root / name).exists() for name in ("jobs.json", "Footage/cameras.json")) or bool(size(where["footage"])) or any(
        p.suffix.lower() in FILMED and not OUR_SOUND.fullmatch(p.name) and p.parent != where["session"] for p in root.rglob("*"))
    if not shoot:           # an edit's folder from before the clips were kept in it: nothing but the edit
        freed = size(root) or 0
        shutil.rmtree(root, ignore_errors=True)
        return freed

    def drop(path: Path) -> None:
        nonlocal freed
        was = size(path) or 0
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path, ignore_errors=True)
        else:
            with contextlib.suppress(OSError):
                path.unlink()
        freed += was - ((size(path) or 0) if path.exists() else 0)
    masters = folder / f"audio_{stamp}"
    originals = masters.is_dir() and any(masters.glob("*.wav"))
    never = {where["footage"], where["session"], where["session"].parent, where["audio"], root}
    # A folder of the template's own (Timelines, say) may hold more than was put there: only the files known to be made go
    for path in {*(p for p in root.iterdir() if p.is_dir() and p.name.lower() in MADE_FOLDERS), where["subtitles"], where["session"].parent / "AnySync"} - never:
        if path.is_dir() and not any(path.rglob("*.prproj")):
            drop(path)
    for near in {root, where["xml"], where["session"].parent}:
        for path in list(near.iterdir()) if near.is_dir() else []:
            if path.is_file() and MADE_FILES.fullmatch(path.name):
                drop(path)
    if originals:           # its sound is still beside the recordings: these are copies of it
        for near in (root, where["audio"], where["audio"] / "Clean", where["audio"] / "Enhanced", where["session"]):
            for path in list(near.iterdir()) if near.is_dir() else []:
                if path.is_file() and OUR_SOUND.fullmatch(path.name):
                    drop(path)
    return freed


def clear(folder: Path | str, stamp: str, part: str) -> int:
    """
    Remove a part of a recording (its kept sound, its copied footage or
    its edit), or all of it. Returns the bytes freed. The clips lie in the
    shoot folder with the edit: clearing the edit never takes them.
    """
    folder = Path(folder)
    if part not in PARTS or not re.fullmatch(r"\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}", stamp):
        raise ValueError("No such session")
    freed = 0
    where = parts(folder, stamp)
    root, footage = where["edit"], where["footage"]
    if part == "edit" and root is not None and root.exists():
        return _clear_edit(folder, stamp, root)
    if part == "all" and root is not None and root.exists() and given(folder, stamp) == root:
        freed += _clear_edit(folder, stamp, root)       # what the guest and the host recorded is in it too, and isn't ours
        where["edit"] = None
    for name, at in where.items():
        if part in (name, "all") and at is not None and at.exists():
            freed += size(at) or 0
            shutil.rmtree(at, ignore_errors=True)
    if part == "footage" and root is not None and footage is not None and root in footage.parents:
        footage.mkdir(exist_ok=True)            # the shoot folder keeps its place for them
    if part == "all":
        for name in (f"session_{stamp}.json", f"lines_{stamp}.jsonl", f"cutlist_{stamp}.csv", f"autocue_{stamp}.zip"):
            with contextlib.suppress(OSError):
                freed += (folder / name).stat().st_size
                (folder / name).unlink()
    return freed


def within(path: Path | str, roots: list[str]) -> str | None:
    """The real path of a file if it is in one of the places given (or is one), else None."""
    real = os.path.realpath(path)
    for root in roots:
        base = os.path.realpath(root)
        if real == base or real.startswith(base.rstrip(os.sep) + os.sep):
            return real
    return None


def listing(path: Path | str, roots: list[str], budget: float = 2.5) -> list[dict[str, Any]] | None:
    """
    What is in a folder: each thing's name, whether it is a folder, its
    size (None for a folder too big to count in the time) and when it
    was changed. The biggest first. None if the folder is not in one of
    the places that may be looked at.
    """
    import time
    real = within(path, roots)
    if real is None or not os.path.isdir(real):
        return None
    until = time.monotonic() + budget
    out = []
    try:
        entries = list(os.scandir(real))
    except OSError:
        return []
    for entry in entries:
        try:
            is_dir = entry.is_dir(follow_symlinks=False)
            info = entry.stat(follow_symlinks=False)
        except OSError:
            continue
        out.append({"name": entry.name, "dir": is_dir, "modified": int(info.st_mtime),
                    "size": size(entry.path, until) if is_dir else info.st_size})
    return sorted(out, key=lambda e: (-(e["size"] if e["size"] is not None else 1 << 62), e["name"].lower()))


def delete(path: Path | str, roots: list[str], kept_folders: list[str]) -> int:
    """
    Delete a file or folder on a plugged-in drive. Never a drive itself,
    and never a prompter's own folder or anything in or around it (its
    recordings are cleared one by one instead). Returns the bytes freed.
    Raises ValueError with why not.
    """
    real = within(path, roots)
    if real is None or any(real == os.path.realpath(root) for root in roots):
        raise ValueError("That can't be deleted from here")
    if not os.path.lexists(real):
        raise ValueError("It is no longer there")
    for own in kept_folders:
        own = os.path.realpath(own)
        if real == own or real.startswith(own + os.sep) or own.startswith(real + os.sep):
            raise ValueError("That holds the prompter's sessions: clear them from the list instead")
    freed = size(real) or 0
    if os.path.isdir(real) and not os.path.islink(real):
        shutil.rmtree(real)
    else:
        os.unlink(real)
    return freed
