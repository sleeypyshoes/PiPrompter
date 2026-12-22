"""
Footage from the camera to the prompter. A camera plugged in by USB (in
Mass Storage mode), or its card in a reader, shows up as a drive; a
Sony card is known by PRIVATE/M4ROOT/CLIP. The clips of a recording are
chosen by their times against the recording's own, copied with their
sidecar files (and proxies), and every copy is read back and checked.
The card is only ever read: it is mounted read-only, and nothing on it
is changed or removed.

Each camera's clips go in a folder of their own (conform/cameras.py):
two cameras can each have a C0001.MP4, so a clip is here already only if
its content is, whatever is here by that name.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import re
import shutil
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from .conform import cameras
from .conform.cards import CLIPS, card_at, kept_as, maker, raw_said, recordings, sorted_out
from .pipeline import Pipeline, Skip

logger = logging.getLogger(__name__)

VIDEO = (".mp4", ".mov", ".mxf")
SLACK = 20 * 60                 # a camera's clock may be this far out (and an hour ahead: summer time)
NEAR = 8                        # seconds between a camera being told to stop and its clip being written
BLOCK = 8 << 20
DEFAULTS: dict[str, Any] = {
    "card": True,               # look for a camera or card plugged into the Pi
    "auto": True,               # begin by itself when one is plugged in
    "proxies": True,            # bring the camera's proxy files too
    "edit": True,               # make the edit by itself once the footage is in
    "ftp": False,               # take clips the camera sends over Wi-Fi (FTP)
}
INBOX = "wifi"                  # what arrives over Wi-Fi, in the list of cards

try:                            # much the quicker check, if it is installed
    import xxhash

    def _hasher() -> Any:
        return xxhash.xxh64()
    CHECK = "xxh64"
except ImportError:
    def _hasher() -> Any:
        return hashlib.md5()
    CHECK = "md5"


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


def runs(session: Path, lines: Path) -> list[tuple[float, float]]:
    """
    The runs of a recording that have takes in them, as (rolled, stopped)
    by the Pi's clock: from what the cameras were told and said, kept in
    the session file. Empty if no camera was rolled by the prompter.
    """
    found = rolls(session)
    takes = []
    with contextlib.suppress(OSError):
        for line in lines.read_text(encoding="utf-8").splitlines():
            with contextlib.suppress(ValueError):
                at = json.loads(line).get("at")
                if isinstance(at, (int, float)):
                    takes.append(float(at))
    return sorted({run for run in found if any(run[0] - 2 <= at <= run[1] + 5 for at in takes)})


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


def rolls(session: Path) -> list[tuple[float, float]]:
    """Every time a camera was rolled and stopped in a recording, as (rolled, stopped) by the Pi's clock."""
    try:
        events = json.loads(session.read_text(encoding="utf-8")).get("events") or []
    except (OSError, ValueError, AttributeError):
        return []
    found: list[tuple[float, float]] = []
    began: dict[str, float] = {}
    for event in events:
        if not isinstance(event, dict) or not isinstance(event.get("t"), (int, float)):
            continue
        camera, what = str(event.get("camera") or ""), event.get("event")
        if what in ("roll_sent", "recording"):
            began.setdefault(camera, float(event["t"]))
        elif what in ("stopped", "stop_sent") and camera in began:
            found.append((began.pop(camera), float(event["t"])))
    return found


def clock_offset(stops: list[Any], written: list[float], lengths: list[float | None] | None = None) -> float | None:
    """
    How far a camera's clock is ahead of the Pi's, worked out from the
    card: a clip is written when its recording stops, so the right
    offset is the one at which the most stops have a clip written just
    then. Only offsets a clock would have are considered (a whole or
    half hour out for a time zone or summer time, give or take five
    minutes of drift). None if nothing lines up, or two answers do
    equally well.
    stops: when each run stopped, or (rolled, stopped) so that a clip of
    the wrong length (given in `lengths`, beside `written`) has no say.
    """
    votes: dict[int, list[float]] = {}
    for run in stops:
        run = run if isinstance(run, tuple) else (None, run)
        for n, at in enumerate(written):
            if lengths is not None and not fits(run, lengths[n]):
                continue
            d = at - run[1]
            if abs(d) <= 15 * 3600 and abs(d - round(d / 1800) * 1800) <= 300:
                votes.setdefault(round(d / 4), []).append(d)
    if not votes:
        return None

    def weight(key: int) -> int:
        return sum(len(votes.get(k, ())) for k in (key - 1, key, key + 1))
    ranked = sorted(votes, key=lambda k: (-weight(k), abs(k)))
    best = ranked[0]
    if any(weight(k) == weight(best) and abs(k - best) > 2 for k in ranked[1:]):
        return None                         # as likely one as another: not known
    near = [d for k in (best - 1, best, best + 1) for d in votes.get(k, ())]
    return sum(near) / len(near)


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
        found.append((clip, ""))
        sidecar = clip.with_name(clip.stem + "M01.XML")
        if sidecar.is_file():
            found.append((sidecar, ""))
        if proxies and sub.is_dir():
            found.extend((p, "Proxy") for p in sorted(sub.iterdir()) if p.is_file() and p.stem != clip.stem and cameras.root(p.name) == clip.stem)
        if proxies:
            found.extend((p, "Proxy") for p in copies.get(clip, ()))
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


