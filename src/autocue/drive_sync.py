"""
Keep the scripts folder in step with a Google Drive folder.

The folder is shared "Anyone with the link: Viewer", so no Google sign-in,
tokens or app permissions are needed (Google blocks self-written apps from
Drive on some accounts). The folder's public listing gives the Docs in it,
and each Doc is downloaded with Google's own "export as Markdown" link.

The listing has no reliable modified times, so changes are found by
comparing the text. To stay light on Google, the script on screen is
checked every few seconds and the whole folder about once a minute; when
nobody is prompting or using the controls, everything slows to once a
minute. After each pass the folder is compared with how it looked before,
and the callback is told which scripts changed and whether the list of
scripts changed, so the server can update the prompter live.
"""

from __future__ import annotations

import asyncio
import contextlib
import html
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Protocol

import aiohttp

logger = logging.getLogger(__name__)

# relative path (posix) -> (mtime_ns, size)
Snapshot = dict[str, tuple[int, int]]
OnChange = Callable[[set[str], bool], Awaitable[None]]

MANIFEST_NAME = ".drive-sync.json"
# Never delete more than this many scripts in one pass when that is also
# most of the folder: more likely a Drive hiccup than a clear-out.
MAX_DELETE = 20


class DriveError(Exception):
    """The Apps Script web app could not be reached or reported an error."""


# ------------------------------------------------------------------ folder


def snapshot(folder: Path) -> Snapshot:
    """Record every Markdown script in a folder with its mtime and size."""
    result: Snapshot = {}
    if not folder.exists():
        return result
    for f in folder.rglob("*.md"):
        try:
            st = f.stat()
        except OSError:
            continue
        result[f.relative_to(folder).as_posix()] = (st.st_mtime_ns, st.st_size)
    return result


def diff(before: Snapshot, after: Snapshot) -> tuple[set[str], bool]:
    """
    Compare two snapshots.

    Returns the scripts whose content may have changed (present in both,
    with a different mtime or size) and whether scripts were added or
    removed.
    """
    changed = {p for p in before.keys() & after.keys() if before[p] != after[p]}
    listing_changed = before.keys() != after.keys()
    return changed, listing_changed


_UNSAFE = re.compile(r'[<>:"\\|?*\x00-\x1f]')


def safe_path(name: str) -> str:
    """
    Turn a Drive name such as "Series 2/Ep 3: Intro" into a safe relative
    path ending in .md. Folders are kept; anything that could escape the
    scripts folder or upset a filesystem is replaced.
    """
    parts = []
    for part in name.split("/"):
        part = _UNSAFE.sub("_", part).strip().strip(".")
        if part:
            parts.append(part)
    if not parts:
        parts = ["Untitled"]
    leaf = parts[-1]
    for ext in (".md", ".markdown", ".txt"):
        if leaf.lower().endswith(ext):
            leaf = leaf[: -len(ext)].rstrip() or "Untitled"
            break
    parts[-1] = leaf + ".md"
    return "/".join(parts)


def unique_path(path: str, used: set[str]) -> str:
    """Add " (2)", " (3)"... when two Docs would land on the same file."""
    candidate, n = path, 2
    while candidate.lower() in used:
        candidate = f"{path[:-3]} ({n}).md"
        n += 1
    used.add(candidate.lower())
    return candidate


def load_manifest(dest: Path) -> dict[str, dict[str, Any]]:
    """Which Drive file each local script came from: id -> {path, modified}."""
    try:
        data = json.loads((dest / MANIFEST_NAME).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_manifest(dest: Path, manifest: dict[str, dict[str, Any]]) -> None:
    tmp = dest / (MANIFEST_NAME + ".tmp")
    tmp.write_text(json.dumps(manifest, indent=1, sort_keys=True), encoding="utf-8")
    tmp.replace(dest / MANIFEST_NAME)


def write_if_changed(target: Path, text: str) -> bool:
    """Write a script atomically, leaving it alone if the text is the same."""
    try:
        if target.read_text(encoding="utf-8") == text:
            return False
    except OSError:
        pass
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".part")
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    tmp.replace(target)
    return True


