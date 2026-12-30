"""
Clips sent by the camera over Wi-Fi: a small FTP server on the
prompter (pyftpdlib, in a thread of its own so it cannot stall the
prompter). A Sony camera can send each clip as it is shot, or the lot
afterwards. What arrives is laid out like a camera card (M4ROOT/CLIP,
M4ROOT/SUB for proxies), each clip dated by its own header as the
camera would have dated it on its card, so the ingest stage treats it
exactly as a card that was plugged in.

Each camera can have an account of its own, which says whose clips they
are, and a folder of its own to go with it. The account called "camera"
is for any camera, as before there were others. Two clips of one name
are both kept, whoever sent them: the second is laid on another card's
layout beside the first (a "shelf"). On the account any camera can use,
each address has a folder of its own to send into, so that two cameras
never carry on with each other's files.

A camera that drops off the Wi-Fi says nothing: its old session is
closed when it signs in again, if nothing has come on it for a few
seconds. A clip that was cut off is kept where the camera can carry on
with it, and is never taken for a whole one.

Plain FTP: the password crosses the network unhidden. That is
acceptable on the prompter's own hotspot or a studio network, not on
a public one. The account can only add files: it cannot read or
delete what is there.
"""

from __future__ import annotations

import contextlib
import glob
import json
import logging
import os
import re
import secrets
import socket
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from .conform.cards import CLIPS, SMALL, kept_as

logger = logging.getLogger(__name__)

PORT = 2121                             # 21 needs root
PASSIVE = range(50000, 50010)           # the ports the data comes in on
USER = "camera"
SECRET = Path.home() / ".autocue-ftp"   # the account's password, kept where only this user can read it
MAY = "elmwaf"                          # come in, look, make folders, add files and rename them: never read or delete
VIDEO = (".mp4", ".mov", ".mxf")
PROXY = re.compile(r"(S\d\d|_Proxy)$", re.IGNORECASE)      # C0001S03.MP4 is the proxy of C0001.MP4
AGAIN = re.compile(r"(C\d{4}(?:[SM]\d\d)?)_\d{1,3}$", re.IGNORECASE)    # C0001_1.MP4 is C0001.MP4, sent again
TAKEN = CLIPS + SMALL + (".xml",)       # what is filed: RAW too, and the small copies some cameras make
HELD = 3600.0                           # seconds a file that was cut off is left for the camera to carry on with
STALLED = 5.0                           # seconds without a byte before an upload is given up for its camera, back again
START = 4 << 20                         # bytes a clip stopped on its way is known by, if it is sent again
LEAST = 1 << 20                         # and the fewest: the first few are the same in all of a camera's clips
SETTLED = 10.0                          # seconds a file must lie untouched to count as arrived, when the camera never said so


def available() -> bool:
    try:
        import pyftpdlib  # noqa: F401
    except ImportError:
        return False
    return True


def own_name(name: str) -> str:
    """
    A file's name as it is on the card. A Sony that lost the network
    in the middle of a clip sends it again with "_1" on its name, also
    when it is told to overwrite. Whether it is the same clip is seen
    by what is in it, not by this.
    """
    path = Path(name)
    return AGAIN.sub(r"\1", path.stem) + path.suffix


def written(path: Path | str) -> float | None:
    """
    When the camera finished a clip, by the clip's own header (when it
    was begun, and how long it runs): what the file's time is on the
    camera's card, which a file sent over the network has lost.
    """
    from .conform.media import _boxes
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            for where, start, _end in _boxes(f, 0, f.tell()):
                if where[-1] != b"mvhd":
                    continue
                f.seek(start)
                data = f.read(32)
                if data[0] == 1:
                    made, _changed, scale, length = struct.unpack(">QQIQ", data[4:32])
                else:
                    made, _changed, scale, length = struct.unpack(">IIII", data[4:20])
                if not made or not scale:
                    return None
                return made - 2082844800 + length / scale       # the header counts from 1904
    except (OSError, struct.error, IndexError):
        pass
    return None


