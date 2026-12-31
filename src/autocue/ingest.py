"""
Footage from the camera to the prompter. A camera plugged in by USB (in
Mass Storage mode), or its card in a reader, shows up as a drive; a
Sony card is known by PRIVATE/M4ROOT/CLIP. The clips of a recording are
chosen by their times against the recording's own, copied with their
sidecar files (and proxies), and every copy is read back and checked.
The card is only ever read: it is mounted read-only (a Windows PC or a
Mac opens it itself, plugged.py), and nothing on it is changed or removed.

Each camera's clips go in a folder of their own (conform/cameras.py):
two cameras can each have a C0001.MP4, so a clip is here already only if
its content is, whatever is here by that name.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import errno
import functools
import hashlib
import json
import logging
import os
import re
import shutil
import time
from collections.abc import Awaitable, Callable, Iterator
from datetime import datetime
from pathlib import Path
from typing import Any, TypeVar

from . import footlist, ftpin, plugged, unlined
from .conform import cameras, live
from .conform.cards import CLIPS, card_at, kept_as, maker, raw_said, recordings, sorted_out
from .pipeline import CLEARED, Pipeline, Skip
from .safefile import write_safely
from .storage import LOW
from .suite import on_computer, shared_folder

logger = logging.getLogger(__name__)
T = TypeVar("T")

VIDEO = (".mp4", ".mov", ".mxf")
SLACK = 20 * 60                 # a camera's clock may be this far out (and an hour ahead: summer time)
FILED = 40                      # of a camera's clips here already, how many are asked about its clock
USUAL = 3600 + 300              # seconds a camera's clock is out by without anyone wondering: summer time, and some drift
ALONE = 64                      # seconds off the hour or half hour that one clip on its own is believed at
NEAR = 8                        # seconds between a camera being told to stop and its clip being written
BLOCK = 8 << 20
LOOSE_WAIT = 600.0              # seconds clips that match no session are left for the person to place, before they get a shoot of their own
LOOSE_SOON = 60.0               # and with no session of late to put them with: only long enough for another card to be found
LOOSE_GAP = 2 * 3600            # and how long without filming makes another shoot
LOOSE_AGE = 36 * 3600           # clips older than this are left on the card: it may hold months of other work
DEFAULTS: dict[str, Any] = {
    "card": True,               # look for a camera or card plugged into the Pi
    "auto": True,               # begin by itself when one is plugged in
    "proxies": True,            # bring the camera's proxy files too
    "edit": True,               # make the edit by itself once the footage is in
    "loose": True,              # a shoot of their own for clips that belong to no session (filmed without the prompter)
    "ftp": False,               # take clips the camera sends over Wi-Fi (FTP)
}
FORGET = 7 * 86400              # seconds a clip stopped on its way over Wi-Fi is not taken if it is sent again
MOST_KNOWN = 5000               # recordings whose files are kept as last read (read_once)
MOST_DAYS = 30                  # shootings listed of what is on a card and in no session, the latest first
INBOX = "wifi"                  # what arrives over Wi-Fi, in the list of cards
OWN = "own"                     # what the camera of this very phone or tablet filmed, in the same list
WEBCAM = "webcam:"             # what Multicam filmed with a webcam or USB camera of this computer, a folder for each, in the same list

try:                            # much the quicker check, if it is installed
    import xxhash

    def _hasher() -> Any:
        return xxhash.xxh64()
    CHECK = "xxh64"
except ImportError:
    def _hasher() -> Any:
        return hashlib.md5()
    CHECK = "md5"


def _as_it_is(path: Path) -> tuple[int, int] | None:
    """What tells that a file has changed. None: it isn't there."""
    try:
        st = path.stat()
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


def read_once(reads: Callable[..., T]) -> Callable[..., T]:
    """
    Of something worked out from a recording's own files and nothing else: kept until one of them changes. A look for new
    clips asks it of every recording for each of the others, and with 80 of them that held the prompter up for longer than
    the microphone's sound is kept (29 Dec 2026). What is given is a copy: the caller may change it.
    """
    known: dict[tuple[Path, ...], tuple[Any, T]] = {}

    @functools.wraps(reads)
    def asked(*paths: Path) -> T:
        now = tuple(_as_it_is(p) for p in paths)
        had = known.get(paths)
        if had is None or had[0] != now:
            if len(known) >= MOST_KNOWN:
                known.clear()
            had = known[paths] = (now, reads(*paths))
        return copy.copy(had[1])
    return asked


@read_once
def window(lines: Path) -> tuple[float, float] | None:
    """When a recording was shot: from its first take to its last, by the Pi's clock."""
    times = []
    try:
        for line in lines.read_text(encoding="utf-8").splitlines():
            with contextlib.suppress(ValueError):
                at = json.loads(line).get("at")
                if isinstance(at, (int, float)):
                    times.append(float(at))
    except OSError:
        return None
    return (min(times) - 60, max(times) + 60) if times else None


@read_once
def runs(session: Path, lines: Path) -> list[tuple[float, float]]:
    """
    The runs of a recording that have takes in them, as (rolled, stopped)
    by the Pi's clock: from what the cameras were told and said, kept in
    the session file. One with no take counts too if its sound was kept
    and is longer than a start pressed by mistake: the words may not have
    been made out. Empty if no camera was rolled by the prompter.
    """
    found = rolls(session)
    takes, kept = [], []
    with contextlib.suppress(OSError, ValueError, AttributeError, TypeError):
        kept = [(float(m["started"]), float(m["started"]) + float(m["seconds"])) for m in json.loads(session.read_text(encoding="utf-8")).get("masters") or []
                if isinstance(m, dict) and m.get("started") and (m.get("seconds") or 0) >= unlined.SHORTEST]
    with contextlib.suppress(OSError):
        for line in lines.read_text(encoding="utf-8").splitlines():
            with contextlib.suppress(ValueError):
                at = json.loads(line).get("at")
                if isinstance(at, (int, float)):
                    takes.append(float(at))
    return sorted({run for run in found if any(run[0] - 2 <= at <= run[1] + 5 for at in takes)
                   or any(began < run[1] and run[0] < ended for began, ended in kept)})