def _remove(dest: Path, rel: str) -> None:
    target = dest / rel
    try:
        target.unlink()
    except OSError:
        return
    # Tidy folders that are now empty (never the scripts folder itself)
    parent = target.parent
    while parent != dest and parent.is_relative_to(dest):
        try:
            parent.rmdir()
        except OSError:
            break
        parent = parent.parent


# ------------------------------------------------------------------ client


class DriveClient(Protocol):
    async def list_files(self) -> list[dict[str, Any]]: ...
    async def get_file(self, file_id: str) -> dict[str, Any]: ...


def folder_id(link_or_id: str) -> str:
    """The folder ID from a Drive share link (or an ID given as is)."""
    s = link_or_id.strip()
    m = re.search(r"/folders/([A-Za-z0-9_-]{10,})", s) or re.search(r"[?&]id=([A-Za-z0-9_-]{10,})", s)
    if m:
        return m.group(1)
    if re.fullmatch(r"[A-Za-z0-9_-]{10,}", s):
        return s
    raise ValueError(f"not a Google Drive folder link: {link_or_id!r}")


# One entry in Google's public folder view: a link and a title
_ENTRY = re.compile(
    r'<div class="flip-entry"[^>]*id="entry-([A-Za-z0-9_-]+)".*?<a href="([^"]+)".*?'
    r'<div class="flip-entry-title">(.*?)</div>',
    re.S,
)
TEXT_EXTENSIONS = (".md", ".markdown", ".txt")


def parse_folder_view(page: str) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """
    Read Google's public folder view (drive.google.com/embeddedfolderview).
    Returns (scripts, subfolders); scripts are Google Docs and text files.
    """
    if "flip-list" not in page and "flip-entry" not in page:
        raise DriveError("cannot read the folder: check it is shared "
                         "'Anyone with the link: Viewer'")
    scripts: list[dict[str, str]] = []
    folders: list[dict[str, str]] = []
    for file_id, href, title in _ENTRY.findall(page):
        name = html.unescape(re.sub(r"<[^>]+>", "", title)).strip()
        href = html.unescape(href)
        if "/folders/" in href:
            folders.append({"id": file_id, "name": name})
        elif "docs.google.com/document/" in href:
            scripts.append({"id": file_id, "name": name, "kind": "doc"})
        elif name.lower().endswith(TEXT_EXTENSIONS):
            scripts.append({"id": file_id, "name": name, "kind": "file"})
    return scripts, folders


