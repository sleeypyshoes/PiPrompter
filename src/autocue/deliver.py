"""
A recording sent on from the prompter: its session folder (the edit,
the mic's runs) and its footage, to a folder in Google Drive. rclone
does the carrying (resumable uploads of big files, retries); this
signs in, writes rclone's settings, and is the deliver stage of the
job queue.

Signing in is Google's flow for devices with no browser: the prompter
shows a code, the person types it at google.com/device on their phone.
Only the drive.file scope is asked for: the prompter can see and
change the files it made itself, and nothing else in the Drive. The
sign-in is kept in a file only this user can read, and is never sent
to a browser.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import shutil
import socket
import sys
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import unquote
from xml.sax.saxutils import unescape

import aiohttp

from . import still
from .pipeline import Pipeline, Skip, low_priority
from .safefile import LOCK

logger = logging.getLogger(__name__)

GOOGLE = {"device": "https://oauth2.googleapis.com/device/code", "token": "https://oauth2.googleapis.com/token",
          "files": "https://www.googleapis.com/drive/v3/files"}
EMAIL = re.compile(r"[^@\s,;<>\"']+@[^@\s,;<>\"']+\.[^@\s,;<>\"']+")
ROLES = ("reader", "writer")
SCOPE = "https://www.googleapis.com/auth/drive.file"
CONFIG = Path.home() / ".autocue-rclone.conf"       # rclone's settings, the sign-in among them
CLIENT = Path.home() / ".autocue-drive-client"      # a Google client of the person's own, if they saved one
# The Google client the prompter comes with, so nobody has to make one: {"id", "secret"}.
# Google counts an app of this kind (TVs and limited input devices) as unable to keep a secret.
OURS: dict[str, str] | None = None


def client_of(kept: Path) -> dict[str, str] | None:
    """The Google client to sign in as: the person's own if one is saved, else the one it comes with."""
    try:
        own = json.loads(Path(kept).read_text(encoding="utf-8"))
        return {"id": str(own["id"]), "secret": str(own["secret"])}
    except (OSError, ValueError, KeyError, TypeError):
        return dict(OURS) if OURS else None


def own_client(kept: Path) -> bool:
    try:
        own = json.loads(Path(kept).read_text(encoding="utf-8"))
        return bool(own["id"] and own["secret"])
    except (OSError, ValueError, KeyError, TypeError):
        return False
DESTINATIONS = ("none", "drive")
DEFAULTS: dict[str, Any] = {
    "destination": "none",      # where recordings are sent: nowhere, or Google Drive
    "folder": "Autocue",        # the folder in the Drive that everything goes under
    "by_script": True,          # a folder for each script, its recordings inside
    "auto": True,               # send by itself once the edit is made
    "clips": True,              # send the camera's clips (the big files)
    "proxies": True,            # send the camera's proxy files, where there are any
    "limit": 0.0,               # the most to send, in megabytes a second (0: no limit)
    "emails": [],               # who each recording's folder is shared with as soon as its edit is up
    "role": "reader",           # what they may do there: reader (look and download) or writer (add and change)
    "versions": "all",          # which sound goes in the edit, and so is sent: all, processed (clean and enhanced) or raw
}
VERSIONS = ("all", "processed", "raw")
# The prompter's own copies of each run in Session: the edit has the same sounds in Audio, under names that say what they are
OWN_COPIES = ("run_", "clean_run_", "enhanced_run_")


