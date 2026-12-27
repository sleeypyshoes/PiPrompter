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

    async def put_file(self, http: aiohttp.ClientSession, folder: str, name: str, path: Path, file: str | None = None) -> str:
        """A file of any size from this device's disk, into a folder, or as the new content of the file it is already."""
        headers = await self._headers(http)
        if file:
            begin = http.patch(f"{self.upload}/{file}", params={"uploadType": "resumable", "fields": "id"}, headers=headers, json={})
        else:
            begin = http.post(self.upload, params={"uploadType": "resumable", "fields": "id"}, headers=headers,
                              json={"name": name, "parents": [folder]})
        async with begin as r:
            where = r.headers.get("Location")
            if r.status >= 300 or not where:
                raise CloudError(f"Google Drive answered {r.status}.")
        size = path.stat().st_size
        with path.open("rb") as f:
            async with http.put(where, data=f if size else b"", headers={"Content-Length": str(size), "Content-Type": "application/octet-stream"}) as r:
                if r.status >= 300:
                    raise CloudError(f"Google Drive answered {r.status}.")
                done = await r.json(content_type=None)
        return str(done["id"])

    @contextlib.asynccontextmanager
    async def stream(self, http: aiohttp.ClientSession, file: str, span: str | None = None) -> Any:
        """A file's content as it comes, for one of any size. `span`: a Range header, to carry on from where it stopped."""
        headers = {**(await self._headers(http)), **({"Range": span} if span else {})}
        async with http.get(f"{self.urls['files']}/{file}", params={"alt": "media"}, headers=headers) as r:
            if r.status >= 300:
                raise CloudError(f"Google Drive answered {r.status}.")
            yield r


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


# Recordings whose edit isn't made, put in the cloud by the device that filmed them, for another to take over.

SHOOTS = "Shoots"               # in Studio's folder: a folder for each device, in it one for each recording
ABOUT = "about.json"            # in a recording's folder, written last: what it is, and every file of it
TAKEN = re.compile(r"taken-(\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2})\.json")
LONG = aiohttp.ClientTimeout(total=None, sock_connect=30, sock_read=120)


