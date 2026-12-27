"""
Clearing a session off the prompter once Google Drive has all of it.

What goes is the big files: the camera's clips, the sound, and the sound
and film in the edit's folder. What stays is the session itself (its
lines, its reads, the short piece of sound of each read) and every small
file of its shoot folder, with cleared.json saying what went.

Nothing is taken on trust. Each file here is summed (MD5), Google Drive is
asked what it holds at that moment, with its own sums, and a file goes
only if one of the same size and sum is there. An old "uploaded" is never
enough. If a single file is not there, nothing of that session goes, and
what is missing is said. Nothing here ever goes by itself: a person
presses it. And nothing is ever deleted from the Drive: rclone is only
ever asked to list and to copy.

The run as it was recorded is a case of its own. The edit's copy of it
often begins with a sliver of silence, so that it is in step with the
picture (wavs.pad_wav), and is then not the same file. It counts as being
in the Drive if the copy sent holds every byte of its sound.

A cleared session keeps a print of each of its clips, so that its card,
put in again, brings nothing back (ingest.py), and no work can be asked
for it any more (pipeline.py): an edit made now would have nothing in it,
and would be sent over the good one.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import re
import struct
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import storage
from .conform import cameras, cards
from .conform.media import VIDEO
from .deliver import Delivery
from .pipeline import Pipeline, in_background
from .safefile import LOCK, write_safely
from .shootfolder import Shoots

logger = logging.getLogger(__name__)

SUMS = "sums.json"              # the sums made so far, beside the recordings: a file is read once, unless it changes
RECORD = "cleared.json"         # in the shoot folder: what was cleared, and where it is
ORIGINALS = "Original sound"    # where the prompter's own runs go in the Drive, when they are sent as they are
MEDIA = storage.FILMED | set(cards.CLIPS) | set(cards.SMALL) | {".mkv"}
READ = re.compile(r"take_\d+\.wav")     # the short piece kept of each read: it stays, so a session can still be heard
BLOCK = 4 << 20
OFFER_DAYS = 3.0                # a session sent longer ago is not asked about by itself
Sig = tuple[int, int]


def sig(path: Path) -> Sig:
    info = path.stat()
    return info.st_size, info.st_mtime_ns


@dataclass
class Piece:
    """A file that would go: where it is, how it was when it was summed, and the size and sum the Drive must have."""
    path: Path
    to: str                     # its place in the session's folder in the Drive
    was: Sig = (0, 0)
    size: int = 0
    md5: str = ""


@dataclass
class Look:
    """What a check found."""
    state: str = "waiting"      # waiting, checking, safe, not, clearing, sending
    why: str = ""               # why it can't be cleared, in words
    missing: list[str] = field(default_factory=list)
    sendable: bool = False      # whether sending what is missing would help
    progress: float | None = None
    pieces: list[Piece] = field(default_factory=list)
    sent: float = 0.0           # when what it looked at had been sent
    passing: bool = False       # whether what stands in the way may be gone in a minute (a camera still sending, no internet)


def sound_at(path: Path) -> tuple[bytes, int, int]:
    """(What kind of sound, where it begins, how long it is) in a WAV written here. Raises ValueError."""
    with open(path, "rb") as f:
        head = f.read(4096)
        end = f.seek(0, 2)
    at, data = head.find(b"fmt "), head.find(b"data")
    if head[:4] != b"RIFF" or at < 0 or data < 0:
        raise ValueError("not a WAV")
    fmt = head[at + 8:at + 24]
    width = struct.unpack("<H", fmt[12:14])[0] or 1
    return fmt, data + 8, (end - data - 8) // width * width


def holds(copy: Path, run: Path) -> bool:
    """Whether a WAV has another's sound in it, every byte, with nothing but silence before it and nothing after."""
    try:
        (kind, at, long), (other, start, short) = sound_at(copy), sound_at(run)
        # Under a tenth of a second is put before one, to be in step with the picture
        if kind != other or not 0 < short <= long or long - short > struct.unpack("<I", kind[8:12])[0] // 10:
            return False
        with open(copy, "rb") as a, open(run, "rb") as b:
            a.seek(at)
            if any(a.read(long - short)):
                return False
            b.seek(start)
            left = short
            while left > 0:
                one, two = a.read(min(BLOCK, left)), b.read(min(BLOCK, left))
                if not one or one != two:
                    return False
                left -= len(one)
        return True
    except (OSError, ValueError, struct.error):
        return False