class PublicFolderClient:
    """Reads a Drive folder shared 'Anyone with the link' without signing in."""

    def __init__(self, link_or_id: str, timeout: float = 30.0, max_depth: int = 3) -> None:
        self.folder = folder_id(link_or_id)
        self.timeout = aiohttp.ClientTimeout(total=timeout)
        self.max_depth = max_depth
        self.kinds: dict[str, str] = {}  # file id -> "doc" or "file"
        self._session: aiohttp.ClientSession | None = None

    async def _fetch(self, url: str) -> str:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                timeout=self.timeout, headers={"User-Agent": "autocue-prompter"})
        try:
            async with self._session.get(url) as r:
                body = await r.text(encoding="utf-8", errors="replace")
                status = r.status
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            raise DriveError(f"cannot reach Google Drive: {e or type(e).__name__}") from e
        if status != 200:
            raise DriveError(f"HTTP {status} from Google Drive "
                             "(is the folder shared 'Anyone with the link'?)")
        return body

    async def list_files(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        await self._walk(self.folder, "", 0, out)
        return out

    async def _walk(self, fid: str, prefix: str, depth: int, out: list[dict[str, Any]]) -> None:
        page = await self._fetch(f"https://drive.google.com/embeddedfolderview?id={fid}")
        scripts, folders = parse_folder_view(page)
        for s in scripts:
            self.kinds[s["id"]] = s["kind"]
            # No reliable modified time in the public view: the text is compared
            out.append({"id": s["id"], "name": prefix + s["name"], "modified": None})
        if depth < self.max_depth:
            for f in folders:
                await self._walk(f["id"], prefix + f["name"] + "/", depth + 1, out)

    async def get_file(self, file_id: str) -> dict[str, Any]:
        if self.kinds.get(file_id, "doc") == "doc":
            url = f"https://docs.google.com/document/d/{file_id}/export?format=md"
        else:
            url = f"https://drive.google.com/uc?export=download&id={file_id}"
        text = await self._fetch(url)
        if text.lstrip().lower().startswith(("<!doctype html", "<html")):
            raise DriveError("Google sent a web page instead of the script "
                             "(is the Doc shared with the folder?)")
        return {"id": file_id, "text": text}

    async def close(self) -> None:
        if self._session is not None:
            await self._session.close()
            self._session = None


# ------------------------------------------------------------------ mirror


async def mirror(client: DriveClient, dest: Path, only: set[str] | None = None,
                 keep: Callable[[], set[str]] | None = None) -> None:
    """
    Make dest match the Drive folder: download new and changed scripts,
    follow renames, remove deleted ones. Only files this module created
    (listed in the manifest) are ever removed.

    With `only` (a set of local paths), just re-download those scripts
    without listing the folder: the quick check for the script on screen.

    `keep` names the scripts (by Drive's id) that are in use here: deleted
    in Drive, their copy stays, marked "gone" in the manifest.
    """
    dest.mkdir(parents=True, exist_ok=True)
    manifest = load_manifest(dest)

    if only is not None:
        wanted = {fid: (e["path"], e.get("modified")) for fid, e in manifest.items()
                  if e.get("path") in only and not e.get("gone")}
        force = True
    else:
        files = await client.list_files()
        kept = keep() if keep is not None else set()
        there = {str(f["id"]) for f in files}
        # A copy that is kept has its name: another script of that name gets a number
        used: set[str] = {str(e["path"]).lower() for fid, e in manifest.items() if fid not in there and fid in kept}
        wanted = {}
        for f in sorted(files, key=lambda f: (str(f.get("name", "")).lower(), str(f["id"]))):
            wanted[str(f["id"])] = (unique_path(safe_path(str(f.get("name", ""))), used),
                                    f.get("modified"))
        force = False

        # Deleted in Drive
        for fid in kept:
            if fid in manifest and fid not in wanted:
                manifest[fid]["gone"] = True
        gone = [fid for fid in manifest if fid not in wanted and fid not in kept]
        if len(gone) > MAX_DELETE and len(gone) > len(manifest) / 2:
            logger.warning("Drive sync: %d scripts missing from Drive; not deleting them "
                           "in case this is a Drive problem", len(gone))
        else:
            for fid in gone:
                _remove(dest, manifest.pop(fid)["path"])

    names = {rel for rel, _ in wanted.values()}
    try:
        for fid, (rel, modified) in wanted.items():
            old = manifest.get(fid)
            # Skip only when Drive gives a modified time and it is unchanged
            if (not force and old and modified is not None and old.get("path") == rel
                    and old.get("modified") == modified and (dest / rel).exists()):
                continue
            data = await client.get_file(fid)
            text = str(data.get("text", "")).replace("\r\n", "\n")
            if old and old.get("path") != rel and old["path"] not in names:      # else another script has that name now
                _remove(dest, old["path"])  # renamed or moved in Drive
            write_if_changed(dest / rel, text)
            manifest[fid] = {"path": rel, "modified": modified}
    finally:
        # Keep what did arrive, even if a download failed part-way
        save_manifest(dest, manifest)


class DriveSync:
    """
    Background loop that mirrors a Drive folder into a local folder.

    Every `interval` seconds the scripts named by `watch()` (the one on
    screen) are re-checked; every `full_interval` seconds the whole folder
    is. While `busy()` is False everything waits `idle_interval` instead.
    """

    def __init__(
        self,
        client: DriveClient,
        dest: Path,
        on_change: OnChange,
        interval: float = 5.0,
        full_interval: float = 60.0,
        idle_interval: float = 60.0,
        watch: Callable[[], set[str]] | None = None,
        busy: Callable[[], bool] | None = None,
        clock: Callable[[], float] = time.monotonic,
        on_state: Callable[[], Awaitable[None]] | None = None,
        keep: Callable[[], set[str]] | None = None,
    ) -> None:
        self.client = client
        self.dest = dest
        self.on_change = on_change
        self.interval = max(2.0, interval)
        self.full_interval = max(self.interval, full_interval)
        self.idle_interval = max(self.interval, idle_interval)
        self.watch = watch or (lambda: set())
        self.busy = busy or (lambda: True)
        self.clock = clock
        self.last_full: float | None = None
        self.last_error: str | None = None
        self.last_ok: float | None = None       # when the whole folder was last read, by the clock on the wall
        self.on_state = on_state
        self.keep = keep
        self._gone = {fid for fid, e in load_manifest(dest).items() if e.get("gone")}
        self._one = asyncio.Lock()              # a check asked for waits for the one being made
        self._task: asyncio.Task[None] | None = None

    @property
    def problem(self) -> str:
        """"" while all is well, else "offline" (Google can't be reached) or "folder" (it won't show the folder)."""
        if self.last_error is None:
            return ""
        return "offline" if self.last_error.startswith("cannot reach") else "folder"

    async def sync_once(self, only: set[str] | None = None) -> bool:
        """Run one pass and report changes. Returns True on success. One at a time."""
        async with self._one:
            was = self.problem
            ok = await self._pass(only)
            if ok and only is None:
                self.last_ok = time.time()
        if self.problem != was and self.on_state is not None:
            await self.on_state()
        return ok

    async def _pass(self, only: set[str] | None) -> bool:
        before = snapshot(self.dest)
        error: str | None = None
        try:
            await mirror(self.client, self.dest, only, self.keep)
        except DriveError as e:
            error = str(e)
        after = snapshot(self.dest)
        # Report whatever did arrive, even if the pass then failed
        changed, listing_changed = diff(before, after)
        gone = {fid for fid, e in load_manifest(self.dest).items() if e.get("gone")}
        listing_changed, self._gone = listing_changed or gone != self._gone, gone
        if changed or listing_changed:
            await self.on_change(changed, listing_changed)

        if error is not None:
            if error != self.last_error:  # log once, not every few seconds
                logger.warning("Drive sync failed: %s", error)
            self.last_error = error
            return False
        if self.last_error is not None:
            logger.info("Drive sync working again")
        self.last_error = None
        return True

    async def tick(self) -> bool:
        """One step of the loop: a full pass when due, else the quick check."""
        now = self.clock()
        if self.last_full is None or now - self.last_full >= self.full_interval:
            self.last_full = now
            return await self.sync_once()
        watched = self.watch()
        if watched:
            return await self.sync_once(only=watched)
        return True

    async def run(self) -> None:
        """Sync forever. Backs off to a minute while syncs keep failing."""
        logger.info("Drive sync -> %s (on screen every %.0fs, folder every %.0fs)",
                    self.dest, self.interval, self.full_interval)
        failures = 0
        while True:
            try:
                ok = await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Drive sync error")
                ok = False
            failures = 0 if ok else failures + 1
            if failures:
                delay = min(60.0, self.interval * 2 ** failures)
            else:
                delay = self.interval if self.busy() else self.idle_interval
            await asyncio.sleep(delay)

    def start(self) -> None:
        """Start the loop as a background task."""
        if self._task is None:
            self._task = asyncio.create_task(self.run())

    async def stop(self) -> None:
        """Stop the loop."""
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        close = getattr(self.client, "close", None)
        if close is not None:
            await close()
