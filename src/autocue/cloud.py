"""
Small files kept in the person's own cloud, so that every device they
sign in on has the same projects.

Each device keeps one file there, saying what it knows of the projects
(Studio's running orders, as Studio shares them between linked machines).
A device only ever writes its own file and reads the others', so two
devices never write over each other, and Studio joins what it reads as
it does for a linked machine: the later change to each thing wins.

The cloud is Google Drive, with the sign-in the prompter already has for
sending recordings (deliver.py). That sign-in sees only the files this
app made, on whichever device: nothing else in the Drive. The files go
straight over Drive's web API, with no rclone: they are tiny, and a
tablet has no rclone.

Nothing here deletes anything in the cloud.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import re
import time
from pathlib import Path
from typing import Any

import aiohttp

from .deliver import CLIENT, CONFIG, GOOGLE

logger = logging.getLogger(__name__)

FOLDER = "application/vnd.google-apps.folder"
UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"
STUDIO = "Studio"               # the folder, in the Drive folder recordings go under, that these files are kept in
ORDERS = "Devices"              # in it: one file for each device
DEVICE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
MOST = 4 << 20                  # a device's file is never this big: one that is isn't read
FIELDS = "files(id,name,mimeType,md5Checksum,modifiedTime,createdTime,size)"


class CloudError(Exception):
    """Why the cloud couldn't be used just now, in words for the person."""


