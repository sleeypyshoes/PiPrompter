"""
Fetch a finished session from the prompter over the local network.

The prompter has already brought the footage in and made the edit. This
copies the whole session (timelines, sound, clips, the Premiere
project) into a folder on this computer, points the timelines at the
files where they now lie, and it is ready to open. A fetch that was cut
off carries on from where it stopped; files already here are not
fetched again; a Premiere project already here is never replaced.

    python -m autocue.conform.pull                the newest finished session
    python -m autocue.conform.pull --watch        each one, as it is finished
    python -m autocue.conform.pull --project "Potato history"     every finished session of one project

A session filmed into a project's own folder (Projects/<project>/<part>/)
is kept in the same folders here, known by the same ids, so GORILLAGEAR
Studio on this computer lists it under the same project and part.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import hashlib
import hmac
import json
import os
import platform
import re
import secrets
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from .. import projectfolder, shoot, suite
from ..safefile import locked, write_safely
from . import launcher

CHUNK = 1 << 20
NAME = platform.node() or "A computer"      # what this computer is called, in the prompter's settings


PORT = 8000
USUAL = (f"http://autocue.local:{PORT}", f"http://10.43.0.1:{PORT}", f"http://10.42.0.1:{PORT}")   # by name, and its own two networks


class NothingReady(Exception):
    """The prompter has no finished session to give."""


# ---- let in to the prompter, as a phone is (camera_access.py): once for each address it has

KEY_FILE = Path.home() / ".autocue-device-key"
_have_asked: set[str] = set()       # the addresses asked by itself since this program was opened: once each


def device_cookie(url: str, path: Path | None = None) -> str:
    """
    How this computer is known at that address. Another one for every address, as a browser has: a machine that only
    pretends to be the prompter learns nothing it could use at the real one. The secret itself never leaves this computer.
    """
    path = path or KEY_FILE
    try:
        secret = path.read_bytes()
    except OSError:
        secret = b""
    if len(secret) != 32:
        secret = secrets.token_bytes(32)
        try:
            path.write_bytes(secret)
            os.chmod(path, 0o600)
        except OSError:
            return ""           # it can't be kept, so it would have to be let in again each time
    at = urllib.parse.urlsplit(url)
    key = hmac.new(secret, f"{(at.hostname or '').lower()}:{at.port or 80}".encode(), hashlib.sha256).digest()
    return "piprompter_device=" + base64.urlsafe_b64encode(key).decode().rstrip("=")


def opened(url: str, timeout: float, headers: dict[str, str] | None = None, body: Any = None) -> Any:
    """urlopen, saying which computer this is."""
    known = {"Cookie": cookie} if (cookie := device_cookie(url)) else {}
    data = None if body is None else json.dumps(body).encode()
    more = {"Content-Type": "application/json"} if data else {}
    return urllib.request.urlopen(urllib.request.Request(url, data, {**known, **more, **(headers or {})}), timeout=timeout)


def shut_out(e: Exception) -> bool:
    """Whether the prompter answered that this computer must be let in first."""
    return isinstance(e, urllib.error.HTTPError) and e.code == 401


def let_in(pi: str, ask: bool = False) -> str:
    """Why nothing is given yet, for the person here. Asks to be let in: by itself once, after that only when they press for it."""
    pi = pi.rstrip("/")
    try:
        with opened(pi + "/camera-access", 6) as r:
            said = json.loads(r.read().decode("utf-8"))
        if said.get("me") != "waiting" and (ask or pi not in _have_asked):
            _have_asked.add(pi)
            try:
                with opened(pi + "/camera-access", 6, body={"do": "ask", "name": NAME}) as r:
                    said = json.loads(r.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                return str(json.loads(e.read().decode("utf-8")).get("error") or "The prompter wouldn't take the request.").replace(", or type the PIN", "")
        if said.get("me") == "waiting":
            return f"Asked to be let in: press Allow on the prompter, or on a phone that's in. This computer's number is {said.get('number')}."
    except (OSError, ValueError, AttributeError):
        pass
    return "This computer hasn't been let in to the prompter yet. Press Fetch to ask."


def address(typed: str) -> str:
    """What was typed for the prompter (a name, a number, with or without http and the port) as a whole address."""
    typed = typed.strip().rstrip("/")
    if not typed:
        return ""
    if "://" not in typed:
        typed = "http://" + typed
    return typed if typed.count(":") > 1 else f"{typed}:{PORT}"


def answers(url: str, timeout: float = 2.0) -> bool:
    """Whether a prompter answers at this address."""
    with contextlib.suppress(OSError, ValueError):          # one from before the suite has no ping: asked as before
        with urllib.request.urlopen(url.rstrip("/") + "/api/ping", timeout=timeout) as r:
            said = json.loads(r.read().decode("utf-8"))
        if isinstance(said, dict) and said.get("app"):
            return said["app"] == "piprompter"
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/handover", timeout=timeout) as r:
            said = json.loads(r.read().decode("utf-8"))
            return isinstance(said, dict) and "sessions" in said
    except urllib.error.HTTPError as e:         # it is one, and this computer must be let in first
        with contextlib.suppress(OSError, ValueError, AttributeError):
            return e.code == 401 and json.loads(e.read().decode("utf-8")).get("shut") is True
        return False
    except (OSError, ValueError):
        return False


def own_addresses() -> list[str]:
    """This computer's addresses on the networks it has joined."""
    found: set[str] = set()
    with contextlib.suppress(OSError):
        found.update(socket.gethostbyname_ex(socket.gethostname())[2])
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))        # nothing is sent: it only says which address would be used
            found.add(s.getsockname()[0])
    except OSError:
        pass
    return sorted(a for a in found if not a.startswith("127.") and a.count(".") == 3)


