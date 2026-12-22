"""
Software update: is there a newer PiPrompter and multicam, and putting them in when somebody asks.

What is offered comes from one signed file (releases.py). Nothing here takes an address, a file name or a command
from a page: a page can only say "check", "install the update numbered so and so" (the one it was shown) or "switch
back". Each version is installed in a folder of its own while the running one carries on. Then ~/apps/update.json says
what to change over to, the prompter is restarted, and the launcher (pi/launcher.py) does the changing, the watching
and, if need be, the going back.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import json
import logging
import os
import platform
import shutil
import subprocess
import sys
import time
import zipfile
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

import aiohttp

from . import __version__, releases
from .releases import MANIFEST, SIGNATURE, Release, ReleaseError
from .safefile import write_safely

logger = logging.getLogger(__name__)

EVERY = 6 * 3600
SOON = 60               # after a start, once the prompter has settled
AGAIN = 3600            # after a check that couldn't be made
ROOM = 2 * 1024 ** 3    # free space wanted before anything is fetched
BATTERY = 30            # percent, without a charger
HOSTS = ("github.com", ".githubusercontent.com")        # where GitHub sends a download on to
PYPI = "https://pypi.org/simple"
RESTART = ["sudo", "-n", "systemctl", "restart", "autocue"]
CONFIG = ".autocue.yaml"

Notify = Callable[[dict[str, Any]], Awaitable[None]]


class Fetcher:
    """Downloads over https from GitHub, and nowhere else."""

    def allowed(self, url: str) -> bool:
        u = urlsplit(url)
        host = u.hostname or ""
        return u.scheme == "https" and u.port in (None, 443) and (host == HOSTS[0] or host.endswith(HOSTS[1]))

    def address(self, url: str) -> str:
        """Where it is really asked for: the tests have a GitHub of their own."""
        return url

    async def get(self, url: str, to: Path, most: int, progress: Callable[[int], None] | None = None) -> None:
        """All of it into a file, or ReleaseError. Never more than it should be."""
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None, connect=20, sock_read=60)) as c:
                for _ in range(6):
                    if not self.allowed(url):
                        raise ReleaseError("The update was sent on to somewhere it shouldn't be, so it was refused")
                    async with c.get(self.address(url), allow_redirects=False, headers={"User-Agent": "PiPrompter"}) as r:
                        if r.status in (301, 302, 303, 307, 308):
                            url = urljoin(url, r.headers.get("Location", ""))
                            continue
                        if r.status == 404:
                            raise ReleaseError("There is no update to be had yet")
                        if r.status != 200:
                            raise ReleaseError(f"GitHub isn't answering as it should ({r.status}). Try again later")
                        got = 0
                        with to.open("wb") as f:
                            async for chunk in r.content.iter_chunked(1 << 16):
                                got += len(chunk)
                                if got > most:
                                    raise ReleaseError("The download is bigger than it should be, so it was refused")
                                f.write(chunk)
                                if progress:
                                    progress(got)
                        return
                raise ReleaseError("The update was sent on too many times")
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            raise ReleaseError("Couldn't reach GitHub. Is the prompter on the internet?") from e


class Busy(ReleaseError):
    """Not now: says why."""


def at_home(address: str, headers: Any) -> bool:
    """
    Whether a request comes from this prompter or its own network: not through the internet entrance, nor over Tailscale
    (nobody may be near the Pi if it goes wrong), nor by way of something passing it on.
    """
    if any(headers.get(h) for h in ("X-Forwarded-For", "X-Forwarded-Host", "Forwarded", "Tailscale-User-Login")):
        return False
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return ip.is_loopback or ip.is_private


class Updates:
    def __init__(self, notify: Notify, busy: Callable[[], str], *, home: Path | None = None, settings: Path | None = None,
                 multicam: Callable[[], Awaitable[dict[str, Any]]] | None = None, battery: Callable[[], tuple[float | None, bool]] | None = None,
                 port: int = 8000, multicam_port: Callable[[], int] = lambda: 8080, keys: Path = releases.KEYS, fetcher: Fetcher | None = None,
                 launched: bool | None = None, restart: list[str] | None = None) -> None:
        self.notify, self.busy = notify, busy
        self.home = home or Path.home()
        self.apps = self.home / "apps"
        self.settings = settings or Path.cwd() / CONFIG
        self.multicam = multicam
        self.battery = battery or (lambda: (None, True))
        self.port, self.multicam_port = port, multicam_port
        self.keys, self.fetcher = keys, fetcher or Fetcher()
        # Only a prompter the launcher started can change over: anywhere else there is nothing to go back
        self.launched = "PIPROMPTER_LAUNCHER" in os.environ if launched is None else launched
        self.restart = restart or RESTART
        self.here = (f"{sys.version_info[0]}.{sys.version_info[1]}", platform.machine().lower())
        self.cache = self.home / ".cache" / "piprompter" / "update"
        self.phase, self.progress, self.problem = "", 0.0, ""       # "", checking, downloading, installing, restarting
        self.offer: Release | None = None
        self.checked = 0.0
        self.found: dict[str, Any] = {}     # what multicam said last
        self.task: asyncio.Task[None] | None = None
        self.kept = self._read(self.apps / "updates.json")      # {"seen": number, "told": time}
        self._told = 0.0

    # ------------------------------------------------------------------- files

    @staticmethod
    def _read(path: Path) -> dict[str, Any]:
        try:
            d = json.loads(path.read_text(encoding="utf-8"))
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def _keep(self) -> None:
        self.apps.mkdir(parents=True, exist_ok=True)
        write_safely(self.apps / "updates.json", json.dumps(self.kept))

    def root(self, app: str) -> Path:
        return self.apps / "piprompter" if app == "piprompter" else self.home / "multicam" / "releases"

    def whole(self, app: str, ver: str) -> bool:
        return (self.root(app) / ver / (".complete" if app == "piprompter" else "release.json")).is_file()

    # ------------------------------------------------------------- for the screens

    def running(self) -> dict[str, str]:
        out = {"piprompter": __version__}
        if self.found.get("version"):
            out["multicam"] = str(self.found["version"])
        return out

    def newer(self) -> dict[str, str]:
        """What the offer would change, or nothing if it changes nothing. Raises if any of it is older than what runs."""
        if self.offer is None:
            return {}
        now, new = self.running(), {}
        for app, ver in self.offer.pair().items():
            if app not in now:
                continue        # no multicam here: the prompter is updated by itself
            if releases.version(ver) < releases.version(now[app]):
                raise ReleaseError("The newest update is older than what is running, so it was refused")
            if ver != now[app]:
                new[app] = ver
        return new

    def before(self) -> dict[str, str]:
        """The versions to switch back to: those before the last update, if they are still here and it is what runs."""
        last = self._read(self.apps / "update.json")
        old, new = last.get("from"), last.get("to")
        if last.get("phase") != "done" or not isinstance(old, dict) or not isinstance(new, dict) or not old:
            return {}
        now = self.running()
        if any(now.get(app) != new.get(app) or not self.whole(app, str(v)) for app, v in old.items()):
            return {}
        return {str(k): str(v) for k, v in old.items()}

    def why_not(self) -> str:
        """Why nothing can be put in now, in words; nothing if it can."""
        if not self.launched:
            return "This prompter isn't set up to update itself yet"
        if self.phase in ("downloading", "installing", "restarting"):
            return "An update is being put in"
        if self.offer and (self.offer.python, self.offer.machine) != self.here:
            return f"This update is for a Raspberry Pi with Python {self.offer.python}, and this one has {self.here[0]}. It needs a newer " \
                   "Raspberry Pi OS first"
        try:
            if not self.found.get("version") and os.path.lexists(self.home / "multicam" / "current"):
                return "multicam isn't answering. Restart it first"
            if self.found.get("installed") and self.found["installed"] != self.found.get("version"):
                return "multicam is waiting for a restart. Restart it first"
            level, power = self.battery()
            if level is not None and level < BATTERY and not power:
                return f"The battery is at {round(level)}%. Plug in the charger first"
            if shutil.disk_usage(self.home).free < ROOM:
                return "There isn't enough free space: 2 GB is needed"
        except OSError:
            return "The free space couldn't be read"
        return self.at_work()

    def at_work(self) -> str:
        return "A camera is recording" if self.found.get("recording") else self.busy()

    def last(self) -> dict[str, Any] | None:
        """How the last update went, until somebody has seen it."""
        s = self._read(self.apps / "update.json")
        if s.get("phase") not in ("done", "undone") or s.get("at", 0) <= self.kept.get("told", 0):
            return None
        if s["phase"] == "undone":
            return {"ok": False, "message": f"The update didn't work ({s.get('why') or 'it did not start'}), so the prompter went back "
                                            "to the version before. Your recordings and settings are as they were."}
        return {"ok": True, "message": "Switched back to the version before" if s.get("back") else "The update is in"}

    def state(self) -> dict[str, Any]:
        try:
            new, problem = self.newer(), self.problem
        except ReleaseError as e:
            new, problem = {}, str(e)
        return {"type": "updates", "ready": self.launched, "running": self.running(), "phase": self.phase,
                "progress": round(self.progress, 2), "problem": problem, "checked": round(self.checked),
                "offer": {"number": self.offer.number, "versions": new, "notes": self.offer.notes, "pages": {
                    app: f"https://github.com/{releases.OWNER}/{releases.APPS[app]}/releases/tag/v{v}" for app, v in new.items()}}
                if new and self.offer else None,
                "why_not": self.why_not(), "back": self.before(), "last": self.last(),
                "sony": bool((self.found.get("helper") or {}).get("rebuild_needed"))}

    async def tell(self) -> None:
        self._told = time.monotonic()
        await self.notify(self.state())

    async def seen(self) -> None:
        self.kept["told"] = int(time.time())
        await asyncio.to_thread(self._keep)
        await self.tell()

    # ------------------------------------------------------------------ checking

    async def look(self) -> None:
        """What multicam is running (GET /api/version, or /api/ping before 0.15)."""
        if self.multicam is not None:
            self.found = await self.multicam()

    async def check(self) -> bool:
        """Read the signed file and see. False if that couldn't be done (state() says why)."""
        if self.phase:
            return True
        self.phase, self.problem = "checking", ""
        await self.tell()
        try:
            await self.look()
            await asyncio.to_thread(self.cache.mkdir, parents=True, exist_ok=True)
            data, sig = self.cache / "new.json", self.cache / "new.sig"
            await self.fetcher.get(releases.FEED + MANIFEST, data, releases.SMALL)
            await self.fetcher.get(releases.FEED + SIGNATURE, sig, releases.SMALL)
            self.offer = await asyncio.to_thread(self._genuine, data.read_bytes(), sig.read_bytes())
            self.checked = time.time()
            return True
        except ReleaseError as e:
            self.problem = str(e)
            return False
        except OSError as e:
            self.problem = f"The update couldn't be read: {e.strerror or 'a problem with the card'}"
            return False
        finally:
            self.phase = ""
            await self.tell()

    def _genuine(self, data: bytes, sig: bytes) -> Release:
        releases.check_signature(data, sig, self.keys)
        release = releases.read(data)
        if release.number < int(self.kept.get("seen") or 0):
            raise ReleaseError("An older update was sent in place of the newest, so it was refused")
        if release.number > int(self.kept.get("seen") or 0):
            self.kept["seen"] = release.number
            self._keep()
        return release

    async def run(self) -> None:
        """Look at start-up and every six hours. Never installs anything."""
        await asyncio.to_thread(self.tidy)
        await asyncio.sleep(SOON)
        while True:
            try:
                good = await self.check()
            except Exception:
                logger.exception("Updates: the check failed")
                good = False
            await asyncio.sleep(EVERY if good else AGAIN)

    # ---------------------------------------------------------------- installing

    def _may(self) -> None:
        why = self.why_not()
        if why:
            raise Busy(why)

    async def install(self, number: Any) -> None:
        """Start putting in the update a page was shown. Raises ReleaseError with why not."""
        await self.look()
        if self.offer is None or type(number) is not int or number != self.offer.number or not self.newer():
            raise ReleaseError("That update isn't the newest any more. Check again")
        self._may()
        self._begin(self._install(self.offer, self.newer()))

    async def switch_back(self) -> None:
        await self.look()
        old = self.before()
        if not old:
            raise ReleaseError("There is no version before to switch back to")
        self._may()
        self._begin(self._change(old, back=True))

    def _begin(self, work: Any) -> None:
        self.phase, self.progress, self.problem = "installing", 0.0, ""
        self.task = asyncio.create_task(self._guard(work))

    async def _guard(self, work: Any) -> None:
        try:
            await work
        except ReleaseError as e:
            self.problem = str(e)
        except OSError as e:
            self.problem = "The card is full, so nothing was changed" if e.errno == 28 else \
                f"The update couldn't be put in, so nothing was changed: {e.strerror or type(e).__name__}"
        except Exception as e:
            logger.exception("Updates: installing failed")
            self.problem = f"The update couldn't be put in, so nothing was changed ({type(e).__name__})"
        finally:
            if self.phase != "restarting" or self.problem:
                self.phase = ""
            self.progress = 0.0
            await self.tell()

    async def _install(self, release: Release, new: dict[str, str]) -> None:
        folder = self.cache / "files"
        await asyncio.to_thread(shutil.rmtree, folder, True)
        await asyncio.to_thread(folder.mkdir, parents=True)
        self.phase = "downloading"
        await self.tell()
        total, before = sum(release.parts[a].size for a in new), 0
        loop = asyncio.get_running_loop()

        def moved(got: int) -> None:
            self.progress = min(1.0, (before + got) / total)
            if time.monotonic() - self._told > 0.5:
                self._told = time.monotonic()
                loop.create_task(self.tell())
        try:
            for app in new:
                part = release.parts[app]
                await self.fetcher.get(part.url, folder / part.file, part.size, moved)
                await asyncio.to_thread(releases.check_download, folder / part.file, part)
                before += part.size
            self.phase, self.progress = "installing", 0.0
            await self.tell()
            for app in new:
                part = release.parts[app]
                put = self._put_prompter if app == "piprompter" else self._put_multicam
                await asyncio.to_thread(put, folder / part.file, part)
        finally:
            await asyncio.to_thread(shutil.rmtree, folder, True)
        await self._change(new, back=False)

    def _run(self, command: list[str], what: str, env: dict[str, str] | None = None, cwd: Path | None = None, limit: float = 1800,
             said: dict[int, str] | None = None) -> str:
        """A step in a process of its own, below the prompter."""
        nice = ["nice", "-n", "15"] if os.name == "posix" else []
        # Nothing of this version's Python may find its way into the new one's
        clean = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME", "PIPROMPTER_LAUNCHER")}
        try:
            done = subprocess.run([*nice, *command], capture_output=True, text=True, errors="replace", timeout=limit, cwd=cwd,
                                  stdin=subprocess.DEVNULL, env={**clean, **(env or {})})
        except subprocess.TimeoutExpired as e:
            raise ReleaseError(f"{what} took too long, so nothing was changed") from e
        if done.returncode:
            logger.warning("Updates: %s failed: %s", what, (done.stderr or done.stdout)[-1500:])
            if "No space left" in done.stderr:
                raise ReleaseError("The card is full, so nothing was changed")
            raise ReleaseError((said or {}).get(done.returncode) or f"{what} failed, so nothing was changed")
        return done.stdout

    def _put_prompter(self, archive: Path, part: releases.Part) -> None:
        """The new prompter in its own folder, with its own packages, tried. The marker is written last."""
        folder = self.root("piprompter") / part.version
        mark = folder / ".complete"
        if mark.is_file() and mark.read_text(encoding="utf-8").strip() == part.sha256:
            return
        if part.version == __version__:
            raise ReleaseError("That is the version running now")
        shutil.rmtree(folder, ignore_errors=True)
        if folder.exists():
            raise ReleaseError("An old copy of that version couldn't be cleared away")
        fresh = self.root("piprompter") / ".unpacking"
        shutil.rmtree(fresh, ignore_errors=True)
        try:
            start = releases.unpack(archive, fresh)
            start.rename(folder)
            shutil.rmtree(fresh, ignore_errors=True)
            env = folder / "venv"
            python = env / ("bin/python" if os.name == "posix" else "Scripts/python.exe")
            self._run([sys.executable, "-m", "venv", str(env)], "Making room for the new version")
            self._packages(python, folder)
            site = self._run([str(python), "-c", "import sysconfig; print(sysconfig.get_path('purelib'))"], "Setting up the new version").strip()
            (Path(site) / "piprompter.pth").write_text(str(folder / "src") + "\n", encoding="utf-8")
            self._try(python, part.version)
            if os.name == "posix":
                os.sync()
            write_safely(mark, part.sha256)
        except BaseException:
            shutil.rmtree(fresh, ignore_errors=True)
            shutil.rmtree(folder, ignore_errors=True)
            raise

    def _packages(self, python: Path, folder: Path) -> None:
        """Exactly the files named in the signed release: any other is refused, and nothing is built here."""
        self._run([str(python), "-m", "pip", "install", "-q", "--no-input", "--require-hashes", "--no-deps", "--only-binary", ":all:",
                   "--index-url", PYPI, "--find-links", str(folder / "pi" / "wheels"), "-r", str(folder / "pi" / "requirements.lock")],
                  "Fetching the new version's packages",
                  env={"PIP_CONFIG_FILE": os.devnull, "PIP_DISABLE_PIP_VERSION_CHECK": "1", "PIP_EXTRA_INDEX_URL": ""})

    def _try(self, python: Path, ver: str) -> None:
        """Does it start, and can it read these settings? With a copy, in a home folder of its own."""
        import tempfile
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as home:
            if self.settings.is_file():
                shutil.copy(self.settings, Path(home) / CONFIG)
            said = self._run([str(python), "-P", "-m", "autocue.trial", home], "Trying the new version",
                             env={"HOME": home, "USERPROFILE": home}, cwd=Path(home), limit=300)
        if f"works {ver}" not in said:
            raise ReleaseError("The new version says it is a different one, so nothing was changed")

    def _put_multicam(self, archive: Path, part: releases.Part) -> None:
        """multicam's own installer, out of the zip that has just been checked, and told the signed SHA-256."""
        tool = self.cache / "install-linux.py"
        try:
            with zipfile.ZipFile(archive) as z:
                tool.write_bytes(z.read("multicam-viewer/install-linux.py"))
        except (KeyError, zipfile.BadZipFile) as e:
            raise ReleaseError("This multicam can't be installed from here, so nothing was changed") from e
        try:
            self._run([sys.executable, str(tool), "--root", str(self.home / "multicam"), "install", str(archive), "--sha256", part.sha256],
                      "Installing multicam", said={2: "multicam's download was refused, so nothing was changed",
                                                   3: "The new multicam doesn't start here, so nothing was changed"})
        finally:
            tool.unlink(missing_ok=True)
        if not self.whole("multicam", part.version):
            raise ReleaseError("multicam didn't install as it should, so nothing was changed")

    async def _change(self, to: dict[str, str], back: bool) -> None:
        """Say what to change over to, and restart: the launcher does the rest. Not if something has begun meanwhile."""
        await self.look()
        why = self.at_work()
        if why:
            raise Busy(f"{why}, so the prompter wasn't restarted. The new version is ready: press Update again when you are")
        now = self.running()
        was = {app: now[app] for app in to if app in now}
        if set(was) != set(to) or not all(self.whole(app, v) for app, v in {**was}.items()):
            raise ReleaseError("There is no whole copy of the version running now to go back to, so nothing was changed")
        await asyncio.to_thread(self._write_change, was, to, back)
        self.phase = "restarting"
        await self.tell()
        await asyncio.sleep(1)
        try:
            done = await asyncio.to_thread(subprocess.run, self.restart, capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired):
            done = None
        if done is None or done.returncode > 0:         # below nought: stopped along with the prompter, as it should be
            (self.apps / "update.json").unlink(missing_ok=True)
            raise ReleaseError("The prompter isn't allowed to restart itself, so nothing was changed")

    def _write_change(self, was: dict[str, str], to: dict[str, str], back: bool) -> None:
        copies, stamp = [], time.strftime("%Y-%m-%d_%H-%M-%S")
        folder = self.apps / "settings-before"
        folder.mkdir(parents=True, exist_ok=True)
        os.chmod(folder, 0o700)
        for name, place in (("piprompter.yaml", self.settings), ("multicam.json", self.home / ".config" / "multicam" / "config.json")):
            if place.is_file():
                copy = folder / f"{stamp}-{name}"
                shutil.copy2(place, copy)
                os.chmod(copy, 0o600)
                copies.append([str(copy), str(place)])
        for old in sorted(folder.iterdir())[:-6]:
            old.unlink(missing_ok=True)
        if os.name == "posix":
            os.sync()
        write_safely(self.apps / "update.json", json.dumps({
            "phase": "ready", "from": was, "to": to, "back": back, "settings": copies,
            "ask": {"piprompter": f"http://127.0.0.1:{self.port}/version",
                    "multicam": f"http://127.0.0.1:{self.multicam_port()}/api/ping"}}, indent=1))

    def tidy(self) -> None:
        """Half-made folders, and versions older than the one before. multicam clears up its own."""
        last = self._read(self.apps / "update.json")
        if not self.launched or last.get("phase") not in (None, "done", "undone"):
            return
        keep = {__version__, *(str((last.get(k) or {}).get("piprompter") or "") for k in ("from", "to"))}
        with contextlib.suppress(OSError):
            for folder in self.root("piprompter").iterdir():
                if folder.is_dir() and not folder.is_symlink() and folder.name not in keep and \
                        (folder.name == ".unpacking" or releases.VERSION.fullmatch(folder.name)):
                    shutil.rmtree(folder, ignore_errors=True)
        shutil.rmtree(self.cache / "files", ignore_errors=True)