class Drive:
    """The signed-in Google Drive, for small files. One at a time: see Orders."""

    def __init__(self, config: Path = CONFIG, client: Path = CLIENT, urls: dict[str, str] | None = None, upload: str = UPLOAD) -> None:
        self.config, self.client = Path(config), Path(client)
        self.urls, self.upload = urls or GOOGLE, upload
        self._access: tuple[str, float, str] | None = None      # the pass, when it runs out, and the sign-in it is of
        self._folders: dict[tuple[str, str], str] = {}

    def signed_in(self) -> bool:
        return self._refresh() is not None

    def _refresh(self) -> str | None:
        try:
            kept = re.search(r"^token = (.+)$", self.config.read_text(encoding="utf-8"), re.M)
            return str(json.loads(kept.group(1))["refresh_token"]) if kept else None
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _client(self) -> dict[str, str] | None:
        try:
            kept = json.loads(self.client.read_text(encoding="utf-8"))
            return {"id": str(kept["id"]), "secret": str(kept["secret"])}
        except (OSError, ValueError, KeyError, TypeError):
            return None

    async def _headers(self, http: aiohttp.ClientSession) -> dict[str, str]:
        refresh, client = self._refresh(), self._client()
        if refresh is None or client is None:
            self._access = None
            raise CloudError("Not signed in to Google Drive on this device.")
        if self._access is not None and self._access[2] == refresh and time.time() < self._access[1]:
            return {"Authorization": f"Bearer {self._access[0]}"}
        self._folders.clear()       # another sign-in may be another Drive
        async with http.post(self.urls["token"], data={"client_id": client["id"], "client_secret": client["secret"],
                                                       "refresh_token": refresh, "grant_type": "refresh_token"}) as r:
            answer = await r.json(content_type=None)
        if not isinstance(answer, dict) or not answer.get("access_token"):
            why = (answer.get("error_description") or answer.get("error")) if isinstance(answer, dict) else None
            raise CloudError(f"Google didn't take the sign-in ({why or 'no reason given'}). Sign in to Google Drive again.")
        self._access = (str(answer["access_token"]), time.time() + max(60.0, float(answer.get("expires_in", 3600)) - 120), refresh)
        return {"Authorization": f"Bearer {self._access[0]}"}

    async def _ask(self, http: aiohttp.ClientSession, method: str, url: str, **more: Any) -> Any:
        headers = {**(await self._headers(http)), **more.pop("headers", {})}
        raw = more.pop("raw", False)
        async with http.request(method, url, headers=headers, **more) as r:
            if r.status == 401:
                self._access = None
            if r.status >= 300:
                raise CloudError(f"Google Drive answered {r.status}.")
            if raw:
                if (r.content_length or 0) > MOST:
                    raise CloudError("That file in Google Drive is too big to be one of Studio's.")
                data = await r.content.read(MOST + 1)
                while len(data) <= MOST and (more_data := await r.content.read(MOST + 1 - len(data))):
                    data += more_data
                if len(data) > MOST:
                    raise CloudError("That file in Google Drive is too big to be one of Studio's.")
                return data
            return await r.json(content_type=None)

    async def listed(self, http: aiohttp.ClientSession, folder: str) -> list[dict[str, Any]]:
        """What this app made in a folder (by its id), the oldest first."""
        found: list[dict[str, Any]] = []
        page: str | None = None
        for _ in range(20):
            params = {"q": f"'{folder}' in parents and trashed = false", "fields": f"nextPageToken,{FIELDS}",
                      "pageSize": "1000", "orderBy": "createdTime", **({"pageToken": page} if page else {})}
            answer = await self._ask(http, "GET", self.urls["files"], params=params)
            found += [f for f in answer.get("files") or [] if isinstance(f, dict) and f.get("id") and f.get("name")]
            page = answer.get("nextPageToken")
            if not page:
                break
        return found

    async def folder(self, http: aiohttp.ClientSession, path: str) -> str:
        """
        The id of a folder by its path from the top of the Drive, made if it isn't there. Where two devices made the
        same folder at the same moment there are two of a name: the older is the one, on every device.
        """
        at = "root"
        for name in [p for p in path.split("/") if p.strip()]:
            if (at, name) not in self._folders:
                among = [f for f in await self.listed(http, at) if f.get("mimeType") == FOLDER and f["name"] == name]
                if among:
                    self._folders[(at, name)] = str(among[0]["id"])
                else:
                    made = await self._ask(http, "POST", self.urls["files"], params={"fields": "id"},
                                           json={"name": name, "mimeType": FOLDER, "parents": [at]})
                    again = [f for f in await self.listed(http, at) if f.get("mimeType") == FOLDER and f["name"] == name]
                    self._folders[(at, name)] = str((again[0] if again else made)["id"])
            at = self._folders[(at, name)]
        return at

    def forget(self) -> None:
        """Look the folders up afresh: one may have been taken away."""
        self._folders.clear()

    async def read(self, http: aiohttp.ClientSession, file: str) -> bytes:
        data: bytes = await self._ask(http, "GET", f"{self.urls['files']}/{file}", params={"alt": "media"}, raw=True)
        return data

    async def write(self, http: aiohttp.ClientSession, folder: str, name: str, data: bytes, file: str | None = None) -> str:
        """Put a file in a folder, or new content in the file it is already. Returns its id."""
        if file:
            done = await self._ask(http, "PATCH", f"{self.upload}/{file}", params={"uploadType": "media", "fields": "id"},
                                   data=data, headers={"Content-Type": "application/json"})
            return str(done["id"])
        with aiohttp.MultipartWriter("related") as whole:
            whole.append_json({"name": name, "parents": [folder]})
            whole.append(data, {"Content-Type": "application/json"})
            done = await self._ask(http, "POST", self.upload, params={"uploadType": "multipart", "fields": "id"}, data=whole)
        return str(done["id"])


