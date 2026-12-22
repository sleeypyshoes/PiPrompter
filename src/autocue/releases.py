"""
What a release is, and how one is known to be genuine.

Each update is named by one small file, pi-release.json: the version of the PiPrompter and of multicam that were tried
together, where each is downloaded from, its size and its SHA-256. Beside it is pi-release.json.sig, a signature over
those exact bytes made with `ssh-keygen -Y sign`. The public half of the key is in update_keys, in this folder; the
private half is a secret on GitHub that only the release workflow can use, and only once the owner has approved that
release. A download is only trusted by way of the signed file. Somebody who got into the owner's GitHub account could
approve one: two-factor sign-in there is part of this.

Changing the key: add the new one as another line in update_keys, in a release signed with the old one. Every prompter
that has that release takes either. Take the old line out in a later release.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import zipfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

NAMESPACE = "pi-release@sleeypyshoes.github.io"     # what is being signed: a signature made for anything else is refused
SIGNER = "releases@sleeypyshoes.github.io"
KEYS = Path(__file__).parent / "update_keys"

MANIFEST = "pi-release.json"
SIGNATURE = "pi-release.json.sig"
FORMAT = 1
SMALL = 256 * 1024                  # the most the signed file and its signature may be
BIGGEST = 200 * 1024 * 1024         # and a download
UNPACKED = 600 * 1024 * 1024        # and what it unpacks to
APPS = {"piprompter": "PiPrompter", "multicam": "multicam"}     # and the repository each comes from
OWNER = "sleeypyshoes"
FEED = f"https://github.com/{OWNER}/PiPrompter/releases/latest/download/"

VERSION = re.compile(r"(\d{1,4})\.(\d{1,4})\.(\d{1,4})")
FILE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")


class ReleaseError(Exception):
    """Said to the person as it is: plain words."""


def version(text: str) -> tuple[int, int, int]:
    m = VERSION.fullmatch(str(text))
    if not m:
        raise ReleaseError("The update has a version number that makes no sense")
    return int(m[1]), int(m[2]), int(m[3])


@dataclass(frozen=True)
class Part:
    """One program of the pair."""
    app: str
    version: str
    file: str
    url: str
    size: int
    sha256: str


@dataclass(frozen=True)
class Release:
    number: int             # goes up with each one signed, so an old one can't be offered again
    notes: str
    parts: dict[str, Part] = field(default_factory=dict)
    python: str = ""        # what its packages are for: "3.13"
    machine: str = ""       # and "aarch64"

    def pair(self) -> dict[str, str]:
        return {app: p.version for app, p in self.parts.items()}


def download_url(app: str, ver: str, file: str) -> str:
    """The only place a program's download may be."""
    return f"https://github.com/{OWNER}/{APPS[app]}/releases/download/v{ver}/{file}"


def read(data: bytes) -> Release:
    """The signed file, once its signature has been checked. Anything out of place in it is refused."""
    try:
        d: Any = json.loads(data)
        if d["format"] != FORMAT:
            raise ReleaseError("This update is for a newer PiPrompter: install the one before it first")
        number, notes, apps = d["number"], d["notes"], d["apps"]
        needs = d["needs"]
        if not (re.fullmatch(r"3\.\d{1,2}", needs["python"]) and re.fullmatch(r"[a-z0-9_]{1,20}", needs["machine"])):
            raise ValueError
        if not (type(number) is int and number > 0 and isinstance(notes, str) and set(apps) == set(APPS)):
            raise ValueError
        parts = {}
        for app, p in apps.items():
            version(p["version"])
            size, sha, file = p["size"], p["sha256"], p["file"]
            if not (type(size) is int and 0 < size <= BIGGEST and re.fullmatch(r"[0-9a-f]{64}", sha) and FILE.fullmatch(file)):
                raise ValueError
            if p["url"] != download_url(app, p["version"], file):
                raise ValueError
            parts[app] = Part(app, p["version"], file, p["url"], size, sha)
        return Release(number, notes[:2000], parts, needs["python"], needs["machine"])
    except ReleaseError:
        raise
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as e:
        raise ReleaseError("The update's description is damaged") from e


