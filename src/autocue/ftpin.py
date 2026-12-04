"""
Clips sent by the camera over Wi-Fi: a small FTP server on the
prompter (pyftpdlib, in a thread of its own so it cannot stall the
prompter). A Sony camera can send each clip as it is shot, or the lot
afterwards. What arrives is laid out like a camera card (M4ROOT/CLIP,
M4ROOT/SUB for proxies), each clip dated by its own header as the
camera would have dated it on its card, so the ingest stage treats it
exactly as a card that was plugged in.

Plain FTP: the password crosses the network unhidden. That is
acceptable on the prompter's own hotspot or a studio network, not on
a public one. The account can only add files: it cannot read or
delete what is there.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import secrets
import shutil
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

PORT = 2121                             # 21 needs root
PASSIVE = range(50000, 50010)           # the ports the data comes in on
USER = "camera"
SECRET = Path.home() / ".autocue-ftp"   # the account's password, kept where only this user can read it
VIDEO = (".mp4", ".mov", ".mxf")
PROXY = re.compile(r"S\d\d$")           # C0001S03.MP4 is the proxy of C0001.MP4
SETTLED = 10.0                          # seconds a file must lie untouched to count as arrived, when the camera never said so


def available() -> bool:
    try:
        import pyftpdlib  # noqa: F401
    except ImportError:
        return False
    return True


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


def addresses() -> list[str]:
    """The prompter's addresses on the networks a camera could be on."""
    found: list[str] = []
    if not sys.platform.startswith("win"):
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            out = subprocess.run(["hostname", "-I"], capture_output=True, text=True, timeout=5).stdout
            found = [a for a in out.split() if re.fullmatch(r"\d+\.\d+\.\d+\.\d+", a)]
    # Not the tailnet's (100.64 to 100.127): a camera is never on it
    return [a for a in found if not (a.startswith("100.") and 64 <= int(a.split(".")[1]) <= 127) and not a.startswith("127.")]