class Footage:
    """
    Watches for a camera or card, and is the ingest stage of the job
    queue.

    Args:
        pipeline: the job queue (this registers itself as its ingest worker)
        folder: where recordings are kept: footage goes in footage_<stamp>/ there
        changed: called (and awaited) when what it shows has changed
    """

    def __init__(self, pipeline: Pipeline, folder: Path | str, changed: Callable[[], Awaitable[None]] | None = None,
                 volumes: Any = None, refresh: Callable[[], Any] | None = None, inbox: Any = None) -> None:
        self.pipeline, self.folder, self.changed = pipeline, Path(folder), changed
        self.refresh = refresh          # brings the queue's jobs up to date with the recordings there are
        self.volumes = volumes or Volumes()
        self.inbox = inbox              # what the camera sends over Wi-Fi (ftpin.Inbox), if that can be had
        self.settings = dict(DEFAULTS)
        self.cards: dict[str, dict[str, Any]] = {}      # dev -> {dev, mount, name, clips, ours, state}
        self.others: set[str] = set()                   # plugged-in drives that are not cards: left alone
        self.problem = ""
        self.sound_only: Callable[[str], bool] = lambda stamp: False    # a recording made with no cameras, by its stamp
        self.every = 3.0
        self._task: asyncio.Future[None] | None = None
        pipeline.register("ingest", self.work)

    def configure(self, settings: dict[str, Any] | None) -> None:
        self.settings = {**DEFAULTS, **{k: bool(v) for k, v in (settings or {}).items() if k in DEFAULTS}}
        (self.pipeline.auto.add if self.settings["edit"] else self.pipeline.auto.discard)("conform")
        if self.inbox is not None:
            if self.settings["ftp"]:
                self.inbox.start()
            else:
                self.inbox.stop()
                self._forget_the_inbox()

    def _forget_the_inbox(self, but: set[str] | None = None) -> None:
        for dev in [d for d, card in self.cards.items() if card.get("inbox") and d not in (but or set())]:
            del self.cards[dev]

    def state(self) -> dict[str, Any]:
        return {**self.settings, "problem": self.problem, "check": CHECK,
                "wifi": self.inbox.state() if self.inbox is not None else None,
                "cards": [{k: v for k, v in card.items() if k not in ("ours", "account", "uuid", "maker")} for card in self.cards.values()]}

    def _look_in_the_inbox(self) -> None:
        """What has come over Wi-Fi is a card like any other, for as long as receiving is on."""
        inbox = self.inbox
        if inbox is None or not self.settings["ftp"] or not inbox.running:
            self._forget_the_inbox()
            return
        found = inbox.cards()
        self._forget_the_inbox({INBOX + key for key, *_ in found})
        for key, where, ident, about, clips in found:
            card = self.cards.setdefault(INBOX + key, {
                "dev": INBOX + key, "mount": str(where), "name": f"{about['name']}, over Wi-Fi" if ident else "Over Wi-Fi",
                "ours": False, "state": "found", "inbox": True, "clips": 0, "account": ident})
            card["clips"] = clips

    def target(self, stamp: str) -> Path:
        return self.folder / f"footage_{stamp}"

    # ------------------------------------------------------------ the cards

    async def scan(self) -> bool:
        """Look at what is plugged in: mount a new card (read-only) and queue its clips. True if anything changed."""
        if not self.settings["card"] and not self.settings["ftp"]:
            return False
        before = json.dumps(self.state(), sort_keys=True)
        self._look_in_the_inbox()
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
        if json.dumps(self.state(), sort_keys=True) == before:
            return False
        if self.changed is not None:
            await self.changed()
        return True

    def wanted(self, stamp: str, card: dict[str, Any]) -> list[tuple[Path, str]]:
        """The files on a card for a recording that are not on the prompter yet."""
        have = (self.pipeline.jobs.get(stamp, {}).get("facts", {}).get("footage") or {})
        return [(path, sub) for path, sub in self.chosen(stamp, card) if self.here(stamp, path, have) is None]

    def chosen(self, stamp: str, card: dict[str, Any]) -> list[tuple[Path, str]]:
        """The files on a card for a recording, here already or not."""
        folder, shot = card_at(card["mount"]), window(self.folder / f"lines_{stamp}.jsonl")
        if folder is None or shot is None:
            return []
        offset = self.offset(folder, stamp)
        stops = runs(self.folder / f"session_{stamp}.json", self.folder / f"lines_{stamp}.jsonl")
        return choose(folder, shot, self.settings["proxies"], stops, offset)

    def here(self, stamp: str, path: Path, have: dict[str, Any]) -> dict[str, Any] | None:
        """What is noted of a clip if it is among a recording's footage: the clip itself, not only one of its name."""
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
        if stamp is not None:
            own = self._offset(clips, [self.folder / f"session_{stamp}.json"])
            if own is not None:
                return own
        return self._offset(clips, list(self.folder.glob("session_*.json")))

    def _offset(self, clips: Path, sessions: list[Path]) -> float | None:
        stops: list[tuple[float, float]] = []
        for session in sessions:
            stops += rolls(session)
        try:
            files, _copies, alone = sorted_out(clips)
            if not files and (clips.parent / "SUB").is_dir():
                # Only proxies (sent over Wi-Fi): they are written when their clips are
                alone = [p for p in (clips.parent / "SUB").iterdir() if p.suffix.lower() in VIDEO]
            whole = recordings(files or alone, clip_seconds)
            written = [max(p.stat().st_mtime for p in parts) for parts in whole]
        except OSError:
            return None
        return clock_offset(stops, written, [whole_seconds(parts) for parts in whole])

    def queue(self, dev: str) -> list[str]:
        """Ask for the ingest of every recording with clips on a card that are not here yet. Returns their stamps."""
        card, asked = self.cards[dev], []
        if self.refresh is not None:
            self.refresh()
        for stamp in sorted(self.pipeline.jobs):
            stage = self.pipeline.jobs[stamp]["stages"]["ingest"]
            if stage["state"] == "failed" or (stage["state"] == "waiting" and stage["asked"]):
                continue                    # a failure waits for Retry; one already queued needs no asking
            if self.wanted(stamp, card) and not self.pipeline.ask(stamp, "ingest"):
                asked.append(stamp)
        card["state"] = "queued" if asked else card["state"] if card["state"] == "queued" else "safe"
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

    async def work(self, job: dict[str, Any], queue: Pipeline) -> str:
        """The ingest stage: this recording's clips, from every card plugged in."""
        if self.sound_only(job["stamp"]):
            raise Skip("Sound only: no footage to copy")
        await self.scan()
        if not self.cards:
            raise RuntimeError("Plug in the camera (USB, Mass Storage) or its card, then try again")
        if all(card.get("inbox") and not card["clips"] for card in self.cards.values()) and not job.get("facts", {}).get("footage"):
            # Not a failure: it is filed by itself when the camera sends it
            raise Skip("Nothing has arrived from the camera over Wi-Fi yet")
        stamp = job["stamp"]
        if window(self.folder / f"lines_{stamp}.jsonl") is None:
            raise Skip("No takes in this recording")
        have: dict[str, Any] = job.setdefault("facts", {}).setdefault("footage", {})
        todo = [(card, path, sub) for card in list(self.cards.values()) for path, sub in self.wanted(stamp, card)]
        if not todo:
            if have:
                return self._summary(have)
            raise Skip("No clips of this recording on the card")
        total = sum(path.stat().st_size for _card, path, _sub in todo)
        free = shutil.disk_usage(self.folder).free
        if total + 1e9 > free:
            raise RuntimeError(f"Not enough room: the clips are {total / 1e9:.1f} GB and {free / 1e9:.1f} GB is free")
        done = 0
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
        try:
            for n, (card, path, sub) in enumerate(todo, 1):
                card["state"] = "copying"
                label = f"Copying {n} of {len(todo)}, {total / 1e9:.1f} GB"

                async def between(size: int, label: str = label) -> None:
                    nonlocal done
                    done += size
                    # Each byte is copied, then read back: two passes over the total
                    queue.report(job, "ingest", done / (2 * total) if total else 1.0, label)
                    await queue.clear()         # Start was pressed: wait for Stop
                clip, name = self._clip_of(card, path), kept_as(path)
                if clip not in where:
                    where[clip] = await asyncio.to_thread(self._folder_for, stamp, card, clips[clip], have)
                folder, camera = where[clip]
                before = path.stat()
                check = await copy_checked(path, self.target(stamp) / folder / sub / name, between)
                have[f"{folder}/{name}" if folder else name] = {
                    "size": before.st_size, CHECK: check, "from": card["name"], "folder": sub, "proxy": sub == "Proxy",
                    "in": folder, "camera": camera}
                if card.get("inbox"):
                    now = path.stat()
                    if (now.st_size, now.st_mtime_ns) == (before.st_size, before.st_mtime_ns):
                        path.unlink(missing_ok=True)    # checked and filed: it need not lie in the inbox too
                queue.save()
            self._proxies_aside(stamp, have)
        finally:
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
        return self._summary(have)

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

    @staticmethod
    def _summary(have: dict[str, Any]) -> str:
        clips = sum(1 for name, about in have.items() if not about["proxy"] and Path(name).suffix.lower() in CLIPS)
        proxies = sum(1 for about in have.values() if about["proxy"])
        size = sum(about["size"] for about in have.values())
        return (f"{clips} clip{'' if clips == 1 else 's'}" + (f" and {proxies} prox{'y' if proxies == 1 else 'ies'}" if proxies else "") +
                f", {size / 1e9:.1f} GB, all checked" + (f". {raw}" if (raw := raw_said([Path(name) for name in have])) else ""))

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