class Orders:
    """
    This device's file of the projects among the other devices' in the cloud.

    Args:
        drive: the Drive
        under: gives the Drive folder everything of the prompter's goes under (the delivery setting)
    """

    def __init__(self, drive: Drive, under: Any) -> None:
        self.drive, self.under = drive, under
        self.at = 0.0               # when the cloud last had ours and we had theirs
        self.problem = ""
        self._sent: tuple[str, str] | None = None       # the device, and the mark of what of it is up there
        self._read: dict[str, tuple[str, dict[str, Any]]] = {}      # by file id: its md5 there, and what it held
        self._one = asyncio.Lock()

    def state(self) -> dict[str, Any]:
        return {"signedIn": self.drive.signed_in(), "folder": f"{self.under()}/{STUDIO}", "at": round(self.at * 1000), "problem": self.problem}

    @staticmethod
    def _mark(shared: Any) -> str:
        return hashlib.sha256(json.dumps(shared, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()

    async def exchange(self, device: str, name: str, shared: dict[str, Any],
                       scripts: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
        """
        Put up what this device knows, if it has changed, and give what each other device last put up:
        [{"device", "name", "saved", "shared", "scripts"}]. `scripts` are this device's own (scripts_to_give).
        Raises CloudError, with the reason kept for the screens.
        """
        if not DEVICE.fullmatch(device):
            raise CloudError("This device has no name the cloud can file it under.")
        async with self._one:
            try:
                others = await self._exchange(device, name, shared, scripts or [])
            except CloudError as e:
                self.problem = str(e)
                self.drive.forget()
                raise
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, KeyError, TypeError) as e:
                self.problem = f"Google Drive couldn't be reached: is this device on the internet? ({type(e).__name__})"
                self.drive.forget()
                raise CloudError(self.problem) from e
            self.problem, self.at = "", time.time()
            return others

    async def _exchange(self, device: str, name: str, shared: dict[str, Any], scripts: list[dict[str, Any]]) -> list[dict[str, Any]]:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=40)) as http:
            folder = await self.drive.folder(http, f"{self.under()}/{STUDIO}/{ORDERS}")
            there = [f for f in await self.drive.listed(http, folder) if f.get("mimeType") != FOLDER and str(f["name"]).endswith(".json")]
            mine = [f for f in there if f["name"] == f"{device}.json"]
            mark = self._mark([shared, scripts])
            if not mine or self._sent != (device, mark):
                whole = {"format": "studio-device", "version": 1, "device": device, "name": name[:80], "saved": round(time.time() * 1000), "shared": shared,
                         "scripts": scripts}
                await self.drive.write(http, folder, f"{device}.json", json.dumps(whole, ensure_ascii=False).encode("utf-8"),
                                       str(mine[0]["id"]) if mine else None)
                self._sent = (device, mark)
            others: list[dict[str, Any]] = []
            seen: set[str] = set()
            for f in there:
                key, stem = str(f["id"]), str(f["name"])[:-5]
                if stem == device or not DEVICE.fullmatch(stem) or stem in seen:
                    continue        # ours, not a device's, or a second file of one device (the older counts)
                seen.add(stem)
                with contextlib.suppress(ValueError, TypeError):
                    if int(f.get("size") or 0) > MOST:
                        continue
                kept = self._read.get(key)
                if kept is None or kept[0] != str(f.get("md5Checksum") or f.get("modifiedTime") or ""):
                    try:
                        held = json.loads((await self.drive.read(http, key)).decode("utf-8"))
                    except (ValueError, UnicodeDecodeError):
                        logger.warning("The cloud's file %s isn't one we can read", f["name"])
                        continue
                    if not isinstance(held, dict) or held.get("format") != "studio-device" or not isinstance(held.get("shared"), dict):
                        continue
                    kept = (str(f.get("md5Checksum") or f.get("modifiedTime") or ""), held)
                    self._read[key] = kept
                held = kept[1]
                others.append({"device": stem, "name": str(held.get("name") or "")[:80], "saved": held.get("saved"), "shared": held["shared"],
                               "scripts": held["scripts"] if isinstance(held.get("scripts"), list) else []})
            for gone in set(self._read) - {str(f["id"]) for f in there}:
                del self._read[gone]
            return others


# The scripts of the projects, carried in each device's file beside its list.