@read_once
def sound_alone(session: Path) -> bool:
    """Whether a recording was made as sound only: no camera was filming it, so no clip is its own whatever the time says."""
    try:
        about = json.loads(session.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(about, dict) and about.get("mode") in ("audio", "voiceover")


def during(parts: list[Path], lines: Path, offset: float) -> bool:
    """Whether a clip was being filmed at one of a recording's takes, by a camera whose clock is `offset` ahead."""
    try:
        ended = max(p.stat().st_mtime for p in parts) - offset
        said = lines.read_text(encoding="utf-8").splitlines()
    except OSError:
        return False
    began = ended - (whole_seconds(parts) or 1.0)
    for line in said:
        with contextlib.suppress(ValueError):
            at = json.loads(line).get("at")
            if isinstance(at, (int, float)) and began - NEAR <= at <= ended + NEAR:
                return True
    return False


_LENGTHS: dict[tuple[str, int, float], float | None] = {}


def clip_seconds(path: Path) -> float | None:
    """How long a clip runs, by its own header (None if that cannot be read). Remembered: cards are looked at often."""
    try:
        info = path.stat()
    except OSError:
        return None
    key = (str(path), info.st_size, info.st_mtime)
    if key not in _LENGTHS:
        from .conform.media import probe
        try:
            seconds: float | None = probe(path).seconds or None
        except Exception:                   # not a film the header reader knows: go without
            seconds = None
        if len(_LENGTHS) > 5000:
            _LENGTHS.clear()
        _LENGTHS[key] = seconds
    return _LENGTHS[key]


def whole_seconds(parts: list[Path]) -> float | None:
    """How long a recording runs, all its parts together (None if one does not say)."""
    lengths = [clip_seconds(p) for p in parts]
    return None if None in lengths else sum(n for n in lengths if n is not None)


def has_sound(path: Path) -> bool:
    """Whether a film has sound. One whose header cannot be read, or names no tracks, has the benefit of the doubt."""
    from .conform.media import probe
    try:
        return probe(path).channels > 0
    except Exception:
        return True


def fits(run: tuple[float | None, float], seconds: float | None) -> bool:
    """
    Whether a clip could be the one a run made, going by how long each
    is. A clip written at the right moment but far too short or long is
    some other clip: a camera's clock that is minutes out makes such
    coincidences. Short runs are let through (a camera pads a very
    short clip, and takes a moment to begin).
    """
    rolled, stopped = run
    if seconds is None or rolled is None:
        return True
    length = stopped - rolled
    return length < 10 or abs(seconds - length) <= max(3.0, 0.1 * length)


def own_name() -> str:
    """What this device's own camera is called: "iPad", "Phone"."""
    name = os.environ.get("GORILLAGEAR_DEVICE", "").strip() or "This device"
    return name.capitalize() if name.islower() else name


def webcams() -> dict[str, dict[str, str]]:
    """The webcams Multicam has filmed with on this computer, by the folder it keeps each one's films in: {id, name, folder}."""
    try:
        said = json.loads((shared_folder() / "webcams.json").read_text(encoding="utf-8"))["cameras"]
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    return {str(about["folder"]): {k: str(about.get(k) or "") for k in ("id", "name", "folder")}
            for about in (said.values() if isinstance(said, dict) else ()) if isinstance(about, dict) and about.get("folder")}


def borrowed_clips() -> list[dict[str, Any]]:
    """The clips of cameras of other devices that Multicam is bringing here (footlist.borrowed)."""
    try:
        said = json.loads((shared_folder() / "clips-coming.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return footlist.borrowed(said, time.time())


def of_this_clock(parts: list[Path], session: Path, lines: Path) -> bool:
    """
    Whether a clip filmed by this device's own camera, or a webcam of this computer, is a recording's: its times need no working out, as they are by the
    same clock. It is if it was running at one of the takes, or at any time while the cameras were rolling for them (it may
    have ended early: leaving the app stops the camera).
    """
    try:
        ended = max(p.stat().st_mtime for p in parts)
    except OSError:
        return False
    began = ended - (whole_seconds(parts) or 1.0)
    if any(began < stopped and rolled < ended for rolled, stopped in runs(session, lines)):
        return True
    with contextlib.suppress(OSError):
        for line in lines.read_text(encoding="utf-8").splitlines():
            with contextlib.suppress(ValueError):
                at = json.loads(line).get("at")
                if isinstance(at, (int, float)) and began - 2 <= at <= ended + 2:
                    return True
    return False


@read_once
def rolls(session: Path) -> list[tuple[float, float]]:
    """
    Every time a camera was rolled and stopped in a recording, as (rolled, stopped) by the Pi's clock. An interview's
    cameras are rolled by Studio, not from here: then only multicam says when, and which cameras it was sure of.
    """
    try:
        about = json.loads(session.read_text(encoding="utf-8"))
        events = about.get("events") or []
    except (OSError, ValueError, AttributeError):
        return []
    if about.get("mode") in ("audio", "voiceover"):
        return []
    if about.get("unlined") and not events:         # from before those were kept with it: the cameras roll with the run
        return [(float(m["started"]), float(m["started"]) + float(m["seconds"])) for m in about.get("masters") or []
                if isinstance(m, dict) and m.get("started") and m.get("seconds")]
    found: list[tuple[float, float]] = []
    began: dict[str, float] = {}
    whole: list[tuple[float, float]] = []
    since: float | None = None
    for event in events:
        if not isinstance(event, dict) or not isinstance(event.get("t"), (int, float)):
            continue
        camera, what = str(event.get("camera") or ""), event.get("event")
        if what in ("roll_sent", "recording"):
            began.setdefault(camera, float(event["t"]))
        elif what in ("stopped", "stop_sent") and camera in began:
            found.append((began.pop(camera), float(event["t"])))
        elif what == "recording_started" and event.get("confirmed"):
            since = float(event["t"])
        elif what == "recording_stopped" and since is not None:
            whole.append((since, float(event["t"])))
            since = None
    return found + [w for w in whole if not any(run[0] < w[1] and w[0] < run[1] for run in found)]


def clock_offset(stops: list[Any], written: list[float], lengths: list[float | None] | None = None, sure: bool = False) -> float | None:
    """
    How far a camera's clock is ahead of the Pi's, worked out from the
    card: a clip is written when its recording stops, so the right
    offset is the one at which the most stops have a clip written just
    then. Only offsets a clock would have are considered (a whole or
    half hour out for a time zone or summer time, give or take five
    minutes of drift). More than an hour or so takes two clips that
    agree: one of about the right length is found by chance among a day's
    recordings (22 Dec 2026: a clip shot at 15:15 went with a freestyle
    of 01:20), and so does one more than a minute off the hour, or anything
    when `sure` is asked for. None if nothing lines up, or two answers do equally well.
    stops: when each run stopped, or (rolled, stopped) so that a clip of
    the wrong length (given in `lengths`, beside `written`) has no say.
    """
    votes: dict[int, list[tuple[float, int, float]]] = {}       # (offset, clip, stop)
    for run in stops:
        run = run if isinstance(run, tuple) else (None, run)
        for n, at in enumerate(written):
            if lengths is not None and not fits(run, lengths[n]):
                continue
            d = at - run[1]
            if abs(d) <= 15 * 3600 and abs(d - round(d / 1800) * 1800) <= 300:
                votes.setdefault(round(d / 4), []).append((d, n, run[1]))

    def weight(key: int) -> int:
        # Clips and stops that agree. Every camera stops at once: that is one stop, however many there were
        near = [v for k in (key - 1, key, key + 1) for v in votes.get(k, ())]
        stopped = sorted(at for _d, _n, at in near)
        return min(len({n for _d, n, _at in near}), sum(1 for i, at in enumerate(stopped) if not i or at - stopped[i - 1] > NEAR))
    likely = [k for k in votes if weight(k) > 1 or
              (not sure and abs(k * 4) <= USUAL and abs(k * 4 - round(k * 4 / 1800) * 1800) <= ALONE)]
    if not likely:
        return None
    ranked = sorted(likely, key=lambda k: (-weight(k), abs(k)))
    best = ranked[0]
    if any(weight(k) == weight(best) and abs(k - best) > 2 for k in ranked[1:]):
        return None                         # as likely one as another: not known
    near = [d for k in (best - 1, best, best + 1) for d, _n, _at in votes.get(k, ())]
    return sum(near) / len(near)


def with_its_own(clip: Path, sub: Path, copies: dict[Path, list[Path]], proxies: bool) -> list[tuple[Path, str]]:
    """A clip on a card with its sidecar and its proxy, each with the folder to put it in."""
    found = [(clip, "")]
    sidecar = clip.with_name(clip.stem + "M01.XML")
    if sidecar.is_file():
        found.append((sidecar, ""))
    if proxies and sub.is_dir():
        found.extend((p, "Proxy") for p in sorted(sub.iterdir()) if p.is_file() and p.stem != clip.stem and cameras.root(p.name) == clip.stem)
    if proxies:
        found.extend((p, "Proxy") for p in copies.get(clip, ()))
    return found


def all_on(card: Path, proxies: bool = True) -> list[list[tuple[Path, str]]]:
    """Every clip on a card with what belongs to it, a list for each (a proxy with no clip stands for its own)."""
    clips, copies, alone = sorted_out(card)
    sub = card.parent / "SUB"
    if sub.is_dir():
        masters = {clip.stem for clip in clips}
        alone += [p for p in sorted(sub.iterdir()) if p.suffix.lower() in VIDEO and cameras.root(p.name) not in masters]
    return [with_its_own(clip, sub, copies, proxies) for clip in clips] + [[(p, "")] for p in alone if proxies]


def choose(card: Path, shot: tuple[float, float], proxies: bool = True,
           stops: list[Any] | None = None, offset: float | None = None) -> list[tuple[Path, str]]:
    """
    The files on a card that belong to a recording, as (file, folder to
    put it in): each clip with its sidecar and its proxy. With the
    camera's clock offset known and the times its runs stopped, exactly
    the clips written at those stops; otherwise every clip written
    while it was shot, give or take a clock that is out.
    """
    found: list[tuple[Path, str]] = []
    clips, copies, alone = sorted_out(card)
    sub = card.parent / "SUB"
    ran = [run if isinstance(run, tuple) else (None, run) for run in stops or []]

    def its(parts: list[Path]) -> bool:
        """Whether a clip is this recording's, with the rest of its parts if the camera cut it up: it is the last that ends at a stop."""
        try:
            written = max(p.stat().st_mtime for p in parts)
        except OSError:
            return False
        if offset is not None and stops:
            return any(abs(written - offset - run[1]) <= NEAR and fits(run, whole_seconds(parts)) for run in ran)
        return shot[0] - SLACK <= written <= shot[1] + SLACK + 3600
    for clip in [clip for parts in recordings(clips, clip_seconds) if its(parts) for clip in parts]:
        found += with_its_own(clip, sub, copies, proxies)
    if proxies and sub.is_dir():
        # A proxy with no clip (a camera sending only its proxies over Wi-Fi): it stands
        # for the clip until that comes, and is chosen by its own time
        masters = {clip.stem for clip in clips}
        alone += [p for p in sorted(sub.iterdir()) if p.suffix.lower() in VIDEO and cameras.root(p.name) not in masters]
    if proxies:
        # The edit is synced by sound: a small copy with none cannot stand for its clip
        found.extend((p, "") for p in alone if its([p]) and has_sound(p))
    return found


def _copy_block(source: Any, target: Any, digest: Any) -> int:
    block = source.read(BLOCK)
    if block:
        target.write(block)
        digest.update(block)
    return len(block)


def _read_block(source: Any, digest: Any) -> int:
    block = source.read(BLOCK)
    digest.update(block)
    return len(block)


async def linked(source: Path, target: Path, between: Callable[[int], Awaitable[None]]) -> str:
    """
    copy_checked for a file that is on this drive already, and is to be filed and not kept twice: read through once for its
    checksum, then given its new place beside its old one, with nothing copied. A long film would not fit twice on a phone.
    Android gives a file no second place: there it leaves the old one at once. Raises OSError if it is on another drive.
    """
    digest = _hasher()
    with open(source, "rb") as src:
        while n := await asyncio.to_thread(_read_block, src, digest):
            await between(2 * n)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        await asyncio.to_thread(os.link, source, target)
    except OSError as e:
        if target.exists():
            raise
        logger.debug("No link to %s (%s): it is moved", source.name, e)
        await asyncio.to_thread(os.rename, source, target)
    return str(digest.hexdigest())


def _forget(fd: int) -> None:
    """
    Tell Linux to drop what it holds in memory of a file just written, so
    that reading it back reads the drive and not the memory. Without this
    the check after a copy can pass on a copy the drive never took. Linux
    only; elsewhere, and if it is refused, the read back goes ahead as before.
    """
    advise = getattr(os, "posix_fadvise", None)
    if advise is not None:
        with contextlib.suppress(OSError):
            advise(fd, 0, 0, getattr(os, "POSIX_FADV_DONTNEED", 4))


async def copy_checked(source: Path, target: Path, between: Callable[[int], Awaitable[None]]) -> str:
    """
    Copy a file and read the copy back: returns its checksum, or raises
    OSError if the copy is not the same. `between` is awaited after
    every block with its size, on the way in and again on the way back
    (progress, and the place to wait while the prompter runs). The file keeps its time: clips are found by it.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".part")
    wrote, read = _hasher(), _hasher()
    try:
        with open(source, "rb") as src, open(partial, "wb") as dst:
            while True:
                n = await asyncio.to_thread(_copy_block, src, dst, wrote)
                if not n:
                    break
                await between(n)
            dst.flush()
            await asyncio.to_thread(os.fsync, dst.fileno())
            _forget(dst.fileno())       # after the sync: only pages already on the drive can be dropped
        with open(partial, "rb") as back:
            while True:
                n = await asyncio.to_thread(_read_block, back, read)
                if not n:
                    break
                await between(n)
        if wrote.hexdigest() != read.hexdigest() or partial.stat().st_size != source.stat().st_size:
            raise OSError(f"{source.name} did not copy faithfully: try again")
        stat = source.stat()
        os.utime(partial, (stat.st_atime, stat.st_mtime))
        partial.replace(target)
    finally:
        with contextlib.suppress(OSError):
            partial.unlink(missing_ok=True)
    return str(wrote.hexdigest())


LSBLK = "NAME,PATH,PKNAME,FSTYPE,LABEL,MOUNTPOINT,TRAN,SIZE,MODEL,UUID"


def usb_filesystems(listing: str, kinds: tuple[str, ...]) -> list[dict[str, Any]]:
    """
    The filesystems on USB drives in lsblk's JSON (columns LSBLK), each
    as {dev, kind, label, mount, size, model}. Whether a partition is
    on USB, and the drive's model, are its parent's to say.
    """
    try:
        nodes: list[dict[str, Any]] = []

        def flat(items: list[dict[str, Any]], parent: str | None) -> None:
            for node in items:
                nodes.append({**node, "pkname": node.get("pkname") or parent})
                flat(node.get("children") or [], node.get("name"))
        flat(json.loads(listing).get("blockdevices") or [], None)
    except (ValueError, AttributeError):
        return []
    by_name = {node.get("name"): node for node in nodes}
    found = []
    for node in nodes:
        if node.get("fstype") not in kinds:
            continue
        up, usb, model, seen = node, False, "", 0
        while up is not None and seen < 8:
            usb = usb or up.get("tran") == "usb"
            model = model or str(up.get("model") or "").strip()
            up, seen = by_name.get(up.get("pkname")), seen + 1
        if usb:
            found.append({"dev": node["path"], "kind": node["fstype"], "label": node.get("label") or "",
                          "mount": node.get("mountpoint") or "", "size": int(node.get("size") or 0), "model": model,
                          **({"uuid": str(node["uuid"])} if node.get("uuid") else {})})
    return found


class Volumes:
    """The drives plugged into the Pi, by lsblk and udisks (nothing, on a machine without them)."""

    KINDS = ("exfat", "vfat", "ntfs", "ext4")

    async def _run(self, *command: str) -> tuple[int, str]:
        try:
            process = await asyncio.create_subprocess_exec(
                *command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        except (OSError, NotImplementedError):
            return 127, ""
        out, _ = await process.communicate()
        return process.returncode or 0, out.decode("utf-8", "replace").strip()

    async def list(self) -> list[dict[str, Any]]:
        """Each filesystem on a plugged-in (USB) drive: {dev, kind, label, mount, size, model}."""
        code, out = await self._run("lsblk", "-J", "-b", "-o", LSBLK)
        return usb_filesystems(out, self.KINDS) if not code else []

    async def mount(self, dev: str, readonly: bool) -> str:
        """Mount a filesystem; returns where. Raises OSError with the reason."""
        command = ["udisksctl", "mount", "--no-user-interaction", "-b", dev]
        if readonly:
            command += ["-o", "ro"]
        code, out = await self._run(*command)
        if code or " at " not in out:
            raise OSError(out or "udisksctl is not there")
        return out.split(" at ", 1)[1].strip().rstrip(".")

    async def unmount(self, dev: str) -> None:
        code, out = await self._run("udisksctl", "unmount", "--no-user-interaction", "-b", dev)
        if code:
            raise OSError(out or "udisksctl is not there")


NO_CARD = "Plug in the camera (USB, Mass Storage) or its card"
ABSENT = "aren't in yet. Keep every card as it is until they are"


class CalledOff(Exception):
    """The person stopped this clip while it was being copied."""


class Footage:
    """
    Watches for a camera or card, and is the ingest stage of the job
    queue.

    Args:
        pipeline: the job queue (this registers itself as its ingest worker)
        folder: where recordings are kept
        home: gives the folder a recording's clips are in, by its stamp, and makes it if asked to (shootfolder.Shoots.clips).
            Without one they go in footage_<stamp>/ beside the recordings, as they did before there were shoot folders
        changed: called (and awaited) when what it shows has changed
    """

    def __init__(self, pipeline: Pipeline, folder: Path | str, changed: Callable[[], Awaitable[None]] | None = None,
                 volumes: Any = None, refresh: Callable[[], Any] | None = None, inbox: Any = None,
                 home: Callable[[str, bool], Path] | None = None) -> None:
        self.home = home
        self.pipeline, self.folder, self.changed = pipeline, Path(folder), changed
        self.refresh = refresh          # brings the queue's jobs up to date with the recordings there are
        self.volumes = volumes or plugged.volumes() or Volumes()
        self.inbox = inbox              # what the camera sends over Wi-Fi (ftpin.Inbox), if that can be had
        own = os.environ.get("GORILLAGEAR_OWN_CLIPS", "").strip()
        self.own = Path(own) if own else None           # where the app puts what this phone's or tablet's own camera filmed, laid out as a card
        self.own_camera: Callable[[], str] = lambda: ""         # that camera's id in multicam
        self.settings = self._defaults()
        self.since = 0.0                # when work was last set to go by itself: a shoot begun before then waits for the person (0: none does)
        self._began: dict[str, tuple[Any, float]] = {}
        pipeline.old = self.old
        self.cards: dict[str, dict[str, Any]] = {}      # dev -> {dev, mount, name, clips, ours, state}
        self.others: set[str] = set()                   # plugged-in drives that are not cards: left alone
        self.unmatched: list[dict[str, Any]] = []       # clips that belong to no recording as far as can be told
        self._strays: dict[str, tuple[Any, list[dict[str, Any]], list[dict[str, Any]], list[tuple[Path, float, int, str]]]] = {}
        self.older: list[dict[str, Any]] = []           # clips on the cards that are in no session, by when they were shot, to copy if asked
        self._older: dict[str, tuple[Any, dict[str, Any], list[Path]]] = {}
        self.waiting: list[dict[str, Any]] = []         # clips on the cards that are some recording's and not here yet
        self.copying: dict[str, Any] | None = None      # the recording being copied and how far each clip of it is
        self._receiving: dict[str, tuple[int, float, float]] = {}       # what is coming over Wi-Fi: (bytes, when, speed)
        self.receiving: list[dict[str, Any]] = []
        self.moved_on: Callable[[], Awaitable[None]] | None = None      # called about once a second while copying
        self._said = 0.0
        self.problem = ""
        self.filed: Callable[[str], None] | None = None                 # called (on a thread) once a recording's clips are in
        self.sound_only: Callable[[str], bool] = lambda stamp: False    # a recording made with no cameras, by its stamp
        self.tests: Any = None          # the camera tests (cameratest.Tests): their clips are no recording's
        self._test_clips: dict[str, tuple[Any, set[Path]]] = {}
        self.took_a_test = False
        self._loose: dict[str, float] = {}      # clips that match no session -> since when
        self._loose_file = self.folder / "loose_clips.json"         # those given a shoot of their own before: never twice, even if it was deleted
        # The clips the person doesn't want, by what is in them: left on the card, and not kept if a camera sends them again.
        # {id: {"name", "camera", "at"}}. "start:..." is one stopped on its way over Wi-Fi, known by how it begins
        self._refused_file = self.folder / "refused_clips.json"
        self.refused: dict[str, dict[str, Any]] = {}
        with contextlib.suppress(OSError, ValueError):
            was = json.loads(self._refused_file.read_text(encoding="utf-8"))
            if isinstance(was, dict):
                self.refused = {k: v for k, v in was.items() if isinstance(v, dict)}
        self.binned: Callable[[], set[str]] = set       # those of them that are in the recycle bin, and listed there
        self.moved_out: Callable[[], set[str]] = set    # and of these, those whose files were moved to the bin
        self.left_out: list[dict[str, Any]] = []        # those of them on a card that is in now
        self._tell_the_inbox()
        self.every = 3.0
        self._clocks: dict[tuple[Path, bool], float | None] | None = None      # each card's clock, during one look (_one_look)
        self._task: asyncio.Future[None] | None = None
        pipeline.register("ingest", self.work)

    @staticmethod
    def _defaults() -> dict[str, Any]:
        # On somebody's own computer any camera's card may be put in, for anything: what matches no session is copied when
        # they ask (`older`), not by itself
        return {**DEFAULTS, "loose": not on_computer()}

    def configure(self, settings: dict[str, Any] | None) -> None:
        self.settings = {**self._defaults(), **{k: bool(v) for k, v in (settings or {}).items() if k in DEFAULTS}}
        since = (settings or {}).get("since")
        self.since = float(since) if isinstance(since, (int, float)) and not isinstance(since, bool) else 0.0
        (self.pipeline.auto.add if self.settings["edit"] else self.pipeline.auto.discard)("conform")
        for name, by_itself in (("ingest", self.settings["auto"]), ("conform", self.settings["edit"])):
            (self.pipeline.manual.discard if by_itself else self.pipeline.manual.add)(name)
        if self.inbox is not None:
            if self.settings["ftp"]:
                self.inbox.start()
            else:
                self.inbox.stop()
                self._forget_the_inbox()

    def _forget_the_inbox(self, but: set[str] | None = None) -> None:
        for dev in [d for d, card in self.cards.items() if card.get("inbox") and not card.get("own") and d not in (but or set())]:
            del self.cards[dev]

    def state(self) -> dict[str, Any]:
        return {**self.settings, "problem": self.problem, "check": CHECK, "unmatched": self.unmatched, "older": self.older, "list": self.coming(),
                "wifi": self.inbox.state() if self.inbox is not None else None,
                "cards": [{k: v for k, v in card.items() if k not in ("ours", "account", "uuid", "maker")} for card in self.cards.values()]}

    def coming(self) -> dict[str, Any]:
        """Every clip coming in and come in, for the screens (footlist.py)."""
        cut_off = [n for _i, _a, tray in self.inbox.trays() for n in tray.incomplete()] if self.inbox is not None and self.settings["ftp"] and \
            self.inbox.running else []
        shown = {s: j for s, j in self.pipeline.jobs.items() if not self.pipeline.hidden(s)}      # not those in the bin or the Archive
        return footlist.build(shown, self.copying, self.waiting, self.unmatched, self.receiving, sorted(set(cut_off)),
                              any(not c.get("inbox") for c in self.cards.values()), self.pipeline.busy(),
                              others=sum(row["clips"] for row in self.older), left=self.left(), borrowing=borrowed_clips())

    def _look_at_whats_arriving(self) -> None:
        """How much of each file coming over Wi-Fi is here, and how fast it comes."""
        self._hear_of_the_stopped()
        now, rows, seen = time.monotonic(), [], {}
        if self.inbox is not None and self.settings["ftp"] and self.inbox.running:
            for _ident, about, tray in self.inbox.trays():
                for path, name, size in tray.receiving():
                    was = self._receiving.get(path)
                    speed = (size - was[0]) / (now - was[1]) if was and now - was[1] > 0.5 else was[2] if was else 0.0
                    seen[path] = (size, now, max(0.0, speed))
                    rows.append({"name": name, "camera": about.get("name") or "Over Wi-Fi", "size": None, "got": size,
                                 "account": _ident, "coming": Path(path).relative_to(tray.incoming).as_posix(),
                                 "speed": round(speed) if speed > 0 else None})
        self._receiving, self.receiving = seen, rows

    def _look_in_the_inbox(self) -> None:
        """What has come over Wi-Fi is a card like any other, for as long as receiving is on."""
        inbox = self.inbox
        if inbox is None or not self.settings["ftp"] or not inbox.running:
            self._forget_the_inbox()
            return
        found = inbox.cards()
        if self.tests is not None and self.tests.tests:
            for _key, where, ident, about, _clips in found:
                self._take_the_tests(where, about.get("multicam", "") if ident else "")
            found = inbox.cards()
        self._forget_the_inbox({INBOX + key for key, *_ in found})
        for key, where, ident, about, clips in found:
            card = self.cards.setdefault(INBOX + key, {
                "dev": INBOX + key, "mount": str(where), "name": f"{about['name']}, over Wi-Fi" if ident else "Over Wi-Fi",
                "ours": False, "state": "found", "inbox": True, "clips": 0, "account": ident})
            card["clips"] = clips

    def _look_at_our_own(self) -> None:
        """What this device's own camera filmed is a card like any other too, but for going from there once it is filed."""
        clips = card_at(self.own) if self.own is not None and self.own.is_dir() else None
        if clips is None:
            self.cards.pop(OWN, None)
            return
        card = self.cards.setdefault(OWN, {"dev": OWN, "mount": str(self.own), "name": own_name(),
                                           "ours": False, "state": "found", "inbox": True, "own": True, "clips": 0})
        card["clips"] = len(sorted_out(clips)[0])

    def _look_at_the_webcams(self) -> None:
        """What Multicam filmed with this computer's webcams, each in a folder of its own: they go from there once filed as well."""
        there = {WEBCAM + folder: about for folder, about in webcams().items() if Path(folder).is_dir()}
        for dev in [d for d in self.cards if d.startswith(WEBCAM) and d not in there]:
            del self.cards[dev]
        for dev, about in there.items():
            clips = len(sorted_out(Path(about["folder"]))[0])
            if not clips and self.cards.get(dev, {}).get("state") != "copying":
                self.cards.pop(dev, None)
                continue
            card = self.cards.setdefault(dev, {"dev": dev, "mount": about["folder"], "ours": False, "state": "found",
                                               "inbox": True, "own": True, "plain": True})
            card.update(name=about["name"] or "Webcam", multicam=about["id"], clips=clips)

    @staticmethod
    def _clips_on(card: dict[str, Any]) -> Path | None:
        """The folder a card's clips are in, or None if it can't be read as one. A webcam's is the folder itself."""
        if card.get("plain"):
            folder = Path(card["mount"])
            return folder if folder.is_dir() else None
        return card_at(card["mount"])

    def _take_the_tests(self, where: Path, camera: str) -> None:
        """A camera test's clip that came over Wi-Fi goes to the test, before anything looks for the recording it is from."""
        folder = card_at(str(where))
        for files in all_on(folder, True) if folder is not None else []:
            test = self.tests.is_test(files[0][0], arrived=True)
            if test is not None:
                try:
                    self.tests.take(test, [path for path, _sub in files], camera)
                    self.took_a_test = True
                except OSError as e:        # it stays where it is, still known for a test's
                    logger.warning("Couldn't put a test clip away: %s", e)

    def _tests_on(self, card: dict[str, Any], folder: Path) -> set[Path]:
        """The files on a card that a camera test made: left alone, and never a recording's."""
        if self.tests is None or not self.tests.tests:
            return set()
        every = all_on(folder, True)
        try:
            known = (self.tests.version, len(self.pipeline.jobs), tuple((str(f[0][0]), f[0][0].stat().st_mtime) for f in every))
        except OSError:
            known = None
        dev = str(card.get("dev") or card["mount"])
        if known is None or self._test_clips.get(dev, (None,))[0] != known:
            offset = self.offset(folder)
            self._test_clips[dev] = (known, {path for f in every if self.tests.is_test(f[0][0], offset) for path, _sub in f})
        return self._test_clips[dev][1]

    def old(self, job: dict[str, Any]) -> bool:
        """
        Whether a shoot was begun before work was set to go by itself: nothing is copied, made or sent of it then unless
        the person asks. An old card put in for something else must not send last year's work to anyone.
        """
        if not self.since:
            return False
        stamp, span = str(job["stamp"]), job["facts"].get("loose")
        if span:
            return float(span[1]) < self.since          # clips filmed without the prompter
        lines = self.folder / f"lines_{stamp}.jsonl"
        try:
            seen = lines.stat().st_mtime_ns, lines.stat().st_size
        except OSError:
            seen = None
        if stamp not in self._began or self._began[stamp][0] != seen:
            shot = window(lines) if seen is not None else None
            try:
                began = shot[0] + 60 if shot is not None else datetime.strptime(stamp, "%Y-%m-%d_%H-%M-%S").timestamp()
            except ValueError:
                began = 0.0
            self._began[stamp] = (seen, began)
        return self._began[stamp][1] < self.since

    def target(self, stamp: str, wanted: bool = False) -> Path:
        """The folder a recording's clips are in. `wanted`: clips are about to go there."""
        return self.home(stamp, wanted) if self.home is not None else self.folder / f"footage_{stamp}"

    # ------------------------------------------------------------ the cards

    async def scan(self) -> bool:
        """Look at what is plugged in: mount a new card (read-only) and queue its clips. True if anything changed."""
        if not self.settings["card"] and not self.settings["ftp"] and self.own is None and not webcams() and not borrowed_clips():
            return False
        if self.tests is not None and self.tests.busy:
            return False                # until the camera test is over, its clips can't be told from a recording's
        before = json.dumps(self.state(), sort_keys=True)
        self._forget_the_stopped()
        self._look_in_the_inbox()
        self._look_at_our_own()
        self._look_at_the_webcams()
        self._look_at_whats_arriving()
        listed = {v["dev"]: v for v in await self.volumes.list()} if self.settings["card"] else {}
        for dev in [d for d, card in self.cards.items() if d not in listed and not card.get("inbox")]:
            del self.cards[dev]                         # unplugged
        self.others &= set(listed)
        for dev, volume in listed.items():
            if dev in self.cards or dev in self.others:
                continue
            mount, ours = volume["mount"], False
            if not mount:
                try:
                    mount, ours = await self.volumes.mount(dev, True), True
                    self.problem = ""
                except OSError as e:
                    why = str(e).strip().splitlines()[-1] if str(e).strip() else "no reason given"
                    if "NotAuthorized" in why:
                        why = "the prompter is not allowed to open drives yet (a one-off set-up step: see pi/README.txt)"
                    self.problem = f"Couldn't open {volume['label'] or volume['model'] or dev}: {why}"
                    self.others.add(dev)
                    continue
            clips = card_at(mount)
            if clips is None:
                # Not a camera card: a drive to keep things on. Mounted to look, it is mounted again to write to
                self.others.add(dev)
                if ours:
                    with contextlib.suppress(OSError):
                        await self.volumes.unmount(dev)
                        await self.volumes.mount(dev, False)
                continue
            name = volume["label"] or volume["model"] or "Card"
            self.cards[dev] = {"dev": dev, "mount": mount, "name": name, "ours": ours, "state": "found", "uuid": volume.get("uuid", ""),
                               "clips": len(sorted_out(clips)[0]), "maker": maker(clips)}
        if self.settings["auto"]:
            # Every look, not only when a card is first seen: a recording made (or a
            # clip finished) since then is picked up too
            for dev, card in self.cards.items():
                if card["state"] in ("found", "safe"):
                    self.queue(dev)
        else:
            if self.refresh is not None:
                self.refresh()
            if any(self._cut_off(job) for job in self.pipeline.jobs.values()):
                for dev, card in self.cards.items():
                    if card["state"] in ("found", "safe"):
                        self.queue(dev, True)           # a copy they asked for, and the card had gone
        self._look_for_strays()
        self._shoot_of_their_own()
        if json.dumps(self.state(), sort_keys=True) == before and not self.took_a_test:
            return False
        self.took_a_test = False
        if self.changed is not None:
            await self.changed()
        return True

    def wanted(self, stamp: str, card: dict[str, Any]) -> list[tuple[Path, str]]:
        """The files on a card for a recording that are not on the prompter yet."""
        facts = self.pipeline.jobs.get(stamp, {}).get("facts", {})
        if facts.get("cleared"):
            return []                   # they were here, and are on Google Drive: a card put in again brings nothing back
        have, unread = facts.get("footage") or {}, facts.get("unread") or {}
        return [(path, sub) for path, sub in self.chosen(stamp, card)
                if (not unread or self._told_apart(path) not in unread) and self.here(stamp, path, have) is None]

    @staticmethod
    def _told_apart(path: Path) -> str:
        """What a file that could not be read is remembered by: its name and size (nothing in it can be relied on)."""
        try:
            return f"{path.name} {path.stat().st_size}"
        except OSError:
            return path.name

    def try_again(self, stamp: str) -> None:
        """The person asks for the copy again: what could not be read is tried again too."""
        if stamp in self.pipeline.jobs:
            self.pipeline.jobs[stamp]["facts"].pop("unread", None)

    # ------------------------------------------------- the clips not wanted

    def _keep_refused(self) -> None:
        latest = sorted(self.refused.items(), key=lambda r: r[1].get("at") or 0)[-5000:]
        self.refused = dict(latest)
        self._tell_the_inbox()
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            write_safely(self._refused_file, json.dumps(self.refused, ensure_ascii=False))
        except OSError as e:
            logger.warning("Couldn't note the clips that aren't wanted: %s", e)

    def _tell_the_inbox(self) -> None:
        if self.inbox is not None:
            starts = {(int(size), print_): about for k, about in self.refused.items() if k.startswith("start:") for size, print_ in [k[6:].split(":")]}
            self.inbox.unwanted = {start for start, about in starts.items() if not about.get("let")}
            self.inbox.awaited = {start for start, about in starts.items() if about.get("let")}

    def _hear_of_the_stopped(self) -> None:
        """What the inbox has seen of the clips that were stopped: sent again and not kept, or here after all."""
        if self.inbox is None or not (self.inbox.turned_away or self.inbox.arrived):
            return
        again, self.inbox.turned_away = self.inbox.turned_away, {}
        for (size, print_), at in again.items():
            if about := self.refused.get(f"start:{size}:{print_}"):
                about["again"] = round(at)
        here, self.inbox.arrived = self.inbox.arrived, set()
        for size, print_ in here:
            self.refused.pop(f"start:{size}:{print_}", None)
        self._keep_refused()

    def let_in(self, ident: str) -> None:
        """A clip that was left out is wanted after all. One stopped over Wi-Fi isn't here, and is listed until it is."""
        about = self.refused.get(ident)
        if about is not None and ident.startswith("start:"):
            about.pop("again", None)
            about.update(let=True, at=round(time.time()))
            self._keep_refused()
        else:
            self.allow([ident])

    def _forget_the_stopped(self) -> None:
        """One stopped on its way is known only by how it begins: after some days it may come again."""
        old = [k for k, about in self.refused.items() if k.startswith("start:") and time.time() - (about.get("at") or 0) > FORGET]
        for k in old:
            del self.refused[k]
        if old:
            self._keep_refused()

    def refuse(self, clips: dict[str, dict[str, Any]]) -> None:
        """These clips ({id: {"name", "camera"}}) are not copied from any card, whatever recording they would be of."""
        clips = {k: about for k, about in clips.items() if k}
        if clips:
            self.refused.update({k: {**about, "at": round(time.time())} for k, about in clips.items()})
            self._keep_refused()

    def allow(self, idents: list[str]) -> None:
        """They are wanted after all."""
        gone = [self.refused.pop(i, None) for i in idents]         # all of them, before any is asked about
        if any(gone):
            self._keep_refused()

    def _refused_on(self, folder: Path) -> list[list[tuple[Path, str]]]:
        """The clips on a card that the person doesn't want, each with its proxy and sidecar."""
        if not self.refused:
            return []
        sizes = {k.split(":")[0] for k in self.refused}
        found = []
        for files in all_on(folder, True):
            with contextlib.suppress(OSError):
                if str(files[0][0].stat().st_size) in sizes and cameras.fingerprint(files[0][0]) in self.refused:
                    found.append(files)
        return found

    def left(self) -> list[dict[str, Any]]:
        """The clips that aren't here and could be: stopped on their way over Wi-Fi, or left on a card that is in."""
        binned = self.binned()
        return [{"id": k, "name": about.get("name") or "A clip", "wifi": True, "let": bool(about.get("let")), "again": about.get("again")}
                for k, about in self.refused.items() if k.startswith("start:")] + [row for row in self.left_out if row["id"] not in binned and row["id"] in self.refused]

    def files_of(self, ident: str) -> tuple[dict[str, Any] | None, list[Path]]:
        """Where a clip lies now, by what is in it: (its card, the clip and its proxy and sidecar)."""
        for card in list(self.cards.values()):
            folder = self._clips_on(card)
            for files in all_on(folder, True) if folder is not None and ident else []:
                with contextlib.suppress(OSError):
                    if str(files[0][0].stat().st_size) == ident.split(":")[0] and cameras.fingerprint(files[0][0]) == ident:
                        return card, [path for path, _sub in files]
        return None, []

    def leave(self, ident: str) -> tuple[str, dict[str, Any]]:
        """
        Don't copy a clip, and stop if it is being copied: the others go on. Returns (why not, what it is: {"id", "name",
        "camera", "ours": whether it lies with us and not on a card, "files", "bytes"}).
        """
        line = next((c for c in (self.copying or {"clips": []})["clips"] if c.get("id") == ident), None)
        if line is not None and line.get("key"):
            return "It is nearly all in: delete it once it says Copied and safe", {}
        card, files = self.files_of(ident)
        if card is None or not files:
            return "That clip is not there any more", {}
        about = {"id": ident, "name": files[0].name, "camera": cameras.body(files[0])[0] or card["name"], "ours": bool(card.get("inbox")),
                 "files": [str(p) for p in files], "bytes": sum(p.stat().st_size for p in files)}
        self.refuse({ident: {"name": about["name"], "camera": about["camera"]}})
        if line is not None:
            line["stopped"] = True
        self._look_for_strays()
        due = {row["stamp"] for row in self.waiting}
        for stamp, job in self.pipeline.jobs.items():
            stage = job["stages"]["ingest"]
            if stage["state"] == "failed" and ident not in due and stamp not in due:      # what had failed is not wanted
                have = job["facts"].get("footage") or {}
                stage.update(state="done" if have else "waiting", asked=False, progress=1.0 if have else None,
                             message=self._summary(stamp, have) if have else "")
        self.pipeline.save()
        return "", about

    def stop_coming(self, account: str, file: str) -> str:
        """Stop a clip on its way over Wi-Fi. Returns "" or why not. The camera isn't told: it would only begin again."""
        tray = next((tray for k, _about, tray in self.inbox.trays() if k == account), None) if self.inbox is not None else None
        row = next((r for r in self.receiving if r.get("account") == account and r.get("coming") == file), None)
        if tray is None or row is None:
            return "That clip is not on its way any more"
        path = tray.incoming / file
        start = ftpin.beginning(path)
        if not start:
            return "Too little of it has come to know it by: try again in a moment"
        tray.throw_away(path)               # first, or this sending of it could be taken for another
        self.refuse({f"start:{start}": {"name": row["name"], "camera": row["camera"]}})
        self._look_at_whats_arriving()
        return ""

    def clear_cut_off(self, name: str) -> str:
        """Take a clip that was cut off on its way over Wi-Fi off the list. The camera may still send it again."""
        found = [tray.forget(name) for _k, _about, tray in self.inbox.trays()] if self.inbox is not None else []
        return "" if any(found) else "That clip is not there any more"

    def _group(self, stamp: str, key: str) -> list[str]:
        """A clip of a recording, with its proxy and sidecar: their keys."""
        have = self.pipeline.jobs[stamp]["facts"].get("footage") or {}
        room, clip = have[key].get("in", ""), cameras.root(Path(key).name)
        return [k for k, about in have.items() if about.get("in", "") == room and cameras.root(Path(k).name) == clip]

    def idents(self, stamp: str) -> dict[str, dict[str, Any]]:
        """Every clip a recording has or was given by hand, as refuse() takes them."""
        facts = (self.pipeline.jobs.get(stamp) or {}).get("facts") or {}
        found = {i: {"name": "", "camera": ""} for i in facts.get("picked") or ()}
        for key, about in (facts.get("footage") or {}).items():
            if not about.get("proxy") and Path(key).suffix.lower() in CLIPS:
                path = self.target(stamp) / about.get("in", "") / (about.get("folder") or "") / Path(key).name
                found[cameras.fingerprint(path)] = {"name": path.name, "camera": about.get("in") or ""}
        found.pop("", None)
        return found

    def alone(self, stamp: str, ident: str = "", key: str = "") -> bool:
        """Whether a recording was made for this one clip, and is nothing without it: no sound, no reads and no other clip."""
        try:
            about = json.loads((self.folder / f"session_{stamp}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        facts = (self.pipeline.jobs.get(stamp) or {}).get("facts") or {}
        if not isinstance(about, dict) or not about.get("unlined") or about.get("masters") or facts.get("cleared"):
            return False
        have = facts.get("footage") or {}
        group = set(self._group(stamp, key)) if key in have else set()
        # One that was moved here is known by its proxy too
        its = {ident} | {cameras.fingerprint(self.target(stamp) / have[k].get("in", "") / (have[k].get("folder") or "") / Path(k).name)
                         for k in group if Path(k).suffix.lower() != ".xml"}
        return set(have) <= group and set(facts.get("picked") or ()) <= its

    def take_out(self, stamp: str, key: str, to: Path) -> tuple[str, dict[str, Any]]:
        """
        A clip out of its recording and into a folder of the recycle bin, with its proxy and sidecar: moved, as move() does.
        Returns (why not, what put_in() needs to put it back).
        """
        job = self.pipeline.jobs.get(stamp)
        if job is None:
            return "That session is gone", {}
        if job["facts"].get("cleared"):
            return CLEARED, {}
        if self.pipeline.at_work(stamp):
            return "Something is being done for that session: try again when it is finished", {}
        have = job["facts"].get("footage") or {}
        if key not in have:
            return "That clip is not there any more", {}
        group, source, room = self._group(stamp, key), self.target(stamp), have[key].get("in", "")
        places = {k: (source / room / (have[k].get("folder") or "") / Path(k).name, to / (have[k].get("folder") or "") / Path(k).name) for k in group}
        there = [k for k in group if places[k][0].is_file()]
        idents = sorted({cameras.fingerprint(places[k][0]) for k in there if Path(k).suffix.lower() != ".xml"} - {""})
        kept = {"stamp": stamp, "name": Path(key).name, "camera": room or have[key].get("from") or "Camera", "ids": idents, "room": room,
                "note": cameras.notes(source).get(room), "bytes": sum(have[k]["size"] for k in there), "clips": [[Path(k).name, have[k]] for k in there]}
        if why := self._shift([places[k] for k in there]):
            return why, {}
        for k in group:
            have.pop(k)
        for d in (source / room / cameras.PROXY, source / room):
            with contextlib.suppress(OSError):
                if d != source:
                    d.rmdir()                           # only if nothing is left in it
        facts = job["facts"]
        facts["not_here"] = sorted({*(facts.get("not_here") or ()), *idents})
        facts["picked"] = [i for i in facts.get("picked") or () if i not in idents]
        self.refuse({i: {"name": kept["name"], "camera": kept["camera"]} for i in idents})
        self._footage_is_now(stamp, "Its clip was deleted")
        return "", kept

    def put_in(self, kept: dict[str, Any], source: Path) -> str:
        """A clip back in the recording it was deleted from. Returns "" or why not."""
        stamp = kept["stamp"]
        job = self.pipeline.jobs.get(stamp)
        if job is None:
            return "The session it was in is gone"
        if job["facts"].get("cleared"):
            return CLEARED
        if self.pipeline.at_work(stamp):
            return "Something is being done for its session: try again when it is finished"
        try:
            target = self.target(stamp, True)
        except OSError as e:
            return f"Couldn't make a folder for it: {e.strerror or e}"
        room, note = kept["room"], kept.get("note")
        folder, n = room, 2
        while any((target / folder / (about.get("folder") or "") / name).exists() for name, about in kept["clips"]) or (
                note and cameras.notes(target).get(folder, note).get("id") != note.get("id")):
            folder, n = f"{room or 'Camera'} {n}", n + 1
        if why := self._shift([(source / (about.get("folder") or "") / name, target / folder / (about.get("folder") or "") / name) for name, about in kept["clips"]]):
            return why
        if note:
            cameras.note(target, folder, note)
        facts = job["facts"]
        for name, about in kept["clips"]:
            facts.setdefault("footage", {})[f"{folder}/{name}" if folder else name] = {**about, "in": folder}
        facts["picked"] = sorted({*(facts.get("picked") or ()), *kept["ids"]})
        facts["not_here"] = [i for i in facts.get("not_here") or () if i not in kept["ids"]]
        self.allow(kept["ids"])
        self._footage_is_now(stamp, "")
        return ""

    @staticmethod
    def _shift(files: list[tuple[Path, Path]]) -> str:
        """Move files on one drive, all of them or none. Returns "" or why not."""
        moved: list[tuple[Path, Path]] = []
        try:
            for old, new in files:
                new.parent.mkdir(parents=True, exist_ok=True)
                os.replace(old, new)
                moved.append((old, new))
        except OSError as e:
            for old, new in reversed(moved):
                with contextlib.suppress(OSError):
                    os.replace(new, old)
            return f"Couldn't move it: {e.strerror or e}"
        return ""

    def _footage_is_now(self, stamp: str, none: str) -> None:
        """A recording has a clip more or less than it had. `none`: what is said if it has none left."""
        self._changed_since_the_edit(stamp)
        if self.filed is not None:
            self.filed(stamp)
        job = self.pipeline.jobs[stamp]
        stage, have = job["stages"]["ingest"], job["facts"].get("footage")
        if have:
            stage.update(state="done", asked=False, progress=1.0, message=self._summary(stamp, have))
        else:
            stage.update(state="waiting", asked=False, progress=None, message=none)
        self.pipeline.save()
        self._look_for_strays()

    def chosen(self, stamp: str, card: dict[str, Any]) -> list[tuple[Path, str]]:
        """The files on a card for a recording, here already or not. None that the person doesn't want."""
        found = self._chosen(stamp, card)
        folder = self._clips_on(card) if found and self.refused else None
        no = {path for files in self._refused_on(folder) for path, _sub in files} if folder is not None else set()
        return [f for f in found if f[0] not in no] if no else found

    def _chosen(self, stamp: str, card: dict[str, Any]) -> list[tuple[Path, str]]:
        folder, shot = self._clips_on(card), window(self.folder / f"lines_{stamp}.jsonl")
        if folder is None:
            return []
        facts = self.pipeline.jobs.get(stamp, {}).get("facts", {})
        if facts.get("cleared"):
            # Only the very clips it had. One that never came in is not on Google Drive either: it is nobody's, and is said to be
            had, there = set(facts["cleared"].get("prints") or ()), set(facts["cleared"].get("there") or ())
            # Those of its time that the Drive has by name and exact size: taken off the prompter by hand before it was cleared
            its = {path for path, _sub in self._by_time(stamp, folder, shot) if self._told_apart(path) in there} if there and shot is not None else set()
            return [f for files in all_on(folder, self.settings["proxies"])
                    if files[0][0] in its or cameras.fingerprint(files[0][0]) in had for f in files]
        picked, turned_away = set(facts.get("picked") or ()), set(facts.get("not_here") or ())
        found = self._by_time(stamp, folder, shot) if shot is not None else []
        tests = self._tests_on(card, folder)
        found = [(path, sub) for path, sub in found if path not in tests] if tests else found
        if not picked and not turned_away:
            return found
        # What the person said goes before what the times say
        its = {path for path, _sub in found}
        out: list[tuple[Path, str]] = []
        for files in all_on(folder, self.settings["proxies"]):
            ident = cameras.fingerprint(files[0][0])
            if files[0][0] in tests:
                continue
            if ident in picked or (ident not in turned_away and files[0][0] in its):
                out += files
        return out

    def _by_time(self, stamp: str, folder: Path, shot: tuple[float, float]) -> list[tuple[Path, str]]:
        """The files on a card that are a recording's by when they were written."""
        if sound_alone(self.folder / f"session_{stamp}.json"):
            return []
        if self._ours(folder):
            session, lines = self.folder / f"session_{stamp}.json", self.folder / f"lines_{stamp}.jsonl"
            return [(clip, "") for parts in recordings(sorted_out(folder)[0], clip_seconds) if of_this_clock(parts, session, lines) for clip in parts]
        offset = self.offset(folder, stamp)
        stops = runs(self.folder / f"session_{stamp}.json", self.folder / f"lines_{stamp}.jsonl")
        found = choose(folder, shot, self.settings["proxies"], stops, offset)
        if not found or (offset is not None and stops):
            return found
        if offset is not None:
            # The camera's clock is known and nothing was heard of it rolling (it was started by hand): what it was filming
            # at the takes. None: the clock may have been put right since, so it is judged as one that is not known
            lines = self.folder / f"lines_{stamp}.jsonl"
            then = {cameras.root(kept_as(path)) for parts in recordings([p for p, sub in found if not sub and p.suffix.lower() in VIDEO], clip_seconds)
                    if during(parts, lines, offset) for path in parts}
            if then:
                return [(path, sub) for path, sub in found if cameras.root(kept_as(path)) in then]
        # With nothing sure to tell the camera's clock by, a clip written within the hour might be any of the recordings
        # made then: it goes with this one only if no other is as likely. Else it waits to be told whose it is
        rivals = [w for s in self.pipeline.jobs if s != stamp and (w := window(self.folder / f"lines_{s}.jsonl")) is not None]
        sure = {cameras.root(kept_as(path)) for path, sub in found if not sub and path.suffix.lower() != ".xml" and
                self._likeliest(path, shot, rivals)}
        return [(path, sub) for path, sub in found if cameras.root(kept_as(path)) in sure]

    def _ours(self, clips: Path) -> bool:
        """Whether a folder of clips is what this device's own camera filmed, or a webcam of this computer."""
        return self.own is not None and self.own in clips.parents or WEBCAM + str(clips) in self.cards

    @staticmethod
    def _likeliest(path: Path, shot: tuple[float, float], rivals: list[tuple[float, float]]) -> bool:
        """Whether a clip was written during one recording and clearly not another, by the camera's clock as it is."""
        try:
            written = path.stat().st_mtime
        except OSError:
            return False

        def off(w: tuple[float, float]) -> float:
            return max(w[0] + 60 - written, written - (w[1] - 60), 0.0)      # a window has a minute on either side of the takes
        mine, others = off(shot), [off(w) for w in rivals if w[0] - SLACK <= written <= w[1] + SLACK + 3600]
        return not others or (mine <= 180 and mine + 30 < min(others))

    # ------------------------------------------------- put with a recording by hand

    def _look_for_strays(self) -> None:
        with self._one_look():
            self._strays_now()

    def _strays_now(self) -> None:
        """The clips on the cards that belong to no recording as far as can be told, for the person to say (`unmatched`)."""
        strays: list[dict[str, Any]] = []
        due: list[dict[str, Any]] = []
        left_out: list[dict[str, Any]] = []
        for dev, card in self.cards.items():
            folder = self._clips_on(card)
            if folder is None:
                continue
            try:
                no = {files[0][0]: files for files in self._refused_on(folder)}
                if card.get("inbox") and not card.get("own"):
                    for path in [p for p in no if cameras.fingerprint(p) in self.moved_out()]:
                        for file, _sub in no.pop(path):         # sent again, and the bin has it: not kept twice
                            file.unlink(missing_ok=True)
                left_out += [{"id": cameras.fingerprint(path), "name": path.name, "say": f"On {card['name']}"} for path in no]
                every = [files for files in all_on(folder, self.settings["proxies"]) if files[0][0] not in no]
                known = tuple((str(f[0][0]), (st := f[0][0].stat()).st_size, st.st_mtime) for f in every)
            except OSError:
                continue
            said = str(self.tests.version if self.tests is not None else 0) + json.dumps([[s, j["facts"].get("picked"), j["facts"].get("not_here"), len(j["facts"].get("footage") or ()), bool(j["facts"].get("cleared")), self.pipeline.hidden(s)]
                               for s, j in sorted(self.pipeline.jobs.items())])
            if self._strays.get(dev, (None,))[0] != (known, said):
                its, todo = set(), []
                for stamp, job in self.pipeline.jobs.items():
                    files, have = self.chosen(stamp, card), job["facts"].get("footage") or {}
                    its |= {path for path, _sub in files}
                    if job["facts"].get("cleared") or self.pipeline.hidden(stamp):      # one in the bin is not copied, and its clips are no strays
                        continue
                    todo += [{"name": path.name, "camera": cameras.body(path)[0] or card["name"], "size": path.stat().st_size, "stamp": stamp,
                              "id": cameras.fingerprint(path), "ours": bool(card.get("inbox")), **({"wifi": True} if card.get("inbox") and not card.get("own") else {})}
                             for path, sub in files if not sub and path.suffix.lower() in CLIPS and self.here(stamp, path, have) is None]
                tests = self._tests_on(card, folder)
                left = sorted((f for f in every if f[0][0] not in its and f[0][0] not in tests), key=lambda f: -f[0][0].stat().st_mtime)
                # A card may hold months of other work: only what was shot around the newest is asked about. Where such clips are
                # copied only if asked for, that is the newest on the card, or each one settled would bring up one from before it
                among = left if self.settings["loose"] else [f for f in every if f[0][0] not in tests]
                newest = max((f[0][0].stat().st_mtime for f in among), default=0.0)
                rows = [{"dev": dev, "id": cameras.fingerprint(f[0][0]), "name": f[0][0].name,
                         "camera": cameras.body(f[0][0])[0] or card["name"], "size": f[0][0].stat().st_size,
                         "written": f[0][0].stat().st_mtime, "seconds": clip_seconds(f[0][0]), "ours": bool(card.get("inbox")),
                         **({"wifi": True} if card.get("inbox") and not card.get("own") else {}),
                         **({"undated": True} if card.get("inbox") and not card.get("own") and ftpin.written(f[0][0]) is None else {})}
                        for f in left[:20] if newest - f[0][0].stat().st_mtime < 24 * 3600]
                self._strays[dev] = ((known, said), rows, todo, [(f[0][0], (st := f[0][0].stat()).st_mtime, st.st_size, card["name"]) for f in left]
                                     if not card.get("inbox") or card.get("own") else [])
            strays += self._strays[dev][1]
            due += self._strays[dev][2]
        self._strays = {dev: kept for dev, kept in self._strays.items() if dev in self.cards}
        self.unmatched, self.waiting, self.left_out = strays, due, left_out
        self._look_for_older()

    def _look_for_older(self) -> None:
        """
        What is on the cards and in no session, however long ago it was shot, as shootings with a pause between them. The
        filming of several days, copied at home, is there to be asked for (bring). What is about to come by itself is not listed.
        """
        spans = sorted((clip for kept in self._strays.values() for clip in kept[3]), key=lambda c: -c[1])
        groups: list[list[tuple[Path, float, int, str]]] = []
        for clip in spans:
            if groups and groups[-1][-1][1] - clip[1] <= LOOSE_GAP:
                groups[-1].append(clip)
            elif len(groups) < MOST_DAYS:
                groups.append([clip])
            else:
                break
        found: dict[str, tuple[Any, dict[str, Any], list[Path]]] = {}
        by_itself = self.settings["loose"] and self.settings["auto"]
        for group in groups:
            first, ended = group[-1], group[0][1]
            if by_itself and abs(time.time() - ended) < LOOSE_AGE and ended >= self.since:
                continue
            key = f"{int(first[1])}-{int(ended)}"
            known = tuple((str(c[0]), c[1], c[2]) for c in group)
            if self._older.get(key, (None,))[0] != known:
                began = first[1] - (clip_seconds(first[0]) or 0)
                cards = sorted({cameras.body(c[0])[0] or c[3] for c in {c[3]: c for c in group}.values()})
                self._older[key] = known, {"key": key, "began": began, "ended": ended, "clips": len(group), "size": sum(c[2] for c in group),
                                           "about": footlist.shooting(began, ended, len(group), sum(c[2] for c in group), cards)}, [c[0] for c in group]
            found[key] = self._older[key]
        self._older, self.older = found, [row for _known, row, _paths in found.values()]

    def _shoot_for(self, began: float, ended: float, place: dict[str, Any] | None, name: str) -> str:
        """
        The recording that clips filmed without the prompter go in, made if need be: its stamp. place: where the person
        said they are for, {"key", "name", "part" (as a session says what it is for, or None), "label" (called with the new
        stamp before anything is made of it)}. Clips for the same place, filmed with no long pause, join one recording.
        Raises OSError.
        """
        if place is not None:
            to = next((stamp for stamp, job in sorted(self.pipeline.jobs.items(), reverse=True) if job["facts"].get("placed") == place["key"]
                       and (span := job["facts"].get("loose")) and span[0] - LOOSE_GAP <= ended and began <= span[1] + LOOSE_GAP
                       and not self.pipeline.at_work(stamp) and not self.old(job) and not job["facts"].get("cleared") and not self.pipeline.hidden(stamp)), None)
            if to is not None:
                return to
        to = unlined.bare(self.folder, began, "", (place or {}).get("name") or name, (place or {}).get("part"))
        if place is not None and place.get("label") is not None:
            place["label"](to)
        if self.refresh is not None:
            self.refresh()
        if place is not None and to in self.pipeline.jobs:
            self.pipeline.jobs[to]["facts"]["placed"] = place["key"]
        return to

    def bring(self, key: str, place: dict[str, Any] | None = None) -> str:
        """Copy one of the shootings in `older`, as a shoot of its own, or for the part the person said (`place`, _shoot_for). Returns "" or why not."""
        if key not in self._older:
            return "Those clips are not there any more"
        _known, row, paths = self._older[key]
        free = shutil.disk_usage(self.folder).free
        if row["size"] + LOW > free:
            return f"Not enough room: the clips are {row['size'] / 1e9:.1f} GB and {free / 1e9:.1f} GB is free"
        idents = [ident for path in paths if (ident := cameras.fingerprint(path))]
        if not idents:
            return "Those clips could not be read"
        try:
            to = self._shoot_for(row["began"], row["ended"], place, datetime.fromtimestamp(row["began"]).strftime("Shoot %d %b %Y %H.%M"))
        except OSError as e:
            return f"Couldn't make a shoot for them: {e.strerror or e}"
        if to not in self.pipeline.jobs:
            return "Couldn't make a shoot for them"
        return self._fill(to, row["began"], row["ended"], idents)

    def _fill(self, to: str, began: float, ended: float, idents: list[str]) -> str:
        """Clips that were filmed without the prompter, copied to the shoot made for them. Returns "" or why not."""
        facts = self.pipeline.jobs[to]["facts"]
        was = facts.get("loose") or [began, ended]
        facts["loose"] = [min(was[0], began), max(was[1], ended)]
        facts["picked"] = sorted({*(facts.get("picked") or ()), *idents})
        problem = self.pipeline.ask(to, "ingest")
        self._look_for_strays()
        return problem

    def _read_lately(self) -> bool:
        """Whether there is a session of the last day or so that a clip could be put with: made at the prompter, not of loose clips."""
        for stamp, job in self.pipeline.jobs.items():
            with contextlib.suppress(ValueError):
                if not job["facts"].get("loose") and not self.pipeline.hidden(stamp) and abs(time.time() - datetime.strptime(stamp, "%Y-%m-%d_%H-%M-%S").timestamp()) < LOOSE_AGE:
                    return True
        return False

    def _from_before(self, clip: dict[str, Any]) -> bool:
        """Whether a clip was begun before work was set to go by itself, or came over Wi-Fi and can't say when: a camera may send last week's."""
        return bool(self.since) and (bool(clip.get("undated")) or clip["written"] - (clip["seconds"] or 0) < self.since)

    def _shoot_of_their_own(self) -> None:
        """
        Clips that belong to no session, once every clip that does is in: something was filmed without the prompter. The
        latest of them, as far back as there is no long pause, are brought in as one shoot. Whatever the cameras' clocks say
        otherwise is left for the person, as before: one can still be put with a session by hand, before or after.
        """
        now = time.monotonic()
        self._loose = {c["id"]: self._loose.get(c["id"], now) for c in self.unmatched if c["id"]}
        if not (self.settings["loose"] and self.settings["auto"]) or not self._loose or self.copying is not None:
            return
        if any(st["state"] == "running" or (st["asked"] and st["state"] == "waiting") for j in self.pipeline.jobs.values() for st in [j["stages"]["ingest"]]):
            return
        if self.inbox is not None and any(tray.arriving() for _i, _a, tray in self.inbox.trays()):
            return
        try:
            before = set(json.loads(self._loose_file.read_text(encoding="utf-8"))["clips"])
        except (OSError, ValueError, KeyError, TypeError):
            before = set()
        spans = sorted(((c["written"] - (c["seconds"] or 0), c["written"], c) for c in self.unmatched
                        if c["id"] and c["id"] not in before and abs(time.time() - c["written"]) < LOOSE_AGE and not self._from_before(c)), key=lambda s: s[1])
        if not spans:
            return
        group = [spans[-1]]
        for span in reversed(spans[:-1]):
            if min(s[0] for s in group) - span[1] > LOOSE_GAP:
                break
            group.append(span)
        if any(now - self._loose[c["id"]] < (LOOSE_WAIT if self._read_lately() else min(LOOSE_SOON, LOOSE_WAIT)) for _a, _b, c in group):
            return                          # the person may be about to say whose they are, or more may be coming
        size = sum(c["size"] for _a, _b, c in group)
        free = shutil.disk_usage(self.folder).free
        if size + LOW > free:
            self.problem = f"Not enough room for the clips filmed without the prompter: {size / 1e9:.1f} GB, and {free / 1e9:.1f} GB is free"
            return
        began, ended = min(s[0] for s in group), max(s[1] for s in group)
        # Another card of the same shoot, or the rest of a long one: it joins what was made of the first
        to = next((stamp for stamp, job in sorted(self.pipeline.jobs.items(), reverse=True) if (span := job["facts"].get("loose"))
                   and span[0] - LOOSE_GAP <= ended and began <= span[1] + LOOSE_GAP and not self.pipeline.at_work(stamp)
                   and not self.old(job) and not job["facts"].get("cleared") and not self.pipeline.hidden(stamp)), None)
        try:
            if to is None:
                to = unlined.bare(self.folder, began, "", datetime.fromtimestamp(began).strftime("Shoot %d %b %Y %H.%M"))
            write_safely(self._loose_file, json.dumps({"clips": sorted({*before, *(c["id"] for _a, _b, c in group)})[-5000:]}))
        except OSError as e:
            self.problem = f"Couldn't make a shoot for the clips filmed without the prompter: {e.strerror or e}"
            return
        if self.refresh is not None:
            self.refresh()
        if to not in self.pipeline.jobs:
            return
        self._fill(to, began, ended, [c["id"] for _a, _b, c in group])

    def _changed_since_the_edit(self, stamp: str) -> None:
        """A recording's clips are not what its edit was made from: it is to be made again, when the person asks."""
        stages = self.pipeline.jobs[stamp]["stages"]
        for name, words in (("conform", "Its clips have changed: press Make edit again"), ("deliver", "Its clips have changed since it was sent")):
            if stages.get(name, {}).get("state") in ("done", "failed", "skipped"):
                stages[name].update(state="waiting", asked=False, progress=None, message=words)
        self.pipeline.jobs[stamp]["facts"].pop("edit_missing", None)
        self.pipeline.come(stamp)           # an edit asked for before this clip was in

    def pick(self, dev: str, ident: str, to: str, place: dict[str, Any] | None = None) -> str:
        """
        Say which recording a clip not matched yet belongs to: it is copied there like any other. With a `place`
        (_shoot_for) it is for a part of a project, and goes in the recording of what was filmed for that part.
        Returns "" or why not.
        """
        clip = next((c for c in self.unmatched if c["dev"] == dev and c["id"] == ident), None)
        if clip is None:
            return "That clip is not there any more"
        if place is not None:
            began = clip["written"] - (clip["seconds"] or 0)
            try:
                to = self._shoot_for(began, clip["written"], place, "")
            except OSError as e:
                return f"Couldn't make a session for it: {e.strerror or e}"
            if to not in self.pipeline.jobs:
                return "Couldn't make a session for it"
            return self._fill(to, began, clip["written"], [ident])
        if to == "new":
            # None of them: it becomes a recording of its own, so that it is kept and can be sent
            try:
                to = unlined.bare(self.folder, clip["written"] - (clip["seconds"] or 0), Path(clip["name"]).stem)
            except OSError as e:
                return f"Couldn't make a session for it: {e.strerror or e}"
            if self.refresh is not None:
                self.refresh()
        if to not in self.pipeline.jobs:
            return "That session is gone"
        if self.pipeline.jobs[to]["facts"].get("cleared"):
            return CLEARED
        if sound_alone(self.folder / f"session_{to}.json"):
            return "That session was recorded as sound only, so it takes no clips"
        facts = self.pipeline.jobs[to].setdefault("facts", {})
        facts["picked"] = sorted({*(facts.get("picked") or ()), ident})
        facts["not_here"] = [i for i in facts.get("not_here") or () if i != ident]
        problem = self.pipeline.ask(to, "ingest")
        self._look_for_strays()
        return problem

    def _its_own(self, stamp: str, key: str) -> str:
        """A new recording for a clip that is in the wrong one and belongs to none. Returns its stamp ("" if it cannot be made)."""
        about = (self.pipeline.jobs[stamp]["facts"].get("footage") or {}).get(key)
        if about is None or self.pipeline.at_work(stamp):
            return stamp if about is None else ""
        clip = self.target(stamp) / about.get("in", "") / (about.get("folder") or "") / Path(key).name
        try:
            made = unlined.bare(self.folder, clip.stat().st_mtime - (clip_seconds(clip) or 0), clip.stem)
        except OSError:
            return ""
        if self.refresh is not None:
            self.refresh()
        return made

    def move(self, stamp: str, key: str, to: str) -> str:
        """
        Take a clip out of one recording's footage and put it in another's,
        with its sidecar and proxy: the files are moved, not copied again,
        and the first is not given it back from the card. Returns "" or why not.
        """
        jobs = self.pipeline.jobs
        if to == "new" and stamp in jobs:
            if key in (jobs[stamp]["facts"].get("footage") or {}) and self.alone(stamp, key=key):
                return "It is on its own already"
            to = self._its_own(stamp, key)
        if stamp not in jobs or to not in jobs or stamp == to:
            return "That session is gone" if stamp != to else "It is in that session already"
        if any(jobs[s]["facts"].get("cleared") for s in (stamp, to)):
            return CLEARED
        if self.pipeline.at_work(stamp) or self.pipeline.at_work(to):
            return "Something is being done for one of those sessions: try again when it is finished"
        have, theirs = (jobs[s].setdefault("facts", {}).setdefault("footage", {}) for s in (stamp, to))
        if key not in have:
            return "That clip is not there any more"
        room, clip = have[key].get("in", ""), cameras.root(Path(key).name)
        group = [k for k, about in have.items() if about.get("in", "") == room and cameras.root(Path(k).name) == clip]
        source = self.target(stamp)
        try:
            target = self.target(to, True)
        except OSError as e:
            return f"Couldn't make a folder for it: {e.strerror or e}"

        def lies(base: Path, folder: str, k: str) -> Path:
            return base / folder / (have[k].get("folder") or "") / Path(k).name
        if not all(lies(source, room, k).is_file() for k in group):
            return "Some of that clip's files are missing, so it was left where it is"
        about = cameras.notes(source).get(room)
        folder, n = room, 2
        while any(lies(target, folder, k).exists() for k in group) or (
                about and cameras.notes(target).get(folder, about).get("id") != about.get("id")):
            folder, n = f"{room or 'Camera'} {n}", n + 1
        idents = {cameras.fingerprint(lies(source, room, k)) for k in group if Path(k).suffix.lower() != ".xml"} - {""}
        moved: list[tuple[Path, Path]] = []
        try:
            for k in group:
                old, new = lies(source, room, k), lies(target, folder, k)
                new.parent.mkdir(parents=True, exist_ok=True)
                os.replace(old, new)
                moved.append((old, new))
        except OSError as e:
            for old, new in reversed(moved):            # all of it or none
                with contextlib.suppress(OSError):
                    os.replace(new, old)
            return f"Couldn't move it: {e.strerror or e}"
        if about:
            cameras.note(target, folder, about)
        for k in group:
            kept = {**have.pop(k), "in": folder}
            theirs[f"{folder}/{Path(k).name}" if folder else Path(k).name] = kept
        for d in (source / room / cameras.PROXY, source / room):
            with contextlib.suppress(OSError):
                if d != source:
                    d.rmdir()                           # only if nothing is left in it
        for s, add, drop in ((stamp, "not_here", "picked"), (to, "picked", "not_here")):
            facts = jobs[s]["facts"]
            facts[add] = sorted({*(facts.get(add) or ()), *idents})
            facts[drop] = [i for i in facts.get(drop) or () if i not in idents]
            self._changed_since_the_edit(s)
            if self.filed is not None:
                self.filed(s)
            stage = jobs[s]["stages"]["ingest"]
            if facts["footage"]:
                stage.update(state="done", asked=False, progress=1.0, message=self._summary(s, facts["footage"]))
            else:
                stage.update(state="waiting", asked=False, progress=None, message="Its clip was moved to another session")
        self.pipeline.save()
        logger.info("Moved %s (%d files) from %s to %s", key, len(group), stamp, to)
        self._look_for_strays()
        return ""

    def here(self, stamp: str, path: Path, have: dict[str, Any]) -> dict[str, Any] | None:
        """What is noted of a clip if it is among a recording's footage: the clip itself, not only one of its name."""
        if not have:
            return None
        target, name = self.target(stamp), kept_as(path)
        return next((about for key, about in have.items() if Path(key).name == name and
                     cameras.same(path, target / about.get("in", "") / (about.get("folder") or "") / name)), None)

    @staticmethod
    def _clip_of(card: dict[str, Any], path: Path) -> tuple[str, Path, str]:
        """The clip a file on a card belongs to. Cameras begin their numbers again in a new folder: it is one folder's."""
        folder = path.parent.parent if path.parent.name in ("CLIP", "SUB") else path.parent
        return card["dev"], folder, cameras.root(kept_as(path))

    def _camera(self, card: dict[str, Any], files: list[tuple[Path, str]]) -> dict[str, Any]:
        """
        Whose clip it is: {id, name, model, serial, multicam}. By the
        account it was sent with, else by what the clip says of itself,
        else only by the card it is on (its name is then not known).
        """
        if card.get("plain"):
            return {"id": WEBCAM + (card["multicam"] or card["name"]), "name": card["name"], "model": "", "serial": "", "multicam": card["multicam"]}
        if card.get("own"):
            return {"id": OWN, "name": card["name"], "model": "", "serial": "", "multicam": self.own_camera()}
        body = next((b for b in (cameras.body(path) for path, _sub in files) if b[0]), ("", ""))
        ident = str(card.get("account") or "")
        if self.inbox is not None:
            if ident:
                self.inbox.learn(ident, body)
            else:
                ident = self.inbox.camera_with(body)
        if ident:
            about = self.inbox.accounts().get(ident, {})
            return {"id": f"ftp:{ident}", "name": about.get("name") or ident, "model": body[0], "serial": body[1],
                    "multicam": about.get("multicam", "")}
        if body[0]:
            return {"id": f"{body[0]}:{body[1]}", "name": body[0], "model": body[0], "serial": body[1], "multicam": ""}
        # A camera's label is often its maker's name for every card; the maker says more than "NO NAME"
        made_by = card.get("maker") or ""
        return {"id": "", "name": made_by if made_by not in ("", "Sony") else card["name"], "from": "wifi" if card.get("inbox") else f"card:{card.get('uuid') or card['name']}"}

    def _folder_for(self, stamp: str, card: dict[str, Any], files: list[tuple[Path, str]], have: dict[str, Any]) -> tuple[str, str]:
        """
        Which camera's folder a clip goes in (with its sidecar and
        proxies: they stay together), and the camera's id. "" is the top
        of the recording's footage, for a camera that is not known.
        Nothing is ever put where a different file is.
        """
        target, said = self.target(stamp), cameras.notes(self.target(stamp))
        camera = self._camera(card, files)
        ident = camera["id"] or camera["from"]

        named = [(path, sub, kept_as(path)) for path, sub in files]

        def suits(folder: str) -> bool | None:
            """None: a clash. True: the rest of the clip is there. False: there is room."""
            kin = False
            for path, sub, name in named:
                if (target / folder / sub / name).exists() and not cameras.replaces(path, target / folder / sub / name):
                    return None
                for near in (target / folder, target / folder / cameras.PROXY):
                    for other in near.iterdir() if near.is_dir() else ():
                        if other.is_file() and cameras.root(other.name) == cameras.root(name) and other.name != name:
                            alike = cameras.of_one_clip(path, other)
                            if alike is False:
                                return None
                            kin = kin or alike is True
            return kin
        loose = [about for about in have.values() if not about.get("in")]
        # The top is for one camera that is not known; clips from before there were folders say only which card they were on
        top = not camera["id"] and all(about.get("camera", ident) == ident and ("camera" in about or about.get("from") == card["name"])
                                       for about in loose)
        mine = [folder for folder, about in said.items() if about.get("id") == ident or
                (camera.get("serial") and (about.get("model"), about.get("serial")) == (camera["model"], camera["serial"]))]
        rooms = {folder: suits(folder) for folder in ["", *mine]}
        for folder, room in rooms.items():
            if room:
                return folder, ident
        for folder, room in rooms.items():
            if room is False and (folder or top):
                return folder, ident
        base, n = cameras.folder_name(camera["name"]), 2
        name = base
        while name in said or (target / name).exists():
            name, n = f"{base} {n}", n + 1
        about = {**{k: v for k, v in camera.items() if k != "from"}, "id": ident}
        if top and loose:
            cameras.note(target, "", about)     # the clips at the top are the same camera's, whose names were taken
        cameras.note(target, name, about)
        return name, ident

    def offset(self, clips: Path, stamp: str | None = None) -> float | None:
        """
        How far ahead the clock of the camera that wrote a card was: going
        by one recording's own stops if that settles it (the clock may
        have been put right between recordings), by every recording on
        the prompter otherwise.
        """
        if self._ours(clips):
            return 0.0                      # it goes by this very clock
        one = [self.folder / f"session_{stamp}.json"] if stamp is not None else None
        # Two clips that agree say it for certain. That goes before one clip's word, which may be chance: what the same
        # camera's clips here already say counts too (22 Dec 2026: a clip left over went with a read two minutes after it)
        for alone, sure in ((True, True), (False, True), (True, False), (False, False)):
            if alone and one is None:
                continue
            found = self._offset(clips, one, sure) if alone and one is not None else self._by_all(clips, sure)
            if found is not None:
                return found
        return None

    def _by_all(self, clips: Path, sure: bool) -> float | None:
        """What every recording on the prompter says of a card's clock: the same for each of them, so worked out once in a look."""
        if self._clocks is None or (clips, sure) not in self._clocks:
            found = self._offset(clips, sorted(self.folder.glob("session_*.json")), sure)
            if self._clocks is None:
                return found
            self._clocks[clips, sure] = found
        return self._clocks[clips, sure]

    @contextlib.contextmanager
    def _one_look(self) -> Iterator[None]:
        """Round going through every recording for a card's clips. Nothing is copied or shot meanwhile: it never waits for anything."""
        was, self._clocks = self._clocks, {} if self._clocks is None else self._clocks
        try:
            yield
        finally:
            self._clocks = was

    def _filed(self, model: str) -> list[Path]:
        """The clips of one camera that are in recordings already, the latest first."""
        found = [self.target(stamp) / about.get("in", "") / (about.get("folder") or "") / Path(key).name
                 for stamp, job in sorted(self.pipeline.jobs.items(), reverse=True)
                 for key, about in (job["facts"].get("footage") or {}).items()
                 if not about.get("proxy") and Path(key).suffix.lower() in VIDEO and str(about.get("camera") or "").split(":")[0] == model]
        return [p for p in found[:FILED] if p.is_file()]

    def _offset(self, clips: Path, sessions: list[Path], sure: bool = False) -> float | None:
        stops: list[tuple[float, float]] = []
        for session in sessions:
            stops += rolls(session)
        try:
            files, _copies, alone = sorted_out(clips)
            if not files and (clips.parent / "SUB").is_dir():
                # Only proxies (sent over Wi-Fi): they are written when their clips are
                alone = [p for p in (clips.parent / "SUB").iterdir() if p.suffix.lower() in VIDEO]
            whole = recordings(files or alone, clip_seconds)
            model = cameras.body(whole[0][0])[0] if whole else ""
            whole += [[p] for p in self._filed(model)] if model else []
            written = [max(p.stat().st_mtime for p in parts) for parts in whole]
        except OSError:
            return None
        return clock_offset(stops, written, [whole_seconds(parts) for parts in whole], sure)

    @staticmethod
    def _cut_off(job: dict[str, Any]) -> bool:
        """Whether a copy that was asked for stopped only because the card had gone. Before 0.50 those behind it in the queue weren't marked."""
        stage = job["stages"].get("ingest") or {}
        return bool(job["facts"].get("cut_off")) or (stage.get("state") == "failed" and str(stage.get("message") or "").startswith(NO_CARD))

    def queue(self, dev: str, only_cut_off: bool = False) -> list[str]:
        with self._one_look():
            return self._queue(dev, only_cut_off)

    def _queue(self, dev: str, only_cut_off: bool = False) -> list[str]:
        """
        Ask for the ingest of every recording with clips on a card that are not here yet, but for the old ones. Returns their
        stamps. `only_cut_off`: only of those whose copy was asked for and stopped because no card was in.
        """
        card, asked, left = self.cards[dev], [], False
        if self.refresh is not None:
            self.refresh()
        for stamp in sorted(self.pipeline.jobs):
            if self.pipeline.hidden(stamp) or (only_cut_off and not self._cut_off(self.pipeline.jobs[stamp])):
                continue
            stage = self.pipeline.jobs[stamp]["stages"]["ingest"]
            if self.old(self.pipeline.jobs[stamp]) and not self._cut_off(self.pipeline.jobs[stamp]):
                left = left or bool(self.wanted(stamp, card))
                continue                    # it waits for the person: only a copy they asked for is carried on with
            if (stage["state"] == "failed" and not self._cut_off(self.pipeline.jobs[stamp])) or (stage["state"] == "waiting" and stage["asked"]):
                continue                    # a failure waits for Retry, unless only the card had gone; one already queued needs no asking
            if self.wanted(stamp, card) and not self.pipeline.ask(stamp, "ingest"):
                asked.append(stamp)
        card["state"] = "queued" if asked else card["state"] if card["state"] == "queued" or only_cut_off else "found" if left else "safe"
        return asked

    async def eject(self, dev: str) -> str:
        """Unmount a card so it can be pulled out. Returns "" or why not."""
        card = self.cards.get(dev)
        if card is None or card.get("inbox"):
            return "That card is not plugged in"
        if card["state"] == "copying":
            return "Still copying from it"
        try:
            await self.volumes.unmount(dev)
        except OSError as e:
            return f"Couldn't eject it: {e}"
        del self.cards[dev]
        self.others.add(dev)                # until it is unplugged: not to be mounted again
        if self.changed is not None:
            await self.changed()
        return ""

    # ------------------------------------------------------------- the stage

    def no_camera(self, job: dict[str, Any]) -> bool:
        """Whether an edit somebody asked for can be made with no clips: none came in, and no camera was heard of in the recording."""
        edit = job.get("stages", {}).get("conform", {})
        if not edit.get("asked") or edit.get("by_itself") or (job.get("facts") or {}).get("footage"):
            return False
        try:
            about = json.loads((self.folder / f"session_{job['stamp']}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        return isinstance(about, dict) and bool(about.get("masters")) and not about.get("events")

    async def work(self, job: dict[str, Any], queue: Pipeline) -> str:
        """The ingest stage: this recording's clips, from every card plugged in."""
        try:
            return await self._bring_in(job, queue)
        except OSError as e:            # a card pulled out while it was being looked through
            gone = next((card for card in self.cards.values() if not card.get("inbox") and not self._still_there(card)), None)
            if e.errno == errno.ENOSPC or gone is None:
                raise
            job["facts"]["cut_off"] = True
            raise RuntimeError(f"{gone['name']} was unplugged. Plug it in again and the copy goes on by itself") from e

    async def _bring_in(self, job: dict[str, Any], queue: Pipeline) -> str:
        if self.sound_only(job["stamp"]):
            raise Skip("Sound only: no footage to copy")
        await self.scan()
        if not self.cards and self.no_camera(job):
            job.setdefault("facts", {})["no_camera"] = True
            raise Skip("No camera was used and no card is in, so the edit is made of the sound alone. Filmed it? Put the card in and make the edit again")
        if not self.cards:
            # Asked for with nothing plugged in, or left in the queue when the card was pulled out: it goes when the card is in
            job.setdefault("facts", {})["cut_off"] = True
            raise RuntimeError(f"{NO_CARD}, and the copy starts by itself")
        if all(card.get("inbox") and not card["clips"] for card in self.cards.values()) and not job.get("facts", {}).get("footage"):
            # Not a failure: it is filed by itself when the camera sends it
            raise Skip("Nothing has arrived from the camera over Wi-Fi yet" if any(not card.get("own") for card in self.cards.values()) else "This device's camera has no clips waiting")
        stamp = job["stamp"]
        if window(self.folder / f"lines_{stamp}.jsonl") is None and not job.get("facts", {}).get("picked"):
            raise Skip("No reads in this session")
        have: dict[str, Any] = job.setdefault("facts", {}).setdefault("footage", {})
        todo = [(card, path, sub) for card in list(self.cards.values()) for path, sub in self.wanted(stamp, card)]
        if not todo:
            job["facts"].pop("cut_off", None)
            if have:
                return self._summary(stamp, have)
            raise Skip("No clips of this session on the card")
        total = sum(path.stat().st_size for _card, path, _sub in todo)
        room = sum(path.stat().st_size for card, path, _sub in todo if not card.get("own"))        # our own are here already
        free = shutil.disk_usage(self.folder).free
        if room and room + 1e9 > free:
            raise RuntimeError(f"Not enough room: the clips are {room / 1e9:.1f} GB and {free / 1e9:.1f} GB is free")
        await asyncio.to_thread(self.target, stamp, True)       # its folder, made if it has none
        job["facts"].pop("cut_off", None)
        done, failed = 0, []
        started = time.monotonic()
        clips: dict[tuple[str, Path, str], list[tuple[Path, str]]] = {}
        for card, path, sub in todo:
            clips.setdefault(self._clip_of(card, path), []).append((path, sub))
        where: dict[tuple[str, Path, str], tuple[str, str]] = {}
        for card in self.cards.values():
            for path, _sub in self.chosen(stamp, card):
                # The rest of a clip goes where some of it is already
                about = self.here(stamp, path, have) if self._clip_of(card, path) in clips else None
                if about is not None and "camera" in about and all(
                        not (self.target(stamp) / about.get("in", "") / sub / kept_as(p)).exists() for p, sub in clips[self._clip_of(card, path)]):
                    where[self._clip_of(card, path)] = about.get("in", ""), about["camera"]
        # A line for each clip, its proxy and sidecar counted in with it
        lines: dict[tuple[str, Path, str], dict[str, Any]] = {}
        for clip, files in clips.items():
            main = next((p for p, sub in files if not sub and p.suffix.lower() in CLIPS), files[0][0])
            lines[clip] = {"name": main.name, "camera": cameras.body(main)[0] or self.cards.get(clip[0], {}).get("name", "Camera"),
                           "size": sum(p.stat().st_size for p, _sub in files), "did": 0, "speed": 0.0,
                           "id": cameras.fingerprint(main), "ours": bool(self.cards.get(clip[0], {}).get("inbox"))}
        self.copying = {"stamp": stamp, "since": time.time(), "clips": list(lines.values())}
        try:
            for n, (card, path, sub) in enumerate(todo, 1):
                card["state"] = "copying"
                line, block = lines[self._clip_of(card, path)], time.monotonic()
                label = f"Copying {n} of {len(todo)}, {total / 1e9:.1f} GB"

                async def between(size: int, label: str = label, line: dict[str, Any] = line) -> None:
                    nonlocal done, block
                    done += size
                    line["did"] += size
                    now = time.monotonic()
                    fast = size / max(1e-6, now - block)
                    line["speed"] = 0.9 * line["speed"] + 0.1 * fast if line["speed"] else fast
                    if self.moved_on is not None and now - self._said >= 1.0:
                        self._said = now
                        await self.moved_on()
                    # Each byte is copied, then read back: two passes over the total
                    queue.report(job, "ingest", done / (2 * total) if total else 1.0, label)
                    waited = time.time()
                    await queue.clear()         # Start was pressed: wait for Stop
                    if line.get("stopped"):
                        raise CalledOff
                    if self.copying is not None:
                        self.copying["since"] += time.time() - waited
                    block = time.monotonic()
                clip, name = self._clip_of(card, path), kept_as(path)
                was, long, filed = done, 0, False
                if line.get("stopped"):
                    with contextlib.suppress(OSError):
                        done += 2 * path.stat().st_size
                    continue
                try:
                    before = path.stat()
                    long = before.st_size
                    if clip not in where:
                        where[clip] = await asyncio.to_thread(self._folder_for, stamp, card, clips[clip], have)
                    folder, camera = where[clip]
                    try:
                        if card.get("own"):
                            with contextlib.suppress(OSError):
                                check = await linked(path, self.target(stamp) / folder / sub / name, between)
                                filed = True
                        if not filed:
                            done = was
                            check = await copy_checked(path, self.target(stamp) / folder / sub / name, between)
                    except OSError as e:
                        if e.errno == errno.ENOSPC or not self._still_there(card):
                            raise
                        done = was                      # once more: a reader can stumble
                        check = await copy_checked(path, self.target(stamp) / folder / sub / name, between)
                except CalledOff:                   # what was copied of it has gone already (copy_checked)
                    done = was + 2 * long
                    continue
                except OSError as e:
                    if e.errno == errno.ENOSPC:
                        raise RuntimeError("The prompter's drive is full: make room, then ask for the copy again. What was copied is kept") from e
                    if not self._still_there(card):
                        job["facts"]["cut_off"] = True          # it goes on by itself when the card is back
                        raise RuntimeError(f"{card['name']} was unplugged before it was all copied. Plug it in again: it carries on from there") from e
                    # One bad file never stops the rest: it is said, and left out until the person asks for it again
                    logger.warning("Couldn't copy %s: %s", path, e)
                    job["facts"].setdefault("unread", {})[self._told_apart(path)] = name
                    failed.append(name)
                    queue.note(job, "ingest", f"{name} ({line['camera']}) could not be read and was left out")
                    done = was + 2 * long
                    continue
                have[f"{folder}/{name}" if folder else name] = {
                    "size": before.st_size, CHECK: check, "from": card["name"], "folder": sub, "proxy": sub == "Proxy",
                    "in": folder, "camera": camera, "at": round(time.time())}
                if card.get("inbox"):
                    with contextlib.suppress(FileNotFoundError):        # moved already (linked)
                        now = path.stat()
                        if (now.st_size, now.st_mtime_ns) == (before.st_size, before.st_mtime_ns):
                            path.unlink(missing_ok=True)    # checked and filed: it need not lie in the inbox too
                queue.save()
                if name == line["name"]:
                    line["key"] = f"{folder}/{name}" if folder else name        # in, but its proxy or sidecar still to come
                line["kept"] = line["did"] >= 2 * line["size"]
            self._proxies_aside(stamp, have)
            if failed and not have:
                raise RuntimeError(f"None of the clips could be read ({', '.join(failed[:3])}{f' and {len(failed) - 3} more' if len(failed) > 3 else ''}). "
                                   "Try the card in another reader, then ask for the copy again")
            if not have:
                raise Skip("You stopped its clips")
            if self.filed is not None:
                await asyncio.to_thread(self.filed, stamp)
            job["facts"].pop("edit_missing", None)      # the camera an edit was short of may be here now
            queue.come(stamp)                           # and an edit asked for before goes once this is done
        finally:
            self.copying = None
            for card in self.cards.values():
                if card["state"] == "copying":
                    card["state"] = "found"
        logger.info("Ingest of %s: %d files, %.1f GB in %.0f s", stamp, len(todo), total / 1e9,
                    time.monotonic() - started)
        for card in self.cards.values():
            # Safe to pull out once nothing else on it is waiting
            card["state"] = "queued" if any(self.wanted(s, card) and s != stamp and s in queue.unfinished()
                                            for s in queue.jobs) else "safe"
        if self.changed is not None:
            await self.changed()
        return self._summary(stamp, have) + (f". {len(failed)} could not be read" if failed else "")

    def _still_there(self, card: dict[str, Any]) -> bool:
        """Whether a card can still be read at all."""
        try:
            return self._clips_on(card) is not None and any(os.scandir(card["mount"]))
        except OSError:
            return False

    def _proxies_aside(self, stamp: str, have: dict[str, Any]) -> None:
        """A proxy that stood for its clip goes to the Proxy folder once the clip itself is here."""
        for key, about in list(have.items()):
            target, name = self.target(stamp) / about.get("in", ""), Path(key).name
            stem, suffix = Path(name).stem, Path(name).suffix
            if about.get("folder") or not re.search(r"(S\d\d|_Proxy)$", stem, re.IGNORECASE):
                continue
            # Its clip may be of another kind: a MOV, or RAW
            master = next((n for end in (suffix, *CLIPS) for n in (cameras.root(name) + end, cameras.root(name) + end.upper())
                           if (f"{about['in']}/{n}" if about.get("in") else n) in have), "")
            if master and (target / master).is_file() and (target / name).is_file():
                (target / "Proxy").mkdir(exist_ok=True)
                with contextlib.suppress(OSError):
                    os.replace(target / name, target / "Proxy" / name)
                    about.update(folder="Proxy", proxy=True)

    def absent(self, stamp: str, have: dict[str, Any]) -> str:
        """
        The cameras that recorded and have no clip here, in words, or "". multicam says who recorded; whose the clips here are
        is known by their folders (cameras.py). Nobody is to format a card because the other cameras' clips came in.
        """
        try:
            session = json.loads((self.folder / f"session_{stamp}.json").read_text(encoding="utf-8"))
            rolled = list(dict.fromkeys(str(e["camera"]) for e in session.get("events") or [] if e.get("event") == "recording" and e.get("camera")))
        except (OSError, ValueError, AttributeError):
            return ""
        said = cameras.notes(self.target(stamp))
        here = {about.get("in", ""): said.get(about.get("in", ""), {}) for key, about in have.items()
                if not about.get("proxy") and Path(key).suffix.lower() in CLIPS}
        cams: dict[str, dict[str, Any]] = {}
        for folder, about in here.items():
            cams.setdefault(str(about.get("id") or folder), about)      # one camera may have two folders
        short = len(rolled) - len(cams)
        if short <= 0:
            return ""
        found = live.who(session, {c: str(about.get("model") or "") for c, about in cams.items()}, cams)
        unseen = [name for name in rolled if name not in found]
        if len(unseen) == short:
            return f"The {' and the '.join(unseen)} recorded too, and {'its' if short == 1 else 'their'} clips {ABSENT}"
        return f"{len(rolled)} cameras recorded, and the clips of {short} of them {ABSENT}"

    def _summary(self, stamp: str, have: dict[str, Any]) -> str:
        missing, job = self.absent(stamp, have), self.pipeline.jobs.get(stamp, {})
        kept = [n for n in (job.get("notes") or {}).get("ingest") or [] if ABSENT not in n] + [missing] * bool(missing)
        if kept or (job.get("notes") or {}).get("ingest"):
            job.setdefault("notes", {})["ingest"] = kept
        clips = sum(1 for name, about in have.items() if not about["proxy"] and Path(name).suffix.lower() in CLIPS)
        proxies = sum(1 for about in have.values() if about["proxy"])
        size = sum(about["size"] for about in have.values())
        return (f"{clips} clip{'' if clips == 1 else 's'}" + (f" and {proxies} prox{'y' if proxies == 1 else 'ies'}" if proxies else "") +
                f", {size / 1e9:.1f} GB, {'' if missing else 'all '}checked" + (f". {missing}" if missing else "") + (f". {raw}" if (raw := raw_said([Path(name) for name in have])) else ""))

    # ------------------------------------------------------------ the watch

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.ensure_future(self._watch())

    async def stop(self) -> None:
        if self.inbox is not None:
            self.inbox.stop()
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    async def _watch(self) -> None:
        while True:
            await asyncio.sleep(self.every)
            if self.pipeline.busy():
                continue                    # nothing new is looked at while the prompter runs
            try:
                await self.scan()
            except Exception:               # the watch itself must not die
                logger.exception("Looking for a card failed")