def _private(path: Path, text: str) -> None:
    """Write a file only this user can read (private from the start, not after the secret is in it)."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    if not sys.platform.startswith("win"):
        os.chmod(path, 0o600)


def safe(name: str) -> str:
    """A name fit for a folder in a Drive."""
    return re.sub(r" {2,}", " ", re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", name)).strip(" .") or "Untitled"


def gentle_rate(limit: float, best: float, eased: bool) -> str:
    """
    The most rclone may send, as it takes it ("off", "3M"): the limit
    set, if any; and while someone has a remote open, no more than half
    the best speed seen (megabytes a second), so the upload leaves the
    Wi-Fi room for the remote. Before any speed is known: 2 MB a second.
    """
    if not eased:
        return f"{limit:g}M" if limit else "off"
    gentle = max(0.5, best * 0.5) if best else 2.0
    return f"{min(limit, gentle) if limit else gentle:.2g}M"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def escaped(name: str) -> str:
    """A file's name as rclone's filters take it: brackets, stars and the like meant as themselves."""
    return re.sub(r"([\\*?\[\]{}])", r"\\\1", name)


def in_words(size: float) -> str:
    return f"{size / 1e9:.1f} GB" if size >= 1e8 else f"{max(1, round(size / 1e6))} MB"


def media_named(session: Path) -> set[tuple[str, str]]:
    """
    Every media file an edit's timelines name, as (the folder it lay in,
    its name). Not those in the prompter's own list of the takes
    (autocue_....xml): it names the original sound, which stays beside the
    recordings, and every shoot with sound was refused for it (25 Dec 2026).
    """
    found = set()
    for path in session.rglob("*.xml"):
        if path.name.startswith("autocue_"):
            continue
        with contextlib.suppress(OSError):
            for url in set(re.findall(r"<pathurl>([^<]*)</pathurl>", path.read_text(encoding="utf-8", errors="replace"))):
                parts = [unquote(p) for p in unescape(url).split("/") if p]
                if parts:
                    found.add((parts[-2] if len(parts) > 1 else "", parts[-1]))
    return found


class Delivery:
    """
    Args:
        pipeline: the job queue (this registers itself as its deliver worker)
        footage: gives the folder a recording's footage is in, by its stamp
        changed: called (and awaited) when what it shows has changed
        rclone: the command that runs rclone
    """

    def __init__(self, pipeline: Pipeline, footage: Callable[[str], Path],
                 changed: Callable[[], Awaitable[None]] | None = None, config: Path = CONFIG,
                 client: Path = CLIENT, rclone: list[str] | None = None) -> None:
        self.pipeline, self.footage, self.changed = pipeline, footage, changed
        self.config, self.client = Path(config), Path(client)
        self.rclone = rclone
        self.eased: Callable[[], bool] = lambda: False  # whether someone has a remote open: uploads go easy while so
        self.settings = dict(DEFAULTS)
        self.signin: dict[str, Any] | None = None       # a sign-in under way: the code to type, and where
        self.problem = ""
        self.wait = 20.0                                # seconds between looks for the internet
        self._poll: asyncio.Future[None] | None = None
        pipeline.register("deliver", self.work)

    # ------------------------------------------------------------- settings

    def configure(self, settings: dict[str, Any] | None) -> None:
        merged = dict(DEFAULTS)
        for key, value in (settings or {}).items():
            if key == "destination" and value in DESTINATIONS:
                merged[key] = value
            elif key == "folder" and isinstance(value, str) and safe(value) != "Untitled":
                merged[key] = "/".join(safe(part) for part in value.split("/") if part.strip())
            elif key in ("by_script", "auto", "clips", "proxies"):
                merged[key] = bool(value)
            elif key == "limit" and isinstance(value, (int, float)) and not isinstance(value, bool):
                merged[key] = min(1000.0, max(0.0, round(float(value), 1)))
            elif key == "emails":
                given = EMAIL.findall(value) if isinstance(value, str) else [str(v).strip() for v in value] if isinstance(value, list) else []
                merged[key] = list(dict.fromkeys(e for e in given if EMAIL.fullmatch(e)))[:10]
            elif key == "role" and value in ROLES or key == "versions" and value in VERSIONS:
                merged[key] = value
        self.settings = merged
        on = merged["auto"] and merged["destination"] != "none"
        (self.pipeline.auto.add if on else self.pipeline.auto.discard)("deliver")
        (self.pipeline.manual.add if merged["destination"] != "none" and not on else self.pipeline.manual.discard)("deliver")
        self.pipeline.unmade = on and merged["clips"]

    def _command(self) -> list[str] | None:
        if self.rclone is not None:
            return self.rclone
        found = shutil.which("rclone")
        return [found] if found else None

    def _client(self) -> dict[str, str] | None:
        return client_of(self.client)

    def signed_in(self) -> bool:
        try:
            return "refresh_token" in self.config.read_text(encoding="utf-8")
        except OSError:
            return False

    def state(self) -> dict[str, Any]:
        """For the screens. Never the client's secret, nor the sign-in."""
        return {**self.settings, "rclone": self._command() is not None, "clientSaved": self._client() is not None,
                "clientOwn": own_client(self.client),   # false with a client: it is the one the prompter comes with
                "signedIn": self.signed_in(), "problem": self.problem,
                "signin": {k: self.signin[k] for k in ("code", "url", "until")} if self.signin else None}

    def save_client(self, client_id: str, secret: str) -> None:
        """The Google client to sign in as. Raises ValueError if they don't look like one."""
        client_id, secret = client_id.strip(), secret.strip()
        if not client_id.endswith(".apps.googleusercontent.com") or not 10 <= len(secret) <= 200 or " " in secret:
            raise ValueError("That doesn't look like a Google client ID and secret")
        _private(self.client, json.dumps({"id": client_id, "secret": secret}))

    # -------------------------------------------------------------- sign-in

    async def begin_signin(self) -> str:
        """Ask Google for a code to type. Returns "" or why not."""
        client = self._client()
        if client is None:
            return "Save a Google client ID and secret first"
        try:
            async with (aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as http,
                        http.post(GOOGLE["device"], data={"client_id": client["id"], "scope": SCOPE}) as r):
                answer = await r.json(content_type=None)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as e:
            return f"Couldn't reach Google: is the prompter on the internet? ({type(e).__name__})"
        if "device_code" not in answer:
            return f"Google refused: {answer.get('error_description') or answer.get('error') or 'no reason given'}"
        self.signin = {"code": answer["user_code"], "url": answer.get("verification_url") or "https://www.google.com/device",
                       "until": time.time() + float(answer.get("expires_in", 1800)), "device": answer["device_code"],
                       "every": float(answer.get("interval", 5))}
        self.problem = ""
        if self._poll is not None:
            self._poll.cancel()
        self._poll = asyncio.ensure_future(self._wait_for_approval(client))
        return ""

    async def _wait_for_approval(self, client: dict[str, str]) -> None:
        pending = self.signin
        try:
            while pending is not None and self.signin is pending and time.time() < pending["until"]:
                await asyncio.sleep(pending["every"])
                try:
                    async with (aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as http,
                                http.post(GOOGLE["token"], data={
                                    "client_id": client["id"], "client_secret": client["secret"],
                                    "device_code": pending["device"],
                                    "grant_type": "urn:ietf:params:oauth:grant-type:device_code"}) as r):
                        answer = await r.json(content_type=None)
                except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
                    continue
                if answer.get("error") in ("authorization_pending", "slow_down"):
                    if answer["error"] == "slow_down":
                        pending["every"] += 5
                    continue
                if "refresh_token" in answer:
                    self._write_config(client, answer)
                else:
                    self.problem = f"Google refused: {answer.get('error_description') or answer.get('error') or 'no sign-in given'}"
                break
            else:
                if self.signin is pending:
                    self.problem = "The code ran out before it was typed in: press Sign in again"
        finally:
            if self.signin is pending:
                self.signin = None
            if self.changed is not None:
                await self.changed()

    def _write_config(self, client: dict[str, str], answer: dict[str, Any]) -> None:
        expiry = datetime.now(timezone.utc) + timedelta(seconds=float(answer.get("expires_in", 3600)))
        token = {"access_token": answer["access_token"], "token_type": answer.get("token_type", "Bearer"),
                 "refresh_token": answer["refresh_token"], "expiry": expiry.strftime("%Y-%m-%dT%H:%M:%S.%fZ")}
        _private(self.config, "\n".join([
            "[drive]", "type = drive", "scope = drive.file", f"client_id = {client['id']}",
            f"client_secret = {client['secret']}", f"token = {json.dumps(token)}", ""]))

    def sign_out(self) -> None:
        self.signin = None
        with contextlib.suppress(OSError):
            self.config.unlink(missing_ok=True)

    # ------------------------------------------------------------ the stage

    async def online(self) -> bool:
        """Whether Google can be reached."""
        try:
            _reader, writer = await asyncio.wait_for(asyncio.open_connection("www.googleapis.com", 443), 6)
        except (OSError, asyncio.TimeoutError):
            return False
        writer.close()
        return True

    def remote(self, job: dict[str, Any], session: Path) -> str:
        """Where a recording goes in the Drive: in its project's folder, if it has a project, and its part's in that, as on this drive."""
        facts = job.get("facts") or {}
        project = str(facts.get("under", facts.get("into")) or "")
        part = str((facts.get("under_part") if "under" in facts else facts.get("part")) or "") if project else ""
        parts = [self.settings["folder"]] + ([safe(project)] if project else []) + ([safe(part)] if part else []) + ([safe((job.get("facts") or {}).get("sent_as") or job.get("name") or "Untitled")] if self.settings["by_script"] else [])
        return "/".join(parts + [safe(session.name)])

    def _check_whole(self, job: dict[str, Any], session: Path, filed: list[Any]) -> bool:
        """
        Whether this recording's full clips go too, although sending clips
        is off. The timelines name the full clips, never the proxies: an
        edit sent without them opens with no picture (22 Dec 2026). So it
        is not sent until they were asked for, which pressing Send again
        does, nor when one is not on the prompter at all. Raises RuntimeError.
        """
        facts = job["facts"]
        held = facts.pop("clips_held", None)        # told of last time, and asked again: they go too
        if held:
            facts["with_clips"] = True
        clips = [f for f in filed if not f.proxy]
        its = {f.path for f in filed}
        here = {p.name for p in session.rglob("*") if p.is_file() and p not in its}     # the clips may lie in the same folder
        placed = {(f.path.parent.name, f.path.name) for f in clips}
        names = {f.path.name for f in clips}
        needs = {(folder, name) for folder, name in media_named(session) if name not in here}
        # Of a camera's own folder where the timeline says one, so that two cameras' C0001.MP4 are not taken for each other
        gone = sorted({name for folder, name in needs if (folder, name) not in placed and
                       (name not in names or folder in {f.path.parent.name for f in clips})})
        if gone:
            raise RuntimeError(f"Not sent: the edit uses {', '.join(gone[:3])}{f' and {len(gone) - 3} more' if len(gone) > 3 else ''}, "
                               "not on the prompter any more. Bring the footage in, then make the edit again")
        if not needs or self.settings["clips"] or facts.get("with_clips"):
            return bool(needs and not self.settings["clips"])
        size = sum(f.path.stat().st_size for f in clips)
        facts["clips_held"] = size
        cameras = sorted({f.label for f in clips if f.label and (f.path.name in {n for _f, n in needs})})
        raise RuntimeError(f"Not sent yet: Premiere needs the full clips{' from the ' + ' and '.join(cameras) if cameras else ''} "
                           f"({in_words(size)}), and sending clips is off. Ask again to send them too")

    async def work(self, job: dict[str, Any], queue: Pipeline) -> str:
        if self.settings["destination"] == "none":
            raise Skip("Kept on the prompter")
        command = self._command()
        if command is None:
            raise RuntimeError("rclone is not installed on the prompter (see pi/README.txt)")
        if not self.signed_in():
            raise RuntimeError("Sign in to Google Drive first (Settings, Post, Delivery)")
        # With no edit and no sync of a shoot nobody is waiting beside, its clips go by themselves. It is shared once there is a timeline
        bare = queue.unmade and queue.only_clips(job) and bool(job["stages"]["deliver"].get("by_itself"))
        # The folder of the edit; or the shoot's, where only the cameras were synced
        its = job.get("facts", {}).get("session") or ((bare or job["stages"].get("sync", {}).get("state") == "done") and job["facts"].get("shoot")) or ""
        session = Path(str(its))
        if not its or not session.is_dir():
            raise RuntimeError("Make the edit first")
        # From here on it is this folder's, whatever becomes of the project: what is sent later joins what was sent first
        if "under" not in job["facts"]:
            job["facts"].update(under=job["facts"].get("into", ""), under_part=job["facts"].get("part", ""))
        queue.save()
        began = time.time()
        remote = self.remote(job, session)
        from .conform.cameras import Filed, layout
        from .conform.cli import places
        clips_in = places(session)["footage"].name          # Footage, or what the project template calls it
        footage = self.footage(job["stamp"])
        filed: list[Filed] = await asyncio.get_event_loop().run_in_executor(None, layout, footage) if footage.is_dir() else []
        if bare and all(f.proxy for f in filed):
            raise Skip("No edit was made, and there are no clips to send")
        clips_too = False if bare else await asyncio.get_event_loop().run_in_executor(None, self._check_whole, job, session, filed)
        queue.save()
        # The edit first, then the small files, then the big ones: the editor can begin while the rest is on its way
        parts: list[tuple[Path, str, list[str], str]] = [
            (session, remote, ["--exclude", f"*{LOCK}", "--exclude", "/jobs.json",
                               *(["--exclude", f"/{escaped(footage.relative_to(session).as_posix())}/**"] if session in footage.parents else []), *(arg for kind in OWN_COPIES for arg in ("--exclude", f"Session/{kind}*.wav"))], "the edit" if not bare else "the shoot")]
        # Footage goes a folder at a time, its files named to rclone: each camera's to its own folder (conform/cameras.py)
        only: dict[int, list[Path]] = {}
        groups: dict[tuple[bool, str, Path], list[Path]] = {}
        for item in filed:
            if self.settings["proxies"] if item.proxy else self.settings["clips"] or clips_too:
                # Where it lies in the shoot folder, if that is where it is: the suite's other apps go by those folders
                into = item.path.parent.relative_to(footage).as_posix().removeprefix(".") if session in footage.parents else item.into
                groups.setdefault((not item.proxy, into, item.path.parent), []).append(item.path)
        for (clips, into, folder), files in sorted(groups.items(), key=lambda g: (re.match(r"(Camera [A-Z] [^/]*)?", g[0][1])[0], *g[0])):
            only[len(parts)] = files
            parts.append((folder, "/".join(filter(None, [remote, clips_in, into])),
                          [arg for p in files for arg in ("--include", "/" + escaped(p.name))], "footage" if clips else "proxies"))

        def size(folder: Path) -> int:
            return sum(p.stat().st_size for p in folder.rglob("*") if p.is_file() and not p.name.endswith((".part", LOCK)) and footage not in p.parents
                       and not (p.parent.name == "Session" and p.name.startswith(OWN_COPIES)))
        sizes = [sum(p.stat().st_size for p in only[n]) if n in only else size(folder)
                 for n, (folder, _to, _extra, _what) in enumerate(parts)]
        total, before = sum(sizes) or 1, 0
        unshared: list[str] = []
        for (folder, to, extra, what), part in zip(parts, sizes, strict=True):
            while not await self.online():
                queue.report(job, "deliver", before / total, "Waiting for internet")
                await asyncio.sleep(self.wait)
            await self._copy(command, folder, to, extra, lambda done, b=before, w=what: queue.report(
                job, "deliver", (b + done) / total, f"Sending {w}, {total / 1e9:.1f} GB in all"), queue)
            before += part
            queue.report(job, "deliver", before / total)
            if folder == session:
                found = await self._link(command, remote)
                job["link"] = f"https://drive.google.com/drive/folders/{found}" if found else ""
                queue.save()
                if found and not bare:
                    unshared = await self._share(job, found)
                    queue.save()
        job["facts"]["sent_at"] = round(began)          # what is recorded after this moment is not in it
        if bare:
            held = bool(self.settings["emails"]) and not job["facts"].get("shared")
            queue.note(job, "deliver", "No edit and no synced timelines could be made, so only the footage was sent to Google Drive"
                       + (". It will be shared once there is a timeline" if held else ""))
            return f"{total / 1e9:.1f} GB in {remote}, the footage only{', not shared yet' if held else ''}"
        told = f", shared with {len(job['facts'].get('shared') or [])}" if job["facts"].get("shared") else ""
        if unshared:
            told += f", but couldn't share it with {', '.join(unshared)}"
        return f"{total / 1e9:.1f} GB in {remote}{told}"

    async def _share(self, job: dict[str, Any], folder: str) -> list[str]:
        """
        Share a recording's folder in the Drive with the editors (Google
        emails each of them its address). Returns the ones it could not be
        shared with: that never stops the sending.
        """
        done = job["facts"].setdefault("shared", [])
        todo = [e for e in self.settings["emails"] if e not in done]
        if not todo:
            return []
        client = self._client()
        try:
            kept = re.search(r"^token = (.+)$", self.config.read_text(encoding="utf-8"), re.M)
            refresh = json.loads(kept.group(1))["refresh_token"] if kept else None
        except (OSError, ValueError, KeyError):
            refresh = None
        if client is None or not refresh:
            return todo
        failed = []
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as http:
                async with http.post(GOOGLE["token"], data={
                        "client_id": client["id"], "client_secret": client["secret"],
                        "refresh_token": refresh, "grant_type": "refresh_token"}) as r:
                    access = (await r.json(content_type=None)).get("access_token")
                if not access:
                    return todo
                for email in todo:
                    async with http.post(f"{GOOGLE['files']}/{folder}/permissions", params={"sendNotificationEmail": "true"},
                                         headers={"Authorization": f"Bearer {access}"},
                                         json={"type": "user", "role": self.settings["role"], "emailAddress": email}) as r:
                        if r.status < 300:
                            done.append(email)
                        else:
                            failed.append(email)
                            logger.warning("Couldn't share the folder with %s: HTTP %s", email, r.status)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
            return [e for e in todo if e not in done]
        return failed

    async def _copy(self, command: list[str], folder: Path, to: str, extra: list[str],
                    progress: Callable[[int], None], queue: Pipeline) -> None:
        """
        One rclone copy, its progress read from its log; stopped in its
        tracks while the prompter runs, and slowed (through rclone's own
        remote control, on this machine only) while a remote is open.
        """
        port, best = free_port(), 0.0
        rate = gentle_rate(self.settings["limit"], best, self.eased())
        process = await asyncio.create_subprocess_exec(
            *command, "--config", str(self.config), "copy", str(folder), f"drive:{to}", *extra,
            "--use-json-log", "--stats", "2s", "--stats-log-level", "NOTICE", "--transfers", "2",
            "--rc", "--rc-no-auth", "--rc-addr", f"127.0.0.1:{port}",
            *(["--bwlimit", rate] if rate != "off" else []),
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
            **({} if sys.platform.startswith("win") else {"preexec_fn": low_priority}))
        last, held = "", False
        let_go: Callable[[], None] | None = None

        async def hold() -> None:
            nonlocal held, rate, let_go
            while process.returncode is None:
                want = queue.busy()
                if want and not held:
                    let_go, held = still.hold(process.pid, group=False), True
                elif let_go is not None and not want:
                    let_go()
                    let_go, held = None, False
                wanted = gentle_rate(self.settings["limit"], best, self.eased())
                if wanted != rate and not held:
                    with contextlib.suppress(aiohttp.ClientError, asyncio.TimeoutError, OSError):
                        async with (aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=3)) as session,
                                    session.post(f"http://127.0.0.1:{port}/core/bwlimit", json={"rate": wanted}) as r):
                            if r.status == 200:
                                rate = wanted
                await asyncio.sleep(queue.poll)
        holder = asyncio.ensure_future(hold())
        try:
            assert process.stderr is not None
            async for raw in process.stderr:
                line = raw.decode("utf-8", "replace").strip()
                try:
                    entry = json.loads(line)
                except ValueError:
                    last = line or last
                    continue
                if isinstance(entry.get("stats"), dict):
                    progress(int(entry["stats"].get("bytes") or 0))
                    best = max(best, float(entry["stats"].get("speed") or 0) / 1e6)
                elif entry.get("level") == "error":
                    last = str(entry.get("msg") or last)
            code = await process.wait()
        except asyncio.CancelledError:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            raise
        finally:
            holder.cancel()
            if let_go is not None and (process.returncode is None or sys.platform == "win32"):
                let_go()
        if code:
            raise RuntimeError(last or f"rclone stopped with code {code}")

    def _asked(self) -> list[str]:
        """The command that asks the Drive something. Raises RuntimeError with why it can't be asked."""
        command = self._command()
        if command is None:
            raise RuntimeError("rclone is not installed on the prompter (see pi/README.txt)")
        if not self.signed_in():
            raise RuntimeError("Sign in to Google Drive first (Settings, Post, Delivery)")
        return command

    @staticmethod
    def _by_id(job: dict[str, Any]) -> str:
        """The Drive's own name for a recording's folder: it holds wherever the folder is moved, and whatever it is renamed."""
        found = re.fullmatch(r"https://drive\.google\.com/drive/folders/([\w.-]+)", str(job.get("link") or ""))
        return found.group(1) if found else ""

    async def listed(self, job: dict[str, Any], session: Path | None) -> list[dict[str, Any]]:
        """Every file in a recording's folder in the Drive now, each with its size and the Drive's own sum of it. Raises RuntimeError."""
        command, ident = self._asked(), self._by_id(job)
        if not ident and session is None:
            raise RuntimeError("It is not known where it is on Google Drive")
        if not await self.online():
            raise RuntimeError("No internet, so Google Drive can't be asked")
        where = ["--drive-root-folder-id", ident, "drive:"] if ident else [f"drive:{self.remote(job, session)}"]    # type: ignore[arg-type]
        process = await asyncio.create_subprocess_exec(
            *command, "--config", str(self.config), "lsjson", "-R", "--files-only", "--hash", *where,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            out, said = await asyncio.wait_for(process.communicate(), 300)
        except (asyncio.TimeoutError, asyncio.CancelledError) as e:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            if isinstance(e, asyncio.CancelledError):
                raise
            raise RuntimeError("Google Drive didn't answer") from e
        if process.returncode:
            logger.warning("Couldn't list %s: %s", where[-1], said.decode("utf-8", "replace").strip()[-500:])
            raise RuntimeError("Google Drive couldn't say what it has")
        try:
            found = json.loads(out.decode("utf-8", "replace"))
        except ValueError as e:
            raise RuntimeError("Google Drive couldn't say what it has") from e
        return [e for e in found if isinstance(e, dict)] if isinstance(found, list) else []

    async def put(self, job: dict[str, Any], session: Path, folder: Path, to: str, names: list[str],
                  progress: Callable[[int], None], queue: Pipeline) -> None:
        """Send some files of one folder to a folder in a recording's own in the Drive. Raises RuntimeError."""
        command, ident = self._asked(), self._by_id(job)
        if not await self.online():
            raise RuntimeError("No internet: try again when there is")
        await self._copy(command, folder, to if ident else "/".join(filter(None, [self.remote(job, session), to])),
                         [*(["--drive-root-folder-id", ident] if ident else []), *(arg for n in names for arg in ("--include", "/" + escaped(n)))],
                         progress, queue)
        if not ident:
            found = await self._link(command, self.remote(job, session))
            job["link"] = f"https://drive.google.com/drive/folders/{found}" if found else ""
            queue.save()

    async def put_files(self, folder: Path, to: str, names: list[str], queue: Pipeline) -> None:
        """Send some files of one folder to a folder in the Drive that is no recording's. Raises RuntimeError."""
        command = self._asked()
        if not await self.online():
            raise RuntimeError("No internet: try again when there is")
        await self._copy(command, folder, to, [arg for n in names for arg in ("--include", "/" + escaped(n))], lambda n: None, queue)

    async def _link(self, command: list[str], remote: str) -> str:
        """What the Drive calls a folder: its id, which its address ends in ("" if it cannot be told)."""
        parent, _, name = remote.rpartition("/")
        try:
            process = await asyncio.create_subprocess_exec(
                *command, "--config", str(self.config), "lsjson", "--dirs-only", f"drive:{parent}",
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
            out, _ = await process.communicate()
            found = next((e.get("ID") for e in json.loads(out.decode("utf-8", "replace")) if e.get("Name") == name), "")
        except (OSError, ValueError):
            return ""
        return str(found or "")