class Clearing:
    """
    One folder of recordings, and what may be cleared from it.

    Args:
        queue: its jobs
        shoots: its shoot folders
        delivery: what sends to the Drive (and knows how to ask it things)
        folder: where the recordings are
        blocked: why a recording must be left alone just now ("" if it need not be)
        closing: called with its stamp just before a recording is cleared
        changed: called (and awaited) when there is something new to show
    """

    def __init__(self, queue: Pipeline, shoots: Shoots, delivery: Delivery, folder: Path | str,
                 blocked: Callable[[str], str] = lambda stamp: "", closing: Callable[[str], None] = lambda stamp: None,
                 changed: Callable[[], Awaitable[None]] | None = None) -> None:
        self.queue, self.shoots, self.delivery, self.folder = queue, shoots, delivery, Path(folder)
        self.blocked, self.closing, self.changed = blocked, closing, changed
        self.looks: dict[str, Look] = {}
        self._due: list[tuple[str, str]] = []       # (what to do, which recording), one at a time
        self._task: asyncio.Future[None] | None = None
        self._told = 0.0
        self._sums: dict[str, list[Any]] = {}
        with contextlib.suppress(OSError, ValueError, AttributeError):
            self._sums = {str(k): v for k, v in json.loads((self.folder / SUMS).read_text(encoding="utf-8")).items()
                          if isinstance(v, list) and len(v) == 3}

    # -------------------------------------------------------- what there is

    def _filmed_here(self, stamp: str) -> list[Path]:
        """The clips the prompter recorded itself, from a camera on USB."""
        try:
            events = json.loads((self.folder / f"session_{stamp}.json").read_text(encoding="utf-8")).get("events") or []
        except (OSError, ValueError, AttributeError):
            return []
        names = {Path(str(e["file"])).name for e in events if isinstance(e, dict) and e.get("event") == "clip" and e.get("file")}
        paths = [self.folder / "clips" / n for n in sorted(names) if re.fullmatch(r"usb_[0-9_-]+[.]mov", n)]
        return [p for q in paths for p in (q, q.with_suffix(".mkv")) if p.is_file()]

    def pieces(self, stamp: str) -> list[Piece]:
        """Every big file of a recording: all of them must be in the Drive before any goes."""
        from .conform.cli import places
        root = self.shoots.root(stamp)
        footage = storage.clips_in(self.folder, stamp, root)
        clips_to = places(root)["footage"].relative_to(root).as_posix() if root is not None else "Footage"
        found: dict[Path, Piece] = {}

        def add(path: Path, to: str) -> None:
            if path.is_file() and not path.is_symlink():
                found.setdefault(path, Piece(path, to))
        for path in sorted(footage.rglob("*")) if footage.is_dir() else []:
            if path.name != cameras.NOTE and not path.name.endswith(LOCK):
                add(path, f"{clips_to}/{path.relative_to(footage).as_posix()}")
        for path in sorted(root.rglob("*")) if root is not None else []:
            if path.suffix.lower() in MEDIA:
                add(path, path.relative_to(root).as_posix())            # type: ignore[arg-type]
        for path in sorted((self.folder / f"audio_{stamp}").glob("*")):
            if path.suffix.lower() in MEDIA and not READ.fullmatch(path.name):
                add(path, f"{ORIGINALS}/{path.name}")
        for path in self._filmed_here(stamp):
            add(path, f"{clips_to}/{path.name}")
        return list(found.values())

    def bytes_of(self, stamp: str) -> int:
        total = 0
        for piece in self.pieces(stamp):
            with contextlib.suppress(OSError):
                total += piece.path.stat().st_size
        return total

    def refused(self, stamp: str) -> str:
        """Why a recording can't be called safe, by what is known here without asking the Drive."""
        job = self.queue.jobs.get(stamp)
        if job is None:
            return "Not on Google Drive"
        facts, stages = job.get("facts") or {}, job["stages"]
        if self.queue.at_work(stamp):
            return "Still being worked on"
        if why := self.blocked(stamp):
            return why
        if facts.get("cleared"):
            return ""                   # begun before, and not finished: only what is left is looked at
        if stages["deliver"]["state"] != "done":
            return stages["deliver"].get("message") if stages["deliver"]["state"] == "failed" and stages["deliver"].get("message") else \
                stages["deliver"].get("message") or "Not uploaded yet"
        unread = [str(n) for n in (facts.get("unread") or {}).values()]
        if unread:
            return f"{', '.join(unread[:3])}{f' and {len(unread) - 3} more' if len(unread) > 3 else ''} could not be read from the card, so not everything is uploaded"
        if facts.get("cut_off") or any(st.get("waits") for st in stages.values()):
            return "Some of its clips have not come in yet"
        return ""

    # ------------------------------------------------------------ the sums

    def _sum(self, path: Path, on: Callable[[int], None]) -> tuple[Sig, str]:
        """(How a file is now, its MD5.) Read only if it was not before, or has changed since. On a thread; it waits while the prompter runs."""
        now, key = sig(path), path.relative_to(self.folder).as_posix() if self.folder in path.parents else str(path)
        kept = self._sums.get(key)
        if kept is not None and (kept[0], kept[1]) == now:
            on(now[0])
            return now, str(kept[2])
        digest = hashlib.md5()
        with open(path, "rb") as f:
            while block := f.read(BLOCK):
                digest.update(block)
                on(len(block))
                while self.queue.busy():
                    time.sleep(self.queue.poll)
        if sig(path) != now:
            raise OSError(f"{path.name} changed while it was being read")
        self._sums[key] = [*now, digest.hexdigest()]
        return now, digest.hexdigest()

    def _keep_sums(self) -> None:
        self._sums = {k: v for k, v in self._sums.items() if (self.folder / k).is_file()}
        with contextlib.suppress(OSError):
            write_safely(self.folder / SUMS, json.dumps(self._sums))

    def _summed(self, pieces: list[Piece], on: Callable[[float], None]) -> None:
        total, done = sum(p.path.stat().st_size for p in pieces) or 1, 0

        def more(n: int) -> None:
            nonlocal done
            done += n
            on(done / total)
        try:
            for piece in pieces:
                piece.was, piece.md5 = self._sum(piece.path, more)
                piece.size = piece.was[0]
        finally:
            self._keep_sums()

    # ----------------------------------------------------------- the check

    async def there(self, job: dict[str, Any]) -> set[tuple[int, str]]:
        """The size and sum of every file in a recording's folder in the Drive, as the Drive says now. Raises RuntimeError."""
        return self._sizes(await self.delivery.listed(job, self.shoots.root(job["stamp"])))

    @staticmethod
    def _sizes(listed: list[dict[str, Any]]) -> set[tuple[int, str]]:
        return {(int(e.get("Size") or 0), str(md5).lower()) for e in listed
                for kind, md5 in (e.get("Hashes") or {}).items() if kind.lower() == "md5" and md5}

    def _stand_in(self, pieces: list[Piece], there: set[tuple[int, str]]) -> None:
        """A run that is not in the Drive as it is: if a copy that is there holds all of its sound, that is the one to go by."""
        own = self.folder.resolve()
        sent = [p for p in pieces if (p.size, p.md5) in there and p.path.suffix.lower() == ".wav" and not p.to.startswith(ORIGINALS + "/")]
        for piece in pieces:
            if (piece.size, piece.md5) in there or piece.path.suffix.lower() != ".wav" or \
                    not (piece.path.parent.parent.resolve() == own and piece.path.parent.name.startswith("audio_")):
                continue
            for copy in sent:
                if holds(copy.path, piece.path) and sig(copy.path) == copy.was:
                    piece.size, piece.md5 = copy.size, copy.md5
                    break

    async def _check(self, stamp: str) -> Look:
        look = self.looks.setdefault(stamp, Look())
        look.state, look.why, look.missing, look.sendable, look.progress, look.pieces, look.passing = "checking", "", [], False, 0.0, [], False
        await self._tell(True)

        def no(why: str, passing: bool = False) -> Look:
            look.state, look.why, look.progress, look.passing = "not", why, None, passing
            return look

        def now() -> bool:
            return self.queue.at_work(stamp) or bool(self.blocked(stamp))
        if why := self.refused(stamp):
            return no(why, now())
        job = self.queue.jobs[stamp]
        look.sent = float(job["facts"].get("sent_at") or 0)
        loop = asyncio.get_running_loop()

        def on(part: float) -> None:
            look.progress = round(part, 3)
            loop.call_soon_threadsafe(lambda: asyncio.ensure_future(self._tell()))
        try:
            pieces = await in_background(lambda: self.pieces(stamp))
            if (half := next((p.path.name for p in pieces if p.path.name.endswith((".part", ".new"))), None)) is not None:
                return no(f"{half.removesuffix('.part').removesuffix('.new')} is only partly copied")
            if not pieces:
                return no("Nothing left to clear")
            there = await self.there(job)               # before the long read: with no internet it is not begun
            await in_background(lambda: self._summed(pieces, on))
            await in_background(lambda: self._stand_in(pieces, there))
        except (OSError, RuntimeError) as e:
            return no(str(e) or type(e).__name__, True)
        gone = [p for p in pieces if (p.size, p.md5) not in there]
        look.progress = None
        if why := self.refused(stamp):
            return no(why, now())
        if gone:
            look.missing, look.sendable = [p.to for p in gone], True
            names = [p.path.name for p in gone[:3]]
            return no(f"{', '.join(names)}{f' and {len(gone) - 3} more' if len(gone) > 3 else ''} "
                      f"{'is' if len(gone) == 1 else 'are'} not on Google Drive")
        look.state, look.pieces = "safe", pieces
        return look

    # --------------------------------------------------------- the clearing

    async def clear(self, stamp: str) -> tuple[int, str]:
        """
        Clear one recording. Only one just found safe, only if it is still exactly as it was then, and only after the
        Drive has been asked once more. Returns (the bytes freed, why not or what was left).
        """
        look = self.looks.get(stamp)
        if look is None or look.state != "safe":
            return 0, "It has not been checked"
        look.state = "clearing"
        await self._tell(True)
        try:
            listed = await self.delivery.listed(self.queue.jobs[stamp], self.shoots.root(stamp))
            there = self._sizes(listed)
            now = await in_background(lambda: {p.path for p in self.pieces(stamp)})
        except (OSError, RuntimeError, KeyError) as e:
            look.state, look.why, look.pieces = "not", str(e) or "It could not be checked", []
            return 0, look.why
        why = "The prompter is running" if self.queue.busy() else self.refused(stamp)
        if not why and any((p.size, p.md5) not in there for p in look.pieces):
            why = "It is not all on Google Drive any more"
        if not why and now != {p.path for p in look.pieces}:
            why = "Its files have changed: check it again"
        if not why:
            why = self._marked(stamp, look.pieces, listed)
        if why:
            look.state, look.why, look.pieces = "not", why, []
            return 0, why
        freed, left = await in_background(lambda: self._remove(stamp, look.pieces))
        if left:
            look.state, look.why, look.pieces = "not", f"{len(left)} file{'' if len(left) == 1 else 's'} could not be cleared, and stayed: {', '.join(left[:3])}", []
            return freed, look.why
        del self.looks[stamp]
        return freed, ""

    def _marked(self, stamp: str, pieces: list[Piece], listed: list[dict[str, Any]]) -> str:
        """Note that it is cleared, on the disk, before a file goes: a power cut half way must not make it look short of its clips. Returns why not."""
        self.closing(stamp)
        job = self.queue.jobs[stamp]
        facts, footage = job["facts"], storage.clips_in(self.folder, stamp, self.shoots.root(stamp))
        was, before = facts.get("cleared"), dict(facts)
        prints = {cameras.fingerprint(p.path) for p in pieces if footage in p.path.parents} - {""}
        # A clip removed by hand before this left no print: it is known by its name and exact size on the Drive (ingest.chosen)
        there = {f"{Path(str(e.get('Path') or '')).name} {int(e.get('Size') or 0)}" for e in listed
                 if Path(str(e.get("Path") or "")).suffix.lower() in VIDEO}
        facts["cleared"] = {"at": round(time.time()), "bytes": sum(p.was[0] for p in pieces) + ((was or {}).get("bytes") or 0),
                            "prints": sorted(prints | set((was or {}).get("prints") or ())),
                            "there": sorted(there | set((was or {}).get("there") or ()))}
        facts.pop("edit_missing", None)
        if self.queue.save(sure=True):
            return ""
        job["facts"] = before
        return "Couldn't note it on the prompter's drive, so nothing was cleared"

    def _remove(self, stamp: str, pieces: list[Piece]) -> tuple[int, list[str]]:
        from .conform.cli import places
        root = self.shoots.root(stamp)
        if root is not None:
            record = places(root)["session"] / RECORD
            said: dict[str, Any] = {}
            with contextlib.suppress(OSError, ValueError):
                said = json.loads(record.read_text(encoding="utf-8"))
            files = [*(said.get("files") or []), *({"file": p.to, "size": p.was[0], "md5": p.md5} for p in pieces)]
            with contextlib.suppress(OSError):
                record.parent.mkdir(parents=True, exist_ok=True)
                write_safely(record, json.dumps({"cleared": round(time.time()), "in": self.queue.jobs[stamp].get("link") or "", "files": files},
                                                indent=1, ensure_ascii=False))
        freed, left = 0, []
        for piece in pieces:
            try:
                if sig(piece.path) != piece.was:
                    left.append(piece.path.name)        # not the file that was checked
                    continue
                piece.path.unlink()
                freed += piece.was[0]
            except FileNotFoundError:
                continue
            except OSError as e:
                logger.warning("Couldn't clear %s: %s", piece.path, e)
                left.append(piece.path.name)
        self._keep_sums()
        logger.info("Cleared %s: %.1f GB, %d files left", stamp, freed / 1e9, len(left))
        return freed, left

    # ------------------------------------------------------ sending the rest

    def everything(self, stamp: str) -> list[Piece]:
        """Every file of a recording that would be missed, the small ones too: what a backup is of."""
        root = self.shoots.ready(stamp)
        found = {p.path: p for p in self.pieces(stamp)}
        for path in sorted(root.rglob("*")):
            if path.is_file() and not path.is_symlink() and not path.name.endswith((LOCK, ".part", ".new")) and path != root / "jobs.json":
                found.setdefault(path, Piece(path, path.relative_to(root).as_posix()))
        for path in sorted((self.folder / f"audio_{stamp}").glob("*")):
            if path.is_file() and not path.name.endswith((LOCK, ".part")):
                found.setdefault(path, Piece(path, f"{ORIGINALS}/{path.name}"))
        return [p for p in found.values() if not p.path.name.endswith((".part", ".new"))]

    async def _send(self, stamp: str, every: bool) -> Look:
        """Send whatever of a recording the Drive does not have: the big files, or everything (a backup)."""
        look = self.looks.setdefault(stamp, Look())
        look.state, look.why, look.progress, look.missing = "sending", "", 0.0, []
        await self._tell(True)
        job = self.queue.jobs.get(stamp)
        loop = asyncio.get_running_loop()

        def on(part: float) -> None:
            look.progress = round(min(1.0, part), 3)
            loop.call_soon_threadsafe(lambda: asyncio.ensure_future(self._tell()))
        try:
            if job is None:
                raise RuntimeError("That session is gone")
            if self.queue.at_work(stamp):
                raise RuntimeError("Still being worked on")
            if job["facts"].get("cleared"):
                raise RuntimeError("It was cleared off the prompter: it is on Google Drive already")
            pieces = await in_background(lambda: self.everything(stamp) if every else self.pieces(stamp))
            root = await asyncio.to_thread(self.shoots.ready, stamp)
            if "under" not in job["facts"]:
                job["facts"].update(under=job["facts"].get("into", ""), under_part=job["facts"].get("part", ""))
            self.queue.save()
            there = await self.there(job) if job.get("link") or job["facts"].get("sent_at") else set()
            await in_background(lambda: self._summed(pieces, lambda part: on(part / 4)))
            if not every:
                await in_background(lambda: self._stand_in(pieces, there))
            todo = [p for p in pieces if (p.size, p.md5) not in there]
            groups: dict[tuple[Path, str], list[Piece]] = {}
            for p in todo:
                groups.setdefault((p.path.parent, p.to.rpartition("/")[0]), []).append(p)
            total, before = sum(p.size for p in todo) or 1, 0
            for (folder, to), its in sorted(groups.items(), key=lambda g: sum(p.size for p in g[1])):
                await self.delivery.put(job, root, folder, to, [p.path.name for p in its],
                                        lambda n, b=before: on(0.25 + 0.75 * (b + n) / total), self.queue)
                before += sum(p.size for p in its)
            if every:
                left = await self.there(job)
                if any((p.size, p.md5) not in left for p in pieces):
                    raise RuntimeError("Not all of it arrived on Google Drive: try again")
                job["facts"]["backed_up"] = round(time.time())
                self.queue.save()
        except (OSError, RuntimeError) as e:
            look.state, look.why, look.progress, look.sendable = "not", str(e) or type(e).__name__, None, not every
            return look
        look.progress = None
        return look

    # ------------------------------------------------------- one at a time

    def ask(self, what: str, stamps: list[str]) -> None:
        """Queue a "check", a "send" (what is missing, then a check) or a "backup" of some recordings."""
        for stamp in stamps:
            look = self.looks.get(stamp)
            if (what, stamp) in self._due or (look is not None and look.state in ("checking", "sending", "clearing")):
                continue
            self.looks[stamp] = Look()
            self._due.append((what, stamp))
        if self._due and (self._task is None or self._task.done()):
            self._task = asyncio.ensure_future(self._run())

    async def _run(self) -> None:
        while self._due:
            what, stamp = self._due.pop(0)
            await self.queue.clear()
            try:
                if what != "check":
                    look = await self._send(stamp, what == "backup")
                    if look.state != "sending":
                        continue
                    if what == "backup" and self.queue.jobs[stamp]["stages"]["deliver"]["state"] != "done":
                        self.looks.pop(stamp, None)
                        continue
                await self._check(stamp)
            except asyncio.CancelledError:
                raise
            except Exception:                   # one that can't be checked is not safe, and never stops the rest
                logger.exception("Checking %s failed", stamp)
                self.looks[stamp] = Look("not", "It could not be checked")
            finally:
                await self._tell(True)

    async def settled(self) -> None:
        if self._task is not None:
            await self._task

    async def stop(self) -> None:
        self._due.clear()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task

    async def _tell(self, now: bool = False) -> None:
        if self.changed is not None and (now or time.monotonic() - self._told > 0.7):
            self._told = time.monotonic()
            await self.changed()

    # ------------------------------------------------------------ the offer

    def _fresh(self, job: dict[str, Any]) -> bool:
        """Whether a recording was sent lately and nobody has been asked about it, with nothing about it to look at first."""
        facts, stages = job.get("facts") or {}, job["stages"]
        sent = float(facts.get("sent_at") or 0)
        return (stages["deliver"]["state"] == "done" and not facts.get("cleared") and facts.get("offered") != sent
                and -60 < time.time() - sent < OFFER_DAYS * 86400 and "done" in (stages["conform"]["state"], stages["sync"]["state"])
                and not any(job.get("notes", {}).values()) and not self.queue.at_work(job["stamp"]))

    def look_out(self) -> None:
        """Whatever has just been sent is checked by itself, so that the question can be asked. (Checked: never cleared.)"""
        for stamp, look in list(self.looks.items()):
            job = self.queue.jobs.get(stamp)
            if job is None or (look.state in ("safe", "not") and look.sent and look.sent != float(job["facts"].get("sent_at") or 0)) or \
                    (look.state == "not" and look.passing and self._fresh(job)):
                del self.looks[stamp]           # gone, sent again since, or worth another look
        self.ask("check", [s for s, job in self.queue.jobs.items() if s not in self.looks and self._fresh(job) and not self.queue.hidden(s)])

    def offer(self) -> list[str]:
        """The recordings to ask about: sent, checked, safe, and not said "not now" to."""
        return sorted(s for s, look in self.looks.items() if look.state == "safe" and s in self.queue.jobs and self._fresh(self.queue.jobs[s])
                      and not self.queue.hidden(s))

    def later(self) -> None:
        for stamp in self.offer():
            self.queue.jobs[stamp]["facts"]["offered"] = float(self.queue.jobs[stamp]["facts"].get("sent_at") or 0)
        self.queue.save()

    def state(self) -> list[dict[str, Any]]:
        """Each recording with anything big left, for the screens. (Reads the disk: on a thread.)"""
        out = []
        for stamp, job in sorted(self.queue.jobs.items(), reverse=True):
            size = 0 if self.queue.hidden(stamp) else self.bytes_of(stamp)
            if not size:
                continue
            look, sent = self.looks.get(stamp), job["stages"]["deliver"]["state"] == "done"
            out.append({"stamp": stamp, "name": job["name"], "bytes": size, "sent": sent, "link": job.get("link") or "",
                        "state": look.state if look is not None else "", "progress": look.progress if look is not None else None,
                        "why": look.why if look is not None else "" if sent else self.refused(stamp),
                        "missing": look.missing[:50] if look is not None else [], "sendable": bool(look and look.sendable),
                        "notes": [n for its in (job.get("notes") or {}).values() for n in its],
                        "begun": bool((job.get("facts") or {}).get("cleared"))})
        return out