def whole(path: Path | str) -> bool:
    """
    Whether a clip is all there, as far as its file says. Of an MP4 or
    MOV: both the pictures and the index (moov), which cameras write
    last, lie inside the file. Of any other kind it cannot be told.
    """
    if Path(path).suffix.lower() not in (".mp4", ".mov", *SMALL):
        return True
    found = set()
    try:
        with open(path, "rb") as f:
            size, at = f.seek(0, 2), 0
            while at + 8 <= size:
                f.seek(at)
                length, kind = struct.unpack(">I4s", f.read(8))
                if length == 1:
                    length = struct.unpack(">Q", f.read(8))[0]
                length = length or size - at
                if length < 8 or at + length > size:
                    break                   # cut off here, unless it is something after all that matters
                found.add(kind)
                at += length
    except (OSError, struct.error):
        return False
    return {b"moov", b"mdat"} <= found


def beginning(path: Path | str) -> str:
    """What the first part of a clip is known by, its length with it ("" if too little has come)."""
    from .conform.cameras import _print
    try:
        size = min(START, os.path.getsize(path))
        return f"{size}:{_print(Path(path), size)}" if size >= LEAST else ""
    except OSError:
        return ""


def begins(path: Path | str, starts: set[tuple[int, str]]) -> tuple[int, str] | None:
    """Which of these clips a file begins as, if any."""
    from .conform.cameras import _print
    try:
        size = os.path.getsize(path)
        return next(((length, known) for length, known in list(starts) if length <= size and _print(Path(path), length) == known), None)
    except OSError:
        return None


class Nowhere:
    """In place of the file a clip is written to, once it isn't wanted: what comes of it is thrown away."""

    closed = False

    def __init__(self, name: str) -> None:
        self.name = name

    def write(self, chunk: bytes) -> int:
        return len(chunk)

    def close(self) -> None:
        self.closed = True


def main_address() -> str:
    """The address this machine's own traffic leaves from ("" if there is no way out)."""
    with contextlib.suppress(OSError), socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect(("10.255.255.255", 1))        # nothing is sent: it only says which address would be used
        address = str(s.getsockname()[0])
        return "" if address.startswith("127.") else address
    return ""


def addresses() -> list[str]:
    """The prompter's addresses on the networks a camera could be on, the one to use first."""
    found: list[str] = []
    if not sys.platform.startswith("win"):
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            out = subprocess.run(["hostname", "-I"], capture_output=True, text=True, timeout=5).stdout
            found = [a for a in out.split() if re.fullmatch(r"\d+\.\d+\.\d+\.\d+", a)]
    first = main_address() if found else ""
    found.sort(key=lambda a: a != first)
    # Not the tailnet's (100.64 to 100.127): a camera is never on it
    return [a for a in found if not (a.startswith("100.") and 64 <= int(a.split(".")[1]) <= 127) and not a.startswith("127.")]


