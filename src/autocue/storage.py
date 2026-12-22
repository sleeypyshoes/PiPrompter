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
import shutil
import subprocess
from pathlib import Path
from typing import Any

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
            return default, f"The drive for {wanted} is not plugged in: recording to the Pi's own card"
        folder.mkdir(exist_ok=True)
        probe = folder / ".autocue-write-test"
        probe.write_bytes(b"")
        probe.unlink()
    except OSError as e:
        return default, f"Can't write to {wanted} ({e.strerror or e}): recording to the Pi's own card"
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


def edit_folder(folder: Path, stamp: str) -> Path | None:
    """The session folder made for a recording (named by its date, time and script), if there is one."""
    day, _, clock = stamp.partition("_")
    start = f"{day} {clock[:2]}{clock[3:5]} "
    try:
        return next((p for p in sorted((folder / "sessions").iterdir()) if p.is_dir() and p.name.startswith(start)), None)
    except OSError:
        return None


def parts(folder: Path, stamp: str) -> dict[str, Path | None]:
    """Where each part of a recording is kept in a prompter's folder."""
    return {"sound": folder / f"audio_{stamp}", "footage": folder / f"footage_{stamp}", "edit": edit_folder(folder, stamp)}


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
        sizes = {name: (size(where) or 0) if where is not None and where.exists() else 0
                 for name, where in parts(folder, stamp).items()}
        out.append({"stamp": stamp, "name": str(about.get("name") or "Untitled"), "takes": about.get("takes") or 0,
                    **sizes, "total": sum(sizes.values())})
    return out


def clear(folder: Path | str, stamp: str, part: str) -> int:
    """
    Remove a part of a recording (its kept sound, its copied footage or
    its edit folder), or all of it. Returns the bytes freed.
    """
    import re
    folder = Path(folder)
    if part not in PARTS or not re.fullmatch(r"\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}", stamp):
        raise ValueError("No such recording")
    freed = 0
    for name, where in parts(folder, stamp).items():
        if part in (name, "all") and where is not None and where.exists():
            freed += size(where) or 0
            shutil.rmtree(where, ignore_errors=True)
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
            raise ValueError("That holds the prompter's recordings: clear them from the list instead")
    freed = size(real) or 0
    if os.path.isdir(real) and not os.path.islink(real):
        shutil.rmtree(real)
    else:
        os.unlink(real)
    return freed
