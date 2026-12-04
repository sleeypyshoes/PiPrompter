"""
Where recordings are kept: the takes folder on the Pi's own card, or a
folder on a drive plugged into it (a USB SSD is the better home for
footage). This finds the drives, measures the room, and picks the
folder at start-up.
"""

from __future__ import annotations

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
    on a drive that is not there yet. Returns the devices mounted.
    """
    try:
        listed = run(["lsblk", "-J", "-o", "PATH,FSTYPE,MOUNTPOINT,TRAN"], capture_output=True, text=True, timeout=10)
        tree = json.loads(listed.stdout).get("blockdevices") or []
    except (OSError, ValueError, subprocess.SubprocessError):
        return []
    todo: list[str] = []

    def walk(node: dict[str, Any], usb: bool) -> None:
        usb = usb or node.get("tran") == "usb"
        if usb and node.get("fstype") in KINDS and not node.get("mountpoint"):
            todo.append(node["path"])
        for child in node.get("children") or []:
            walk(child, usb)
    for node in tree:
        walk(node, False)
    done = []
    for dev in todo:
        try:
            if run(["udisksctl", "mount", "--no-user-interaction", "-b", dev],
                   capture_output=True, text=True, timeout=20).returncode == 0:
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