class Inbox:
    """
    Args:
        folder: where what arrives is kept until it is filed (laid out as a card)
        secret: the file the account's password is kept in
        port: the port to listen on (0: any free one)
    """

    def __init__(self, folder: Path | str, secret: Path = SECRET, port: int = PORT,
                 passive: range | None = PASSIVE) -> None:
        self.folder, self.secret, self.port, self.passive = Path(folder), Path(secret), port, passive
        self.incoming = self.folder / "incoming"            # the camera's own folders, as it sends them
        self.clips = self.folder / "M4ROOT" / "CLIP"
        self.proxies = self.folder / "M4ROOT" / "SUB"
        self.problem = ""
        self.last = 0.0                                     # when anything last arrived
        self._server: Any = None
        self._thread: threading.Thread | None = None
        self._on = False

    # ------------------------------------------------------------ the account

    def password(self) -> str:
        """The account's password: made the first time it is asked for."""
        try:
            kept = json.loads(self.secret.read_text(encoding="utf-8"))["password"]
            if isinstance(kept, str) and len(kept) >= 8:
                return kept
        except (OSError, ValueError, KeyError, TypeError):
            pass
        return self.new_password()

    def new_password(self) -> str:
        # Letters and digits that are not mistaken for each other, typed on a camera's little keyboard
        made = "".join(secrets.choice("abcdefghjkmnpqrstuvwxyz23456789") for _ in range(10))
        fd = os.open(self.secret, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"password": made}, f)
        if not sys.platform.startswith("win"):
            os.chmod(self.secret, 0o600)
        if self.running:
            self.stop()
            self.start()
        return made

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
        from pyftpdlib.handlers import FTPHandler
        from pyftpdlib.servers import FTPServer
        inbox = self
        for folder in (self.incoming, self.clips, self.proxies):
            folder.mkdir(parents=True, exist_ok=True)
        authorizer = DummyAuthorizer()
        # May come in, look, make folders, add files and rename them: never read or delete
        authorizer.add_user(USER, self.password(), str(self.incoming), perm="elmwaf")

        class Handler(FTPHandler):
            # Said in the prompter's log, to tell what a camera did and did not do
            def on_login(self, username: str) -> None:
                print(f"[FTP] The camera signed in from {self.remote_ip}", flush=True)

            def on_login_failed(self, username: str, password: str) -> None:
                print(f"[FTP] A sign-in from {self.remote_ip} as '{username}' was refused", flush=True)

            def on_file_received(self, file: str) -> None:
                size = os.path.getsize(file) if os.path.exists(file) else 0
                went = inbox.file(Path(file))
                print(f"[FTP] Received {Path(file).name}, {size / 1e6:.1f} MB"
                      + ("" if went else " (not a clip: left where the camera put it)"), flush=True)

            def on_incomplete_file_received(self, file: str) -> None:
                print(f"[FTP] {Path(file).name} was cut off before it was whole", flush=True)

        Handler.authorizer = authorizer
        Handler.banner = "Autocue"
        if self.passive is not None:
            Handler.passive_ports = self.passive
        try:
            self._server = FTPServer(("0.0.0.0", self.port), Handler)
        except OSError as e:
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
        self._server = None

    # -------------------------------------------------------- what has arrived

    def file(self, path: Path) -> Path | None:
        """
        Put a file that has arrived where a card would have it: a clip
        in M4ROOT/CLIP, a proxy in M4ROOT/SUB, a sidecar beside its
        clip, each clip dated as the camera finished it. Anything else
        is left where the camera put it. Returns where it went.
        """
        suffix = path.suffix.lower()
        if suffix in VIDEO:
            target = (self.proxies if PROXY.search(path.stem) else self.clips) / path.name
        elif suffix == ".xml":
            target = self.clips / path.name
        else:
            return None
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(path, target)
            when = written(target) if suffix in VIDEO else None
            if when is not None:
                os.utime(target, (when, when))
        except OSError as e:
            logger.warning("Couldn't file %s: %s", path.name, e)
            return None
        self.last = time.time()
        return target

    def sweep(self) -> int:
        """
        File what has lain in the camera's folders untouched for a while
        (a camera that renames a file once it is whole never says it has
        arrived), and clear the folders it leaves empty. Returns how many
        were filed.
        """
        filed, now = 0, time.time()
        try:
            for path in sorted(self.incoming.rglob("*")):
                if path.is_file() and path.suffix.lower() in VIDEO + (".xml",) and now - path.stat().st_mtime > SETTLED:
                    filed += self.file(path) is not None
            for path in sorted((p for p in self.incoming.rglob("*") if p.is_dir()), reverse=True):
                with contextlib.suppress(OSError):
                    path.rmdir()                # only if empty
        except OSError:
            pass
        return filed

    def waiting(self) -> int:
        """The clips that have arrived and are not filed under a recording yet."""
        count = 0
        for folder in (self.clips, self.proxies):
            with contextlib.suppress(OSError):
                count += sum(1 for p in folder.iterdir() if p.suffix.lower() in VIDEO)
        return count

    def arriving(self) -> int:
        with contextlib.suppress(OSError):
            return sum(1 for p in self.incoming.rglob("*") if p.is_file())
        return 0

    def clear(self) -> int:
        """Remove what has arrived and not been filed. Returns the bytes freed."""
        freed = 0
        for folder in (self.clips, self.proxies, self.incoming):
            with contextlib.suppress(OSError):
                for path in list(folder.rglob("*")):
                    if path.is_file():
                        freed += path.stat().st_size
                        path.unlink()
        return freed

    def state(self) -> dict[str, Any]:
        """For the screens: the account is shown, to be typed into the camera."""
        on = self.running
        return {"available": available(), "on": on, "problem": self.problem, "port": self.port, "user": USER,
                "password": self.password() if on else "", "addresses": addresses() if on else [],
                "waiting": self.waiting() if on else 0, "arriving": self.arriving() if on else 0}