def knock(ip: str) -> str | None:
    """The prompter's address, if this machine on the network is one."""
    try:
        with socket.create_connection((ip, PORT), timeout=0.6):
            pass
    except OSError:
        return None
    url = f"http://{ip}:{PORT}"
    return url if answers(url) else None


def find(known: Iterable[str] = (), look: bool = True) -> str | None:
    """
    Where the prompter is: the first of the addresses known that answers
    (then its usual ones), or else whichever machine on this computer's
    own networks turns out to be it. None when it is nowhere to be found.
    """
    tried = list(dict.fromkeys(u for u in (*known, *USUAL) if u))
    near = [f"{own.rsplit('.', 1)[0]}.{n}" for own in own_addresses() for n in range(1, 255)] if look else []
    pool = ThreadPoolExecutor(200)
    try:        # all asked at once, and the first to answer is it: a name that will not resolve holds nothing up
        asking = {pool.submit(lambda u=url: u if answers(u) else None) for url in tried}
        asking |= {pool.submit(knock, ip) for ip in near}
        return next((url for url in (done.result() for done in as_completed(asking)) if url), None)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def asked(pi: str, timeout: float = 6.0, ask: bool = False) -> dict[str, Any]:
    """What the prompter says to this computer: its finished sessions, or why it is giving none ("why")."""
    try:
        query = urllib.parse.urlencode({"name": NAME})
        with opened(f"{pi.rstrip('/')}/handover?{query}", timeout) as r:
            said = json.loads(r.read().decode("utf-8"))
            return said if isinstance(said, dict) else {}
    except (OSError, ValueError) as e:
        if shut_out(e):
            return {"sessions": [], "why": let_in(pi, ask), "shut": True}
        raise SystemExit(f"Couldn't reach the prompter at {pi} ({e}). Is it on, and on this network?") from None


def sessions(pi: str, timeout: float = 6.0) -> list[dict[str, Any]]:
    """The finished sessions on the prompter, newest first."""
    return asked(pi, timeout).get("sessions") or []


MARK = ".autocue-fetched.json"