class Tray:
    """What one account has sent: its own folder, laid out as a card, with more beside it where names clash."""

    def __init__(self, folder: Path | str) -> None:
        self.folder = Path(folder)
        self.incoming = self.folder / "incoming"            # the camera's own folders, as it sends them
        self.clips = self.folder / "M4ROOT" / "CLIP"
        self.proxies = self.folder / "M4ROOT" / "SUB"
        self.last = 0.0                                     # when anything last arrived
        self.open: set[str] = set()                         # what is being received now
        self.cut_off: dict[str, float] = {}                 # what was cut off, and when
        self.thrown: set[str] = set()                       # stopped by the person, and still being sent
        self.signed_in = 0                                  # sessions open now: their folders are not to be cleared away
        self.aside = self.folder / "incomplete"             # cut off, and its camera began again from the start
        self._lock = threading.RLock()                      # files are put away from the server's thread and the prompter's

    def make(self) -> None:
        for folder in (self.incoming, self.clips, self.proxies):
            folder.mkdir(parents=True, exist_ok=True)

    def shelves(self) -> list[Path]:
        """The folders laid out as cards: the first, then any made for clips whose names were taken."""
        more = self.folder / "more"
        found: list[Path] = []
        with contextlib.suppress(OSError):
            found = sorted((d for d in more.iterdir() if d.is_dir() and d.name.isdigit()), key=lambda d: int(d.name))
        return [self.folder, *found]

    def _shelf_for(self, path: Path, sub: str, name: str) -> Path:
        """
        Where a file goes: with the rest of its own clip if that is here,
        else on the first shelf with room for its name.
        """
        from .conform.cameras import of_one_clip, replaces, root
        free = None
        shelves = self.shelves()
        for shelf in shelves:
            target = shelf / "M4ROOT" / sub / name
            if target.exists():
                if replaces(path, target) or replaces(target, path):
                    return shelf            # sent again (or one of the two was cut short)
                continue
            kin = [of_one_clip(path, p) for d in ("CLIP", "SUB") if (shelf / "M4ROOT" / d).is_dir()
                   for p in (shelf / "M4ROOT" / d).iterdir() if root(p.name) == root(name)]
            if False in kin:
                continue
            if True in kin:
                return shelf
            free = free or shelf
        return free or self.folder / "more" / str(len(shelves) + 1 if len(shelves) == 1 else int(shelves[-1].name) + 1)

    def file(self, path: Path) -> Path | None:
        """
        Put a file that has arrived where a card would have it: a clip
        in M4ROOT/CLIP, a proxy in M4ROOT/SUB, a sidecar beside its
        clip, each clip dated as the camera finished it. Never over
        another clip: one of the same name goes on another shelf.
        Anything else is left where the camera put it. Returns where it
        went.
        """
        from .conform.cameras import replaces
        suffix = path.suffix.lower()
        name = kept_as(path) if suffix in SMALL else own_name(path.name)
        if suffix in CLIPS + SMALL:
            sub = "SUB" if PROXY.search(Path(name).stem) else "CLIP"
        elif suffix == ".xml":
            sub = "CLIP"
        else:
            return None
        with self._lock:
            try:
                if not whole(path):
                    if any(replaces(there, path) for there in self._named(sub, name)):
                        path.unlink()       # the start of a clip that is here whole
                    return None             # held back, for the camera to carry on with
                target = self._shelf_for(path, sub, name) / "M4ROOT" / sub / name
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists() and not replaces(path, target):
                    path.unlink()           # the start of a clip that is here whole
                    return target
                os.replace(path, target)
                when = written(target) if suffix != ".xml" else None
                if when is not None:
                    os.utime(target, (when, when))
                for start in [p for p in (*self.aside.glob("*/*"), *self.incoming.rglob("*")) if own_name(p.name) == own_name(path.name)]:
                    if start.is_file() and str(start) not in self.open and replaces(target, start):
                        start.unlink()      # it has come whole since
                        self.cut_off.pop(str(start), None)
                        if self.aside in start.parents:
                            start.parent.rmdir()
            except OSError as e:
                logger.warning("Couldn't file %s: %s", path.name, e)
                return None
        self.last = time.time()
        return target

    def _named(self, sub: str, name: str) -> list[Path]:
        return [p for shelf in self.shelves() if (p := shelf / "M4ROOT" / sub / name).is_file()]

    def set_aside(self, path: Path) -> None:
        """Keep what came of a clip before its camera begins it again: the new one may be another clip of that name."""
        from .conform.cameras import replaces
        with self._lock, contextlib.suppress(OSError):
            if not path.is_file() or not path.stat().st_size:
                return
            for start in list(self.aside.glob(f"*/{glob.escape(path.name)}")):
                if replaces(path, start):
                    start.unlink()          # no more than the start of this one
                    start.parent.rmdir()
            n = 1 + max((int(d.name) for d in self.aside.glob("*") if d.name.isdigit()), default=0)
            (self.aside / str(n)).mkdir(parents=True)
            os.replace(path, self.aside / str(n) / path.name)

    def throw_away(self, path: Path) -> None:
        """
        A clip on its way isn't wanted. The camera is left to send it to the end, into nothing (Upload.handle_read): cut
        off, it would only begin again, and the clips after it would wait.
        """
        with self._lock:
            if str(path) in self.open:
                self.thrown.add(str(path))
            else:
                path.unlink(missing_ok=True)
                self.cut_off.pop(str(path), None)

    def over(self, file: str) -> bool:
        """The sending of a file has ended. True if it wasn't wanted, and nothing of it is kept."""
        self.open.discard(file)
        if file not in self.thrown:
            return False
        self.thrown.discard(file)
        self.cut_off.pop(file, None)
        with contextlib.suppress(OSError):
            Path(file).unlink(missing_ok=True)
        return True

    def forget(self, name: str) -> int:
        """Remove what came of a clip that was cut off. Returns how many files that was."""
        gone = 0
        with self._lock, contextlib.suppress(OSError):
            for path in [*self.aside.glob("*/*"), *self.incoming.rglob("*")]:
                if path.name == name and path.is_file() and str(path) not in self.open and (self.aside in path.parents or not whole(path)):
                    path.unlink()
                    self.cut_off.pop(str(path), None)
                    gone += 1
                    if self.aside in path.parents:
                        path.parent.rmdir()
        return gone

    def incomplete(self) -> list[str]:
        """The clips that were cut off and are not here whole: kept, and never filed as they are."""
        now, found = time.time(), []
        with contextlib.suppress(OSError):
            found = [p.name for p in self.aside.glob("*/*") if p.is_file()]
            found += [p.name for p in self.incoming.rglob("*") if p.is_file() and p.suffix.lower() in TAKEN and str(p) not in self.open
                      and (str(p) in self.cut_off or now - p.stat().st_mtime > SETTLED) and not whole(p)]
        return sorted(set(found))

    def sweep(self) -> int:
        """
        File what has lain in the camera's folders untouched for a while
        (a camera that renames a file once it is whole never says it has
        arrived), and clear the folders it leaves empty. Returns how many
        were filed.
        """
        filed, now = 0, time.time()
        self.cut_off = {name: at for name, at in list(self.cut_off.items()) if now - at < HELD}
        try:
            for path in sorted(self.incoming.rglob("*")):
                if str(path) in self.open or str(path) in self.cut_off:
                    continue                    # still coming, or to be carried on with
                if path.is_file() and path.suffix.lower() in TAKEN and now - path.stat().st_mtime > SETTLED:
                    filed += self.file(path) is not None
            for path in [] if self.signed_in else sorted((p for p in self.incoming.rglob("*") if p.is_dir()), reverse=True):
                with contextlib.suppress(OSError):
                    path.rmdir()                # only if empty
        except OSError:
            pass
        return filed

    @staticmethod
    def clips_on(shelf: Path) -> int:
        count = 0
        for sub in ("CLIP", "SUB"):
            with contextlib.suppress(OSError):
                count += sum(1 for p in (shelf / "M4ROOT" / sub).iterdir() if p.suffix.lower() in CLIPS)
        return count

    def waiting(self) -> int:
        """The clips that have arrived and are not filed under a recording yet."""
        return sum(self.clips_on(shelf) for shelf in self.shelves())

    def receiving(self) -> list[tuple[str, str, int]]:
        """What is on its way in: (path, name, bytes so far). A camera does not say how long a file will be."""
        with contextlib.suppress(OSError):
            left = set(self.incomplete())
            return [(str(p), p.name, p.stat().st_size) for p in sorted(self.incoming.rglob("*"))
                    if p.is_file() and p.suffix.lower() in CLIPS and str(p) not in self.thrown and (str(p) in self.open or p.name not in left)]
        return []

    def arriving(self) -> int:
        with contextlib.suppress(OSError):
            left = set(self.incomplete())
            return sum(1 for p in self.incoming.rglob("*") if p.is_file() and (str(p) in self.open or p.name not in left))
        return 0

    def clear(self) -> int:
        """Remove what has arrived and not been filed. Returns the bytes freed."""
        freed = 0
        with self._lock:
            for folder in (self.folder / "M4ROOT", self.folder / "more", self.incoming, self.aside):
                with contextlib.suppress(OSError):
                    for path in list(folder.rglob("*")):
                        if path.is_file() and str(path) not in self.open:
                            freed += path.stat().st_size
                            path.unlink()
        return freed