SCRIPT_MOST = 200_000           # bytes of one script: more than any script somebody reads aloud
SCRIPTS_MOST = 2_000_000        # of all of one device's, so its file stays well under MOST
KINDS = (".md", ".txt")


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def script_name(name: object) -> str | None:
    """A script's name as it may be written under the saved scripts: no way out of that folder, and only a script."""
    if not isinstance(name, str) or not name or len(name) > 240:
        return None
    parts = name.split("/")
    if any(part in ("", ".", "..") or part != part.strip() or re.search(r'[\\:*?"<>|\x00-\x1f]', part) for part in parts):
        return None
    return name if Path(name).suffix.lower() in KINDS else None


def scripts_to_give(listed: list[tuple[str, str, Path]], marks: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """
    This device's scripts as its file carries them, from [(Studio's id of the project, the name under the saved
    scripts, the file)]: [{"project", "name", "text", "changed", "base"}], in an order that doesn't change by itself.
    "base" is the text this device and the cloud last agreed on (`marks`, see take_scripts), so that another device
    can tell a change made on top of what it has from one made beside it. One too long, or that can't be read, is
    left out, and so are the last ones once there are too many.
    """
    given, room = [], SCRIPTS_MOST
    for project, name, path in sorted(listed, key=lambda e: (e[0], e[1])):
        try:
            text, changed = path.read_text(encoding="utf-8"), round(path.stat().st_mtime * 1000)
        except (OSError, UnicodeDecodeError):
            continue
        size = len(text.encode("utf-8"))
        if script_name(name) is None or size > SCRIPT_MOST or size > room:
            continue
        room -= size
        given.append({"project": project, "name": name, "text": text, "changed": changed, "base": (marks or {}).get(name, "")})
    return given


def take_scripts(others: list[dict[str, Any]], saved: Path, marks: dict[str, str], known: Any) -> list[tuple[str, Path, bool]]:
    """
    Write the other devices' scripts under `saved`, the newest of each name first, and say what was written:
    [(Studio's id of its project, the file, whether it is new here)]. `marks` ({name: the text as this device and the
    cloud last agreed on it}) is brought up to date. `known(project)` says whether this prompter has the project.

    A script that isn't here comes in. One that is here is brought up to date when the other device changed it on
    top of the very words that are here (its "base"), or when it hasn't been changed here since both agreed and the
    other device's is newer. One changed on both, or that was here before the cloud knew it and says something else,
    is left as it is on each: nobody's words are replaced by a guess. One taken out here isn't put back until it
    changes on the other device.
    """
    newest: dict[str, dict[str, Any]] = {}
    for other in others:
        for s in other.get("scripts") if isinstance(other.get("scripts"), list) else []:
            if not isinstance(s, dict) or script_name(s.get("name")) is None or not isinstance(s.get("text"), str) \
                    or not isinstance(s.get("project"), str) or len(s["text"].encode("utf-8")) > SCRIPT_MOST:
                continue
            changed = s["changed"] if isinstance(s.get("changed"), (int, float)) and not isinstance(s.get("changed"), bool) else 0
            if s["name"] not in newest or changed > newest[s["name"]]["changed"]:
                newest[s["name"]] = {**s, "changed": changed}
    written: list[tuple[str, Path, bool]] = []
    for name, s in sorted(newest.items()):
        if not known(s["project"]):
            continue                    # Studio hasn't told this prompter of the project yet: next time
        target, theirs = saved.joinpath(*name.split("/")), _sha(s["text"])
        try:
            here = _sha(target.read_text(encoding="utf-8")) if target.is_file() else None
        except (OSError, UnicodeDecodeError):
            continue
        if here == theirs:
            marks[name] = theirs
            continue
        if here is None:
            if marks.get(name) == theirs:
                continue                # taken out here
        elif s.get("base") != here and (marks.get(name) != here or s["changed"] <= round(target.stat().st_mtime * 1000)):
            continue                    # changed here too, never agreed, or ours is the newer
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            part = target.with_name(target.name + ".part")
            part.write_text(s["text"], encoding="utf-8")
            part.replace(target)
        except OSError:
            continue
        marks[name] = theirs
        written.append((s["project"], target, here is None))
    return written