def place(session: dict[str, Any], edits: Path, make: bool = False) -> Path:
    """
    A session's folder on this computer: in its project's, if it has one. One that is here already stays where it is,
    whatever project it is in now: it may have been edited in, and nothing here is moved or fetched twice.
    """
    name = session["folder"]
    if (edits / name).is_dir():
        return edits / name
    with contextlib.suppress(OSError):
        for folder in sorted(edits.iterdir()):
            if (folder / name / MARK).is_file():
                return folder / name
    # Filmed into a project's own folder: the same folders here, known by the same ids (made when it is fetched)
    home = projectfolder.fetched(edits, session.get("home"), make) if session.get("home") else None
    if home is not None:
        return home / name
    project = re.sub(r" {2,}", " ", re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", str(session.get("project") or ""))).strip(" .")
    if re.fullmatch(r"(?i)(con|prn|aux|nul|com\d|lpt\d)(\..*)?", project):
        project = "_" + project             # names Windows keeps for itself
    return edits / project / name if project else edits / name


def settled(session: dict[str, Any], edits: Path) -> bool:
    """
    Whether a session, as the prompter has it now, is already on this
    computer: every file is here, and what was fetched last was this
    (the same files at the same sizes on the prompter). Sizes here are
    not compared: pointing a timeline at its media changes its size.
    """
    root = place(session, edits)
    try:
        fetched = json.loads((root / MARK).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return fetched == {f["path"]: f["size"] for f in session["files"]} and all(
        (root / f["path"]).is_file() for f in session["files"])


def fetch_file(url: str, target: Path, size: int, moved: Callable[[int], None] = lambda n: None) -> None:
    """One file, to `target`. What was fetched before a break is kept (as .part) and carried on from."""
    part = target.with_name(target.name + ".part")
    target.parent.mkdir(parents=True, exist_ok=True)
    have = part.stat().st_size if part.is_file() else 0
    if have > size:
        part.unlink()
        have = 0
    if have < size or size == 0:
        with opened(url, 30, {"Range": f"bytes={have}-"} if have else {}) as r:
            if have and r.status != 206:        # it would not carry on: from the start
                have = 0
            with open(part, "ab" if have else "wb") as f:
                while True:
                    block = r.read(CHUNK)
                    if not block:
                        break
                    f.write(block)
                    moved(len(block))
    if part.stat().st_size != size:
        raise OSError(f"{target.name} came through as {part.stat().st_size} bytes, not {size}")
    if target.name == shoot.NAME:       # shared with the suite's other apps
        with locked(target):
            part.replace(target)
    else:
        part.replace(target)


def pull(pi: str, edits: Path, stamp: str | None = None, say: Callable[[str], None] = print,
         found: list[dict[str, Any]] | None = None,
         progress: Callable[[int, int, float], None] = lambda done, total, rate: None) -> Path:
    """
    A finished session (the newest, or the one named) as a folder under `edits`. Returns the folder.
    `progress` is told the bytes here so far, the bytes in all and the bytes a second, as it goes.
    """
    why = ""
    if found is None:
        said = asked(pi, ask=True)
        found, why = said.get("sessions") or [], str(said.get("why") or "")
    session = next((s for s in found if stamp in (None, s["stamp"])), None)
    if session is None:
        raise NothingReady(why or "No finished edit on the prompter yet. It is listed once Footage and Edit are done.")
    try:
        root = place(session, edits, make=True)
    except OSError:
        root = place({**session, "home": None}, edits)      # its project's folder can't be made here: as before
    total = sum(f["size"] for f in session["files"])
    say(f"Fetching {session['name']} from the prompter: {len(session['files'])} files, {megabytes(total)}, into {root}")
    try:        # what was fetched last time, by its size on the prompter: a timeline changed here is not fetched again
        before = json.loads((root / MARK).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        before = {}
    if not before:
        root.mkdir(parents=True, exist_ok=True)
        (root / MARK).write_text("{}", encoding="utf-8")        # known by it from the start, should the fetching break off
    began, done, got, told = time.monotonic(), 0, 0, 0.0
    for f in session["files"]:
        target = root / f["path"]
        if target.is_file() and (target.stat().st_size == f["size"] or target.suffix.lower() == ".prproj"
                                 or before.get(f["path"]) == f["size"]):
            done += f["size"]           # here already; and a project here may hold an edit: it is left alone
            continue
        current = 0

        def moved(n: int, name: str = target.name, before: int = done) -> None:
            nonlocal got, current, told
            got, current = got + n, current + n
            now = time.monotonic()
            progress(before + current, total, got / max(now - began, 0.001))
            if now - told >= 2.0:
                told = now
                say(f"  {name}: {megabytes(before + current)} of {megabytes(total)} in all, "
                    f"{got / max(now - began, 0.001) / 1e6:.1f} MB/s")
        query = urllib.parse.urlencode({"stamp": session["stamp"], "path": f["path"], "name": NAME})
        for attempt in range(4):
            try:
                fetch_file(f"{pi.rstrip('/')}/handover/file?{query}", target, f["size"], moved)
                break
            except (OSError, urllib.error.URLError) as e:
                if attempt == 3:
                    raise SystemExit(f"{f['path']} could not be fetched ({e}). Fetch again to carry on from here.") from None
                say(f"  {target.name}: the connection dropped, carrying on ...")
                time.sleep(2)
        done += f["size"]
    took = max(time.monotonic() - began, 0.001)
    progress(total, total, got / took)
    if got:
        say(f"Fetched {megabytes(got)} in {took:.0f} s ({got / took / 1e6:.1f} MB/s).")
    else:
        say("Everything was here already.")
    (root / MARK).write_text(json.dumps({f["path"]: f["size"] for f in session["files"]}), encoding="utf-8")
    changed, missing, unsure = launcher.point(root)
    say(f"Timelines pointed at the media in this folder: {changed}.")
    if missing:
        say("Not in the folder (named by a timeline): " + ", ".join(sorted(missing)))
    for name, where in sorted(unsure.items()):
        say(f"There is more than one {name} and nothing says which a timeline means, so none was chosen: " + ", ".join(where))
    if session.get("home") and projectfolder.above(root.parent).parent == edits:
        suite.list_shoots(edits)        # GORILLAGEAR Studio on this computer then lists it under its project and part
    return root


def of_project(found: list[dict[str, Any]], project: str) -> list[dict[str, Any]]:
    """The finished sessions of one project, by its name (capitals apart) or its id, the oldest first."""
    wanted = project.strip().casefold()

    def its(session: dict[str, Any]) -> bool:
        about = (session.get("home") or {}).get("project") or {}
        return wanted in (str(about.get("id") or "").casefold(), str(about.get("name") or "").casefold(), str(session.get("project") or "").casefold())
    return [s for s in reversed(found) if wanted and its(s)]


def extras_of(said: dict[str, Any], project: str) -> dict[str, Any] | None:
    """What the prompter says of one project's own folder (its scripts and its edit), by its id or its name."""
    wanted = project.strip().casefold()
    listed = said.get("projects")
    return next((p for p in listed if isinstance(p, dict) and p.get("id") and isinstance(p.get("files"), list)
                 and wanted and wanted in (str(p["id"]).casefold(), str(p.get("name") or "").casefold())), None) if isinstance(listed, list) else None


def pull_extras(pi: str, edits: Path, about: dict[str, Any], say: Callable[[str], None] = print) -> Path | None:
    """
    A project's scripts and its Ready to edit, into the project's own folder under `edits`, made if it isn't there.
    One that is here already as it was fetched is brought up to date; one that was changed here, or was here before
    anything was fetched, is left alone, and a Premiere project here is never replaced. Returns the folder.
    """
    unsorted = projectfolder.fetched(edits, {"project": about, "part": None}, make=True)
    if unsorted is None:
        return None
    root = projectfolder.above(unsorted)
    try:
        before = json.loads((root / MARK).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        before = {}
    now, got, kept = dict(before) if isinstance(before, dict) else {}, 0, []
    for f in about["files"]:
        inside, size = str(f.get("path") or ""), f.get("size")
        parts = inside.split("/")
        if not isinstance(size, int) or parts[0] not in (projectfolder.SCRIPTS, projectfolder.EDIT) or len(parts) < 2 or any(
                part in ("", ".", "..") or "\\" in part or ":" in part for part in parts):
            continue                    # only ever into the project's Scripts and Edit
        target = root.joinpath(*parts)
        if target.is_file():
            was = now.get(inside)
            if not isinstance(was, list) or [target.stat().st_size, target.stat().st_mtime_ns] != was[1:] or target.suffix.lower() == ".prproj":
                if target.stat().st_size != size:
                    kept.append(inside)
                continue                # changed here, or here before anything was fetched: left alone
            if was[0] == size:
                continue                # as it was when it was fetched
        query = urllib.parse.urlencode({"project": about["id"], "path": inside, "name": NAME})
        try:
            fetch_file(f"{pi.rstrip('/')}/handover/file?{query}", target, size)
        except (OSError, urllib.error.URLError) as e:
            raise SystemExit(f"{inside} could not be fetched ({e}). Fetch again to carry on from here.") from None
        now[inside], got = [size, target.stat().st_size, target.stat().st_mtime_ns], got + 1
    if now != before:
        (root / MARK).write_text(json.dumps(now), encoding="utf-8")
    if got:
        say(f"Fetched {got} of the project's scripts and edit files into {root}.")
    for inside in kept:
        say(f"  {inside} is different here, and was left as it is.")
    return root


def pull_project(pi: str, edits: Path, project: str, say: Callable[[str], None] = print,
                 progress: Callable[[int, int, float], None] = lambda done, total, rate: None) -> list[Path]:
    """
    Every finished session of one project, each in its part's folder under `edits`, and the project's scripts and
    its edit beside them: what is here already is not fetched again. Returns the sessions' folders. A session whose
    edit isn't made yet on the prompter isn't listed by it.
    """
    said = asked(pi, ask=True)
    found = said.get("sessions") or []
    mine = of_project(found, project)
    extras = extras_of(said, project)
    if not mine and not (extras and extras["files"]):
        raise NothingReady(str(said.get("why") or "") or f"No finished session of {project} on the prompter yet. One is listed once Footage and Edit are done.")
    if extras:
        pull_extras(pi, edits, extras, say)
    if not mine:
        say(f"No finished session of {project} on the prompter yet. One is listed once Footage and Edit are done.")
        return []
    called = str(((mine[0].get("home") or {}).get("project") or {}).get("name") or mine[0].get("project") or project)
    say(f"{called}: {len(mine)} finished session{'s' if len(mine) != 1 else ''} on the prompter.")
    whole, done = sum(f["size"] for s in mine for f in s["files"]), 0
    folders = []
    for s in mine:
        size = sum(f["size"] for f in s["files"])
        folders.append(pull(pi, edits, s["stamp"], say, found, lambda here, total, rate, before=done: progress(before + here, whole, rate)))
        done += size
    return folders


# ---- a recording whose edit isn't made, taken over whole (handover.raw on the prompter)

STAMP = re.compile(r"\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}")
RAW_CLIPS = "Footage/"
_PIECE = re.compile(r"[^\\/:*?\"<>|\x00-\x1f]+")


def raw_place(stamp: str, inside: object) -> tuple[str, str] | None:
    """
    Where one file of an unfinished recording goes here: ("folder", its place in the prompter's own folder) or
    ("clips", its place among the recording's clips). None for anything else, whatever the other machine lists.
    """
    path = str(inside or "")
    parts = path.split("/")
    if not STAMP.fullmatch(stamp) or not all(_PIECE.fullmatch(x) and x not in (".", "..") and not x.endswith((".part", ".lock")) for x in parts):
        return None
    if path in (f"session_{stamp}.json", f"lines_{stamp}.jsonl", f"cutlist_{stamp}.csv"):
        return "folder", path
    if parts[0] == f"audio_{stamp}" and len(parts) > 1:
        return "folder", path
    if len(parts) == 2 and parts[0] == "multicam_takes" and parts[1].endswith(".json") and parts[1] != "clocks.json":
        return "folder", path
    if path.startswith(RAW_CLIPS) and len(parts) > 1:
        return "clips", path[len(RAW_CLIPS):]
    return None


def raw_of(said: dict[str, Any], project: str | None = None) -> list[dict[str, Any]]:
    """
    The unfinished recordings the prompter lists, the oldest first: all of them, or one project's (by Studio's id
    for it, or its name, capitals apart).
    """
    listed = [r for r in said.get("raw") or [] if isinstance(r, dict) and STAMP.fullmatch(str(r.get("stamp") or "")) and isinstance(r.get("files"), list)]
    if project is None:
        return listed[::-1]
    wanted = project.strip().casefold()

    def its(r: dict[str, Any]) -> bool:
        film = r.get("for") if isinstance(r.get("for"), dict) else {}
        return wanted in (str(film.get("project") or "").casefold(), str(film.get("project_name") or "").casefold(), str(r.get("project") or "").casefold())
    return [r for r in listed[::-1] if wanted and its(r)]


def here_already(folder: Path, stamp: str) -> bool:
    """Whether this prompter has that recording: its session file is the last to come, so with it the rest is here."""
    return (folder / f"session_{stamp}.json").is_file()


def pull_raw(pi: str, folder: Path, entry: dict[str, Any], clips: Callable[[str], Path | None] = lambda stamp: None,
             say: Callable[[str], None] = print, moved: Callable[[int], None] = lambda n: None) -> bool:
    """
    One unfinished recording, into this prompter's own folder, to carry on with here: the cards go in here, and the
    sync, the subtitles and the edit are made here. Its session file comes last, so the prompter here knows of it
    only once it is whole; what came before a break is kept and carried on from. `clips`: given the stamp once the
    recording is here, the folder its clips go in (None: there is nowhere yet, and they are left). One that is here
    already is left as it is, but for clips that are missing. True if it came (or its clips did). Raises OSError.
    """
    stamp, pi = str(entry["stamp"]), pi.rstrip("/")
    name = urllib.parse.quote(NAME)
    wanted = [(place, f) for f in entry["files"] if isinstance(f, dict) and isinstance(f.get("size"), int) and (place := raw_place(stamp, f.get("path")))]
    if not any(place == ("folder", f"session_{stamp}.json") for place, _ in wanted):
        raise OSError(f"{stamp} is listed without its session file")
    had, came = here_already(folder, stamp), False

    def fetch(f: dict[str, Any], target: Path) -> None:
        nonlocal came
        if target.is_file() and target.stat().st_size == f["size"]:
            moved(f["size"])
            return
        query = urllib.parse.urlencode({"raw": stamp, "path": f["path"]})
        fetch_file(f"{pi}/handover/file?{query}&name={name}", target, f["size"], moved)
        came = True

    if not had:
        for (kind, inside), f in wanted:
            if kind == "folder" and inside != f"session_{stamp}.json":
                fetch(f, folder / inside)
        clocks = entry.get("clocks")
        if isinstance(clocks, dict) and clocks:
            book = folder / "multicam_takes" / "clocks.json"
            book.parent.mkdir(parents=True, exist_ok=True)
            kept = suite.read(book)
            write_safely(book, json.dumps({**{str(t): v for t, v in clocks.items() if isinstance(v, dict)}, **kept}))
        for (kind, inside), f in wanted:
            if (kind, inside) == ("folder", f"session_{stamp}.json"):
                fetch(f, folder / inside)
    else:
        for (kind, _), f in wanted:
            if kind == "folder":
                moved(f["size"])
    into = clips(stamp) if any(kind == "clips" for (kind, _), _ in wanted) else None
    for (kind, inside), f in wanted:
        if kind == "clips":
            if into is None:
                moved(f["size"])
            else:
                fetch(f, into / inside)
    if came:
        say(f"{entry.get('name') or stamp}: taken over, to carry on with here.")
        # told, so that it isn't worked on in two places
        with contextlib.suppress(OSError, ValueError), opened(f"{pi}/handover/taken?name={name}", 10, body={"stamp": stamp}) as r:
            r.read()
    return came


def megabytes(n: int) -> str:
    return f"{n / 1e9:.2f} GB" if n >= 1e9 else f"{n / 1e6:.0f} MB"


def watch(pi: str, edits: Path, say: Callable[[str], None] = print, every: float = 15.0,
          then: Callable[[Path], None] = lambda root: None, going: Callable[[], bool] = lambda: True) -> None:
    """Fetch each session as the prompter finishes it, until `going` says stop."""
    told = False
    while going():
        try:
            found = sessions(pi)
            for session in reversed(found):         # the oldest first
                if not settled(session, edits):
                    then(pull(pi, edits, session["stamp"], say, found))
            told = False
        except SystemExit as e:
            if not told:
                say(str(e.code))
                told = True
        time.sleep(every)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    parser.add_argument("--pi", default="http://autocue.local:8000", help="where the prompter is")
    parser.add_argument("--edits", type=Path, default=Path.home() / "Videos" / "Autocue", help="where session folders go")
    parser.add_argument("--stamp", help="a session by its stamp, in place of the newest")
    parser.add_argument("--project", help="every finished session of one project, by its name")
    parser.add_argument("--watch", action="store_true", help="keep fetching each session as it is finished")
    args = parser.parse_args(argv)
    try:
        if args.watch:
            watch(args.pi, args.edits)
        elif args.project:
            for folder in pull_project(args.pi, args.edits, args.project):
                print(folder)
        else:
            print(pull(args.pi, args.edits, args.stamp))
    except NothingReady as e:
        print(e)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