class Inbox(Tray):
    """
    The server, with a tray for the account any camera can use (itself)
    and one for each camera that has an account of its own.

    Args:
        folder: where what arrives is kept until it is filed (laid out as a card)
        secret: the file the accounts and their passwords are kept in
        port: the port to listen on (0: any free one)
    """

    def __init__(self, folder: Path | str, secret: Path = SECRET, port: int = PORT,
                 passive: range | None = PASSIVE) -> None:
        super().__init__(folder)
        self.secret, self.port, self.passive = Path(secret), port, passive
        self.problem = ""
        self._server: Any = None
        self._authorizer: Any = None
        self._thread: threading.Thread | None = None
        self._on = False
        self._trays: dict[str, Tray] = {}
        self.unwanted: set[tuple[int, str]] = set()         # how the clips begin that the person stopped (beginning)
        self.awaited: set[tuple[int, str]] = set()          # and those let in after all, that the camera is to send again
        self.turned_away: dict[tuple[int, str], float] = {}     # the stopped ones it sent again, and when
        self.arrived: set[tuple[int, str]] = set()          # those of either that are here whole after all

    # ------------------------------------------------------------ the account

    def _kept(self) -> dict[str, Any]:
        try:
            kept = json.loads(self.secret.read_text(encoding="utf-8"))
            return kept if isinstance(kept, dict) else {}
        except (OSError, ValueError):
            return {}

    def _keep(self, kept: dict[str, Any]) -> None:
        """Write the accounts down, where only this user can read them, all or nothing."""
        partial = self.secret.with_name(self.secret.name + ".new")
        partial.unlink(missing_ok=True)
        fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(kept, f)
        partial.replace(self.secret)

    @staticmethod
    def _made_up() -> str:
        # Letters and digits that are not mistaken for each other, typed on a camera's little keyboard
        return "".join(secrets.choice("abcdefghjkmnpqrstuvwxyz23456789") for _ in range(10))

    def password(self) -> str:
        """The password of the account any camera can use: made the first time it is asked for."""
        kept = self._kept().get("password")
        return kept if isinstance(kept, str) and len(kept) >= 8 else self.new_password()

    def new_password(self, ident: str | None = None) -> str:
        """A new password for one camera's account, or for the one any camera can use."""
        kept, made = self._kept(), self._made_up()
        if ident is None:
            kept["password"] = made
        else:
            kept["cameras"][ident]["password"] = made
        self._keep(kept)
        if self._authorizer is not None:
            user = USER if ident is None else ident
            if user in self._authorizer.user_table:
                self._authorizer.user_table[user]["pwd"] = made
        return made

    def accounts(self) -> dict[str, dict[str, Any]]:
        """The cameras with accounts of their own: {id (its user name): {name, password, multicam, body}}."""
        found = self._kept().get("cameras")
        return {k: v for k, v in found.items() if isinstance(v, dict) and v.get("password")} if isinstance(found, dict) else {}

    def tray(self, ident: str) -> Tray:
        if ident not in self._trays:
            self._trays[ident] = Tray(self.folder / "cameras" / ident)
        return self._trays[ident]

    def trays(self) -> list[tuple[str, dict[str, Any], Tray]]:
        """Every tray with its account's id and what is known of its camera; the shared one first, with neither."""
        return [("", {}, self), *((k, about, self.tray(k)) for k, about in self.accounts().items())]

    def add(self, name: str, multicam: str = "") -> str:
        """Give a camera an account of its own. Returns its id; raises ValueError with why not."""
        name = " ".join(name.split())[:40]
        kept = self._kept()
        cameras = kept.setdefault("cameras", {})
        if not name:
            raise ValueError("Give the camera a name")
        self._free(cameras, name, multicam)
        base = re.sub(r"[^a-z0-9]", "", name.lower())[:12] or "cam"
        ident, n = base, 2
        while ident == USER or ident in cameras or (self.folder / "cameras" / ident).exists():
            ident, n = f"{base}{n}", n + 1
        cameras[ident] = {"name": name, "password": self._made_up(), "multicam": multicam}
        self._keep(kept)
        self._admit(ident, cameras[ident])
        return ident

    @staticmethod
    def _free(cameras: dict[str, Any], name: str, multicam: str, but: str = "") -> None:
        others = [about for k, about in cameras.items() if k != but]
        if any(str(about.get("name")).lower() == name.lower() for about in others):
            raise ValueError("Another camera has that name")
        if multicam and any(about.get("multicam") == multicam for about in others):
            raise ValueError("Another camera's login is already linked to that one")

    def change(self, ident: str, name: str | None = None, multicam: str | None = None) -> None:
        """Rename a camera, or say which one it is in multicam. Its user name stays: the camera has it typed in."""
        kept = self._kept()
        about = (kept.get("cameras") or {}).get(ident)
        if about is None:
            raise ValueError("There is no such camera")
        name = about["name"] if name is None else " ".join(name.split())[:40]
        multicam = about.get("multicam", "") if multicam is None else multicam
        if not name:
            raise ValueError("Give the camera a name")
        self._free(kept["cameras"], name, multicam, ident)
        about.update(name=name, multicam=multicam)
        self._keep(kept)

    def remove(self, ident: str) -> None:
        """Take a camera's account away. Not while clips it sent are still to be filed."""
        kept = self._kept()
        if ident not in (kept.get("cameras") or {}):
            raise ValueError("There is no such camera")
        tray = self.tray(ident)
        if tray.waiting() or tray.arriving() or tray.incomplete():
            raise ValueError("Clips it sent are not filed under a session yet")
        del kept["cameras"][ident]
        self._keep(kept)
        self._trays.pop(ident, None)
        if self._authorizer is not None and ident in self._authorizer.user_table:
            self._authorizer.remove_user(ident)

    def camera_with(self, body: tuple[str, str]) -> str:
        """Which camera's account a body (its model and serial number) sends by, if one of its clips has come that way."""
        return next((k for k, about in self.accounts().items() if all(body) and about.get("body") == list(body)), "")

    def learn(self, ident: str, body: tuple[str, str]) -> None:
        """Note the body an account's clips say they are from, so that its card is known for the same camera."""
        kept = self._kept()
        about = (kept.get("cameras") or {}).get(ident)
        if about is not None and all(body) and not about.get("body") and not self.camera_with(body):
            about["body"] = list(body)
            self._keep(kept)

    def _admit(self, ident: str, about: dict[str, Any]) -> None:
        if self._authorizer is not None:
            tray = self.tray(ident)
            tray.make()
            self._authorizer.add_user(ident, about["password"], str(tray.incoming), perm=MAY)

    # ------------------------------------------------------------- the server

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> bool:
        """Begin listening. False (with why in `problem`) if it cannot."""
        if self.running:
            return True
        if not available():
            self.problem = "Receiving over Wi-Fi needs pyftpdlib, which is not installed on the prompter (see pi/README.txt)"
            return False
        from pyftpdlib.authorizers import DummyAuthorizer
        from pyftpdlib.handlers import DTPHandler, FTPHandler
        from pyftpdlib.ioloop import IOLoop
        from pyftpdlib.servers import FTPServer
        inbox = self
        self.make()
        authorizer = self._authorizer = DummyAuthorizer()
        authorizer.add_user(USER, self.password(), str(self.incoming), perm=MAY)
        for ident, about in self.accounts().items():
            self._admit(ident, about)
        here: list[tuple[Any, str, str]] = []           # who is signed in: (session, account, address)

        class Upload(DTPHandler):
            timeout = 60                    # one that stalls and whose camera never comes back is given up too
            heard = 0.0                     # when a byte last came
            looked = False                  # whether it has been seen to be a clip that was stopped before

            def handle_read(self) -> None:
                self.heard = time.monotonic()
                super().handle_read()
                file = self.file_obj
                if file is None or file.closed or isinstance(file, Nowhere):
                    return
                tray = self.cmd_channel._tray()
                if not self.looked and file.name not in tray.thrown and inbox.unwanted and file.tell() >= START:
                    self.looked = True
                    file.flush()
                    if again := begins(file.name, inbox.unwanted):
                        tray.thrown.add(file.name)
                        inbox.turned_away[again] = time.time()
                if file.name in tray.thrown:
                    file.close()
                    self.file_obj = Nowhere(file.name)
                    with contextlib.suppress(OSError):
                        os.unlink(file.name)

            handle_read_event = handle_read

            def handle_close(self) -> None:
                # The library takes any end for a good one. A connection that was lost, not closed, is not
                lost = isinstance(sys.exc_info()[1], OSError)
                with contextlib.suppress(OSError):
                    lost = lost or bool(self.socket.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR))
                if lost and self.receive and not self._closed:
                    self._resp = ("426 The connection was lost: send the rest.", logger.debug)
                    self.close()
                else:
                    super().handle_close()

        class Handler(FTPHandler):
            # Said in the prompter's log, to tell what a camera did and did not do
            # Every file is taken as it is. A client that does not ask for "binary" is in FTP's text mode, where the
            # library drops bytes from an upload on Linux (its line ends are made the system's): a clip would be ruined
            _current_type = property(lambda self: "i", lambda self, asked: None)

            def _tray(self) -> Tray:
                return inbox if self.username == USER else inbox.tray(self.username)

            def on_login(self, username: str) -> None:
                self.taking: dict[str, float] = {}          # the files it is sending, and since when
                self._drop_stalled()
                self.ioloop.call_later(STALLED, self._look_again)
                self._tray().signed_in += 1
                if username == USER or any(who == username and ip != self.remote_ip for _s, who, ip in here):
                    # Any camera may be on this account, or two are on one: each has a folder of its own, or they could
                    # write the one file, or carry on with each other's
                    apart = self._tray().incoming / ("from " + re.sub(r"[^0-9a-fA-F.]", "-", self.remote_ip))
                    apart.mkdir(parents=True, exist_ok=True)
                    self.fs = self.abstracted_fs(str(apart), self)
                here.append((self, username, self.remote_ip))
                name = "The camera" if username == USER else inbox.accounts().get(username, {}).get("name", username)
                print(f"[FTP] {name} signed in from {self.remote_ip}", flush=True)

            def _drop_stalled(self) -> None:
                """
                A camera that lost the Wi-Fi is back, and its old session does not know: close it, and what
                it was sending can be carried on with. Not one that bytes still come on, which is
                a camera with two connections. An account of one camera's own is its, whatever its address now is.
                """
                for old, who, ip in list(here):
                    if old is self or who != self.username or (who == USER and ip != self.remote_ip) or not old.taking:
                        continue
                    channel = getattr(old, "data_channel", None)
                    heard = max(getattr(channel, "heard", 0.0), *old.taking.values())
                    if time.monotonic() - heard >= STALLED:
                        print(f"[FTP] The connection from {ip} went quiet and its camera is back: closed", flush=True)
                        old.close()
                        old.on_disconnect()             # the library says so only later

            def _look_again(self) -> None:
                if not self._closed:
                    self._drop_stalled()

            def on_disconnect(self) -> None:
                if any(entry[0] is self for entry in here):
                    tray = self._tray()
                    tray.signed_in = max(0, tray.signed_in - 1)
                    for file in self.taking:                # its data never came: nothing else will say so
                        if tray.over(file):
                            continue
                        tray.cut_off[file] = time.time()
                    self.taking = {}
                here[:] = [entry for entry in here if entry[0] is not self]

            def on_login_failed(self, username: str, password: str) -> None:
                print(f"[FTP] A sign-in from {self.remote_ip} as '{username}' was refused", flush=True)

            def ftp_STOR(self, file: str, mode: str = "w") -> Any:
                tray = self._tray()
                if file in tray.open:
                    self._drop_stalled()
                if file in tray.open:
                    self.respond("450 That file is being sent already.")
                    return None
                if mode == "w" and not self._restart_position:
                    tray.set_aside(Path(file))
                started = super().ftp_STOR(file, mode)
                if started is not None:
                    self.taking[file] = time.monotonic()
                    tray.open.add(file)
                    tray.cut_off.pop(file, None)
                return started

            def on_file_received(self, file: str) -> None:
                tray = self._tray()
                self.taking.pop(file, None)
                if tray.over(file):
                    print(f"[FTP] {Path(file).name} was sent, but it had been stopped: not kept", flush=True)
                    return
                size = os.path.getsize(file) if os.path.exists(file) else 0
                if not whole(file):
                    self.on_incomplete_file_received(file)
                    return
                known = inbox.unwanted | inbox.awaited
                if known and (it := begins(file, known)):
                    inbox.arrived.add(it)
                went = tray.file(Path(file))
                print(f"[FTP] Received {Path(file).name}, {size / 1e6:.1f} MB"
                      + ("" if went else " (not a clip: left where the camera put it)"), flush=True)

            def on_incomplete_file_received(self, file: str) -> None:
                tray = self._tray()
                self.taking.pop(file, None)
                if tray.over(file):
                    return
                tray.cut_off[file] = time.time()
                print(f"[FTP] {Path(file).name} was cut off before it was whole", flush=True)

        Handler.dtp_handler = Upload
        Handler.authorizer = authorizer
        Handler.banner = "Autocue"
        if self.passive is not None:
            Handler.passive_ports = self.passive
        loop = IOLoop()             # its own: the library's is shared, and one server's stopping closes the other's connections
        try:
            self._server = FTPServer(("0.0.0.0", self.port), Handler, ioloop=loop)
        except OSError as e:
            loop.close()
            self.problem = f"Couldn't listen for the camera on port {self.port} ({e.strerror or e})"
            return False
        self.port = self._server.address[1]
        self.problem = ""
        self._on = True
        self._thread = threading.Thread(target=self._serve, name="ftp-inbox", daemon=True)
        self._thread.start()
        return True

    def _serve(self) -> None:
        server = self._server
        try:
            while self._on:
                server.serve_forever(timeout=0.5, blocking=False)
        except Exception:                   # the prompter carries on without it
            logger.exception("The FTP server stopped")
        finally:
            with contextlib.suppress(Exception):
                server.close_all()

    def stop(self) -> None:
        self._on = False
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout=5.0)
        self._server = self._authorizer = None
        for _ident, _about, tray in self.trays():
            tray.open.clear()
            tray.signed_in = 0

    # -------------------------------------------------------- all the trays

    def waiting_in_all(self) -> int:
        return sum(tray.waiting() for _ident, _about, tray in self.trays())

    def clear_all(self) -> int:
        """Remove what has arrived from any camera and not been filed. Returns the bytes freed."""
        return sum(tray.clear() for _ident, _about, tray in self.trays())

    def cards(self) -> list[tuple[str, Path, str, dict[str, Any], int]]:
        """What has come, as cards: (its key after the inbox's own, where, the account's id, its camera, how many clips)."""
        found = []
        for ident, about, tray in self.trays():
            tray.sweep()
            for n, shelf in enumerate(tray.shelves(), 1):
                clips = tray.clips_on(shelf)
                if clips or (not ident and n == 1):
                    found.append(((f":{ident}" if ident else "") + (f"#{n}" if n > 1 else ""), shelf, ident, about, clips))
        return found

    def state(self) -> dict[str, Any]:
        """For the screens: the account is shown, to be typed into the camera."""
        on = self.running
        return {"available": available(), "on": on, "problem": self.problem, "port": self.port, "user": USER,
                "password": self.password() if on else "", "addresses": addresses() if on else [],
                "waiting": self.waiting_in_all() if on else 0,
                "incomplete": sorted({n for _i, _a, tray in self.trays() for n in tray.incomplete()}) if on else [],
                "arriving": sum(tray.arriving() for _i, _a, tray in self.trays()) if on else 0,
                "cameras": [{"id": k, "name": about["name"], "user": k, "password": about["password"] if on else "",
                             "multicam": about.get("multicam", ""), "waiting": tray.waiting()}
                            for k, about, tray in self.trays() if k]}

