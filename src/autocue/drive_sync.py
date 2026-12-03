"""
Keep the scripts folder in step with a Google Drive folder.

A small Google Apps Script web app, deployed from the user's own Google
account, lists the Google Docs (and plain text or Markdown files) in their
"Autocue Scripts" folder and serves each one as Markdown. Every few
seconds this module asks it what is there, downloads only what changed,
and mirrors renames and deletions. After each pass the folder is compared
with how it looked before, and the callback is told which scripts changed
and whether the list of scripts changed, so the server can update the
prompter live.

Using Apps Script means no Google Cloud project, client IDs or tokens on
the Pi: the web app's URL and a shared key are all it needs. The script
itself, with set-up steps, is tools/drive-apps-script.gs.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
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


class AppsScriptClient:
    """Talks to the Apps Script web app (tools/drive-apps-script.gs)."""

    def __init__(self, url: str, key: str, timeout: float = 30.0) -> None:
        self.url = url
        self.key = key
        self.timeout = aiohttp.ClientTimeout(total=timeout)
        self._session: aiohttp.ClientSession | None = None

    async def _call(self, **params: str) -> dict[str, Any]:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=self.timeout)
        try:
            # Apps Script answers with a redirect to the result; aiohttp follows it
            async with self._session.get(self.url, params={"key": self.key, **params}) as r:
                body = await r.text()
                if r.status != 200:
                    raise DriveError(f"HTTP {r.status} from Apps Script")
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            raise DriveError(f"cannot reach Apps Script: {e or type(e).__name__}") from e
        try:
            data = json.loads(body)
        except ValueError as e:
            # A Google sign-in or error page instead of JSON: usually the
            # deployment's access is not set to "Anyone"
            raise DriveError("Apps Script did not return JSON (check it is deployed "
                             "with access 'Anyone')") from e
        if not isinstance(data, dict):
            raise DriveError("unexpected reply from Apps Script")
        if data.get("error"):
            raise DriveError(str(data["error"]))
        return data

    async def list_files(self) -> list[dict[str, Any]]:
        files = (await self._call(action="list")).get("files", [])
        return [f for f in files if isinstance(f, dict) and f.get("id")]

    async def get_file(self, file_id: str) -> dict[str, Any]:
        return await self._call(action="get", id=file_id)

    async def close(self) -> None:
        if self._session is not None:
            await self._session.close()
            self._session = None


# ------------------------------------------------------------------ mirror


async def mirror(client: DriveClient, dest: Path) -> None:
    """
    Make dest match the Drive folder: download new and changed scripts,
    follow renames, remove deleted ones. Only files this module created
    (listed in the manifest) are ever removed.
    """
    dest.mkdir(parents=True, exist_ok=True)
    manifest = load_manifest(dest)
    files = await client.list_files()

    # Where each Drive file should live locally
    used: set[str] = set()
    wanted: dict[str, tuple[str, Any]] = {}
    for f in sorted(files, key=lambda f: (str(f.get("name", "")).lower(), str(f["id"]))):
        wanted[str(f["id"])] = (unique_path(safe_path(str(f.get("name", ""))), used),
                                f.get("modified"))

    # Deleted in Drive
    gone = [fid for fid in manifest if fid not in wanted]
    if len(gone) > MAX_DELETE and len(gone) > len(manifest) / 2:
        logger.warning("Drive sync: %d scripts missing from Drive; not deleting them "
                       "in case this is a Drive problem", len(gone))
    else:
        for fid in gone:
            _remove(dest, manifest.pop(fid)["path"])

    try:
        for fid, (rel, modified) in wanted.items():
            old = manifest.get(fid)
            if (old and old.get("path") == rel and old.get("modified") == modified
                    and (dest / rel).exists()):
                continue
            data = await client.get_file(fid)
            text = str(data.get("text", "")).replace("\r\n", "\n")
            if old and old.get("path") != rel:
                _remove(dest, old["path"])  # renamed or moved in Drive
            write_if_changed(dest / rel, text)
            manifest[fid] = {"path": rel, "modified": modified}
    finally:
        # Keep what did arrive, even if a download failed part-way
        save_manifest(dest, manifest)


class DriveSync:
    """Background loop that mirrors a Drive folder into a local folder."""

    def __init__(
        self,
        client: DriveClient,
        dest: Path,
        on_change: OnChange,
        interval: float = 5.0,
    ) -> None:
        self.client = client
        self.dest = dest
        self.on_change = on_change
        self.interval = max(2.0, interval)
        self.last_error: str | None = None
        self._task: asyncio.Task[None] | None = None

    async def sync_once(self) -> bool:
        """Run one pass and report changes. Returns True on success."""
        before = snapshot(self.dest)
        error: str | None = None
        try:
            await mirror(self.client, self.dest)
        except DriveError as e:
            error = str(e)
        after = snapshot(self.dest)
        # Report whatever did arrive, even if the pass then failed
        changed, listing_changed = diff(before, after)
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

    async def run(self) -> None:
        """Sync forever. Backs off to a minute while syncs keep failing."""
        logger.info("Drive sync: Apps Script -> %s every %.0fs", self.dest, self.interval)
        failures = 0
        while True:
            try:
                ok = await self.sync_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Drive sync error")
                ok = False
            failures = 0 if ok else failures + 1
            delay = self.interval if failures == 0 else min(60.0, self.interval * 2 ** failures)
            await asyncio.sleep(delay)

    def start(self) -> None:
        """Start the loop as a background task."""
        if self._task is None:
            self._task = asyncio.create_task(self.run())

    async def stop(self) -> None:
        """Stop the loop."""
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        close = getattr(self.client, "close", None)
        if close is not None:
            await close()