class CloudShoots:
    """
    The recordings a device filmed and hasn't edited, as they lie in the cloud: <Studio's folder>/Shoots/<device>/
    <stamp>/ holds the files handover.raw lists, each under its place in the prompter's folder as its name, and
    about.json, which comes last, so that a recording is there only once all of it is. The device that takes one over
    leaves taken-<stamp>.json beside its folder. Nothing is ever deleted here.
    """

    def __init__(self, drive: Drive, under: Any) -> None:
        self.drive, self.under = drive, under
        self.problem = ""
        self._up: dict[str, str] = {}                           # by stamp: the mark of what of it is up there
        self.sending = ""                                       # the name of the recording that is going up just now
        self.waiting = 0                                        # how many more are to follow it
        self._where: dict[str, tuple[str, dict[str, str]]] = {}  # by stamp: its device's folder, and each file's id
        self._read: dict[str, tuple[str, Any]] = {}
        self._one = asyncio.Lock()

    def state(self) -> dict[str, Any]:
        """For the screens: what is going up, how many follow, how many are whole in the cloud, and why not if it failed."""
        return {"sending": self.sending, "waiting": self.waiting, "up": len(self._up), "problem": self.problem}

    async def _json(self, http: aiohttp.ClientSession, f: dict[str, Any]) -> Any:
        key, mark = str(f["id"]), str(f.get("md5Checksum") or f.get("modifiedTime") or "")
        if key not in self._read or self._read[key][0] != mark:
            try:
                self._read[key] = (mark, json.loads((await self.drive.read(http, key)).decode("utf-8")))
            except (ValueError, UnicodeDecodeError):
                self._read[key] = (mark, None)
        return self._read[key][1]

    async def _run(self, what: Any) -> Any:
        async with self._one:
            try:
                async with aiohttp.ClientSession(timeout=LONG) as http:
                    done = await what(http)
            except CloudError as e:
                self.problem = str(e)
                self.drive.forget()
                raise
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError, KeyError, TypeError) as e:
                self.problem = f"Google Drive couldn't be reached: is this device on the internet? ({type(e).__name__})"
                self.drive.forget()
                raise CloudError(self.problem) from e
            self.problem = ""
            return done

    async def up(self, device: str, name: str, recordings: list[tuple[dict[str, Any], dict[str, Path]]]) -> dict[str, str]:
        """
        Put up each recording that isn't there as it is here: [(what handover says of it, with "stamp" and "files",
        each file's place on this device)]. Returns {stamp: the device that has taken it over}; one that was taken
        over is not sent again.
        """
        if not DEVICE.fullmatch(device):
            raise CloudError("This device has no name the cloud can file it under.")
        if not recordings:
            return {}                   # a device that filmed nothing has no folder there

        async def go(http: aiohttp.ClientSession) -> dict[str, str]:
            mine = await self.drive.folder(http, f"{self.under()}/{STUDIO}/{SHOOTS}/{device}")
            there = await self.drive.listed(http, mine)
            taken: dict[str, str] = {}
            for f in there:
                if (m := TAKEN.fullmatch(str(f["name"]))) and m.group(1) not in taken:
                    said = await self._json(http, f)
                    taken[m.group(1)] = str((said or {}).get("by") or "another device")[:80] if isinstance(said, dict) else "another device"
            todo = []
            for entry, paths in recordings:
                about = {**entry, "format": "studio-shoot", "version": 1, "device": device, "device_name": name[:80]}
                mark = hashlib.sha256(json.dumps(about, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
                if str(entry["stamp"]) not in taken and self._up.get(str(entry["stamp"])) != mark:
                    todo.append((entry, paths, about, mark))
            for n, (entry, paths, about, mark) in enumerate(todo):
                stamp = str(entry["stamp"])
                self.sending, self.waiting = str(entry.get("name") or stamp), len(todo) - n - 1
                folder = next((str(f["id"]) for f in there if f.get("mimeType") == FOLDER and f["name"] == stamp), None) \
                    or await self.drive.folder(http, f"{self.under()}/{STUDIO}/{SHOOTS}/{device}/{stamp}")
                has: dict[str, dict[str, Any]] = {}
                for f in await self.drive.listed(http, folder):
                    has.setdefault(str(f["name"]), f)
                for f in entry["files"]:
                    inside, old = str(f["path"]), has.get(str(f["path"]))
                    if old is None or str(old.get("size")) != str(f["size"]):
                        await self.drive.put_file(http, folder, inside, paths[inside], str(old["id"]) if old else None)
                data = json.dumps(about, ensure_ascii=False).encode("utf-8")
                await self.drive.write(http, folder, ABOUT, data, str(has[ABOUT]["id"]) if ABOUT in has else None)
                self._up[stamp] = mark
            return taken
        try:
            done: dict[str, str] = await self._run(go)
        finally:
            self.sending, self.waiting = "", 0
        return done

    async def there(self, own: str = "") -> list[dict[str, Any]]:
        """
        The other devices' recordings that are whole in the cloud, newest first, as handover lists one ("stamp",
        "name", "for", "files", ...), with "device_name" and, once one was taken over, "taken_by".
        """
        async def go(http: aiohttp.ClientSession) -> list[dict[str, Any]]:
            top = await self.drive.folder(http, f"{self.under()}/{STUDIO}/{SHOOTS}")
            found: dict[str, dict[str, Any]] = {}
            where: dict[str, tuple[str, dict[str, str]]] = {}
            for device in await self.drive.listed(http, top):
                if device.get("mimeType") != FOLDER or device["name"] == own or not DEVICE.fullmatch(str(device["name"])):
                    continue
                inside = await self.drive.listed(http, str(device["id"]))
                taken: dict[str, str] = {}
                for f in inside:
                    if (m := TAKEN.fullmatch(str(f["name"]))) and m.group(1) not in taken:
                        said = await self._json(http, f)
                        taken[m.group(1)] = str((said or {}).get("by") or "another device")[:80] if isinstance(said, dict) else "another device"
                for folder in inside:
                    stamp = str(folder["name"])
                    if folder.get("mimeType") != FOLDER or not TAKEN.fullmatch(f"taken-{stamp}.json") or stamp in found:
                        continue
                    has: dict[str, dict[str, Any]] = {}
                    for f in await self.drive.listed(http, str(folder["id"])):
                        has.setdefault(str(f["name"]), f)
                    about = await self._json(http, has[ABOUT]) if ABOUT in has else None
                    if not isinstance(about, dict) or about.get("format") != "studio-shoot" or about.get("stamp") != stamp \
                            or not isinstance(about.get("files"), list):
                        continue        # not all of it is there yet
                    files = [f for f in about["files"] if isinstance(f, dict) and isinstance(f.get("path"), str) and isinstance(f.get("size"), int)]
                    if len(files) != len(about["files"]) or any(str(has.get(f["path"], {}).get("size")) != str(f["size"]) for f in files):
                        continue
                    found[stamp] = {**about, "files": files, "bytes": sum(f["size"] for f in files),
                                    **({"taken_by": {"name": taken[stamp]}} if stamp in taken else {})}
                    where[stamp] = (str(device["id"]), {f["path"]: str(has[f["path"]]["id"]) for f in files})
            self._where = where
            return [found[stamp] for stamp in sorted(found, reverse=True)]
        done: list[dict[str, Any]] = await self._run(go)
        return done

    def file(self, stamp: str, inside: str) -> str | None:
        """The id in the Drive of one file of a recording that `there` listed."""
        return self._where.get(stamp, ("", {}))[1].get(inside)

    async def taken(self, stamp: str, by: str) -> bool:
        """Leave word that this device has the whole of a recording and carries on with it. False if it isn't one that was listed."""
        if stamp not in self._where:
            return False

        async def go(http: aiohttp.ClientSession) -> bool:
            folder, name = self._where[stamp][0], f"taken-{stamp}.json"
            if not any(f["name"] == name for f in await self.drive.listed(http, folder)):
                await self.drive.write(http, folder, name, json.dumps({"by": by[:80], "at": round(time.time())}).encode("utf-8"))
            return True
        done: bool = await self._run(go)
        return done