def signing_tool() -> str:
    tool = shutil.which("ssh-keygen")
    if not tool:
        raise ReleaseError("Updates can't be checked here: ssh-keygen is missing")
    return tool


def check_signature(data: bytes, signature: bytes, keys: Path = KEYS) -> None:
    """Raises ReleaseError unless one of our keys signed exactly these bytes, as an update."""
    try:
        known = [x for x in keys.read_text(encoding="utf-8").splitlines() if x.strip() and not x.startswith("#")]
    except OSError:
        known = []
    if not known:
        raise ReleaseError("This version has no update key yet, so it can't check an update")
    with tempfile.TemporaryDirectory() as folder:
        sig = Path(folder) / "sig"
        sig.write_bytes(signature)
        try:
            done = subprocess.run(
                [signing_tool(), "-Y", "verify", "-f", str(keys), "-I", SIGNER, "-n", NAMESPACE, "-s", str(sig)],
                input=data, capture_output=True, timeout=30, env={**os.environ, "LC_ALL": "C"})
        except (OSError, subprocess.TimeoutExpired) as e:
            raise ReleaseError("The update's signature couldn't be checked") from e
    if done.returncode != 0:
        raise ReleaseError("This update isn't signed by GorillaGear, so it was refused")


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def check_download(path: Path, part: Part) -> None:
    if path.stat().st_size != part.size or sha256(path) != part.sha256:
        raise ReleaseError("The download is damaged, so it was refused. Try again")


def _inside(name: str) -> PurePosixPath:
    p = PurePosixPath(name)
    if "\\" in name or ":" in name or "\0" in name or p.is_absolute() or ".." in p.parts:
        raise ReleaseError("The download has a file in a place it shouldn't be, so it was refused")
    return p


def unpack(archive: Path, folder: Path) -> Path:
    """
    Unpack a checked download into a new folder. Files and folders only, none outside it. Returns where the program
    starts: the one folder everything is in, if there is one.
    """
    folder.mkdir(parents=True)
    total = 0
    try:
        if archive.name.endswith(".zip"):
            with zipfile.ZipFile(archive) as z:
                for info in z.infolist():
                    to = folder / _inside(info.filename)
                    if info.is_dir():
                        to.mkdir(parents=True, exist_ok=True)
                        continue
                    if (info.external_attr >> 28) not in (0, 8):
                        raise ReleaseError("The download has something other than files in it, so it was refused")
                    total += info.file_size
                    if total > UNPACKED:
                        raise ReleaseError("The download is far bigger than it should be, so it was refused")
                    to.parent.mkdir(parents=True, exist_ok=True)
                    with z.open(info) as src, to.open("xb") as dst:
                        shutil.copyfileobj(src, dst)
        else:
            with tarfile.open(archive, "r:gz") as t:
                for m in t:
                    to = folder / _inside(m.name)
                    if m.isdir():
                        to.mkdir(parents=True, exist_ok=True)
                        continue
                    if not m.isfile():
                        raise ReleaseError("The download has something other than files in it, so it was refused")
                    total += m.size
                    if total > UNPACKED:
                        raise ReleaseError("The download is far bigger than it should be, so it was refused")
                    to.parent.mkdir(parents=True, exist_ok=True)
                    src_file = t.extractfile(m)
                    assert src_file is not None
                    with src_file as src, to.open("xb") as dst:
                        shutil.copyfileobj(src, dst)
    except (tarfile.TarError, zipfile.BadZipFile, gzip.BadGzipFile, zlib.error, EOFError, FileExistsError, NotImplementedError) as e:
        raise ReleaseError("The download couldn't be unpacked") from e
    inside = list(folder.iterdir())
    return inside[0] if len(inside) == 1 and inside[0].is_dir() else folder
