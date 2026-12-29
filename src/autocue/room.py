"""
Several people in one room, each with a microphone of their own: Studio's podcasts.

One device is opened with all its inputs (an audio interface, or a
wireless receiver that gives each transmitter its own channel), so
every microphone is on the same clock and they stay in step by
themselves. Each person's is kept as a file of its own. Who is talking
is worked out from how loud each one is, and Multicam's Auto is told
which camera that is.

It never runs beside a read: one microphone opens for one program, and
for one part of this program, only.
"""

from __future__ import annotations

import contextlib
import logging
import queue
import re
import time
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np

from .audio import AudioCapture, MasterTape, base_name, find_input, hold_devices, input_devices

logger = logging.getLogger(__name__)

MOST = 8                # people
KEPT = 30.0             # seconds it stays open with nobody asking after it, when nothing is recorded
BITS = 24
GONE = 2.0              # seconds with no sound from the device: it was unplugged
AGAIN = 2.0             # seconds between tries to open it again


class Refused(ValueError):
    """Why not, in words for the person."""


# ------------------------------------------------------------ who is talking

FLOOR_OVER = 30.0       # seconds of loudness that a microphone's own quiet is taken from
FLOOR_LEAST = -65.0     # dB: a gated microphone is digital silence, which would make every other sound look loud
SPEAKS = 12.0           # dB above its quiet: somebody speaks
CLEAR = 3.0             # dB a microphone must be ahead by to count as the one: the others hear that person too
TAKES_OVER = 0.6        # seconds somebody has to lead before they are the one talking: a laugh or a "yes" isn't enough
TOGETHER_OVER = 4.0     # seconds looked back over for two people talking at once
TOGETHER = 0.3          # and the share of that time each of them has to lead
SMOOTH = 0.35           # how much of a new loudness counts at once


class Talker:
    """
    Which of several microphones the person talking is at. Everybody is
    heard by every microphone, only fainter, so each is measured above
    its own quiet (which also evens out how far each is turned up) and
    the one furthest above it is theirs.
    """

    def __init__(self, count: int) -> None:
        self.count = count
        self.who: int | None = None         # who talks, or talked last
        self.speaking = False
        self.together = False
        self.quiet_since = 0.0
        self._past: deque[tuple[float, list[float]]] = deque()
        self._smooth: list[float] | None = None
        self._leads: deque[tuple[float, int | None]] = deque()
        self._rival: tuple[int, float] | None = None        # who leads now, and since when

    def note(self, levels: list[float], now: float) -> None:
        """How loud each microphone is now, in dB."""
        self._past.append((now, levels))
        while now - self._past[0][0] > FLOOR_OVER:
            self._past.popleft()
        self._smooth = list(levels) if self._smooth is None else [a + SMOOTH * (b - a) for a, b in zip(self._smooth, levels, strict=False)]
        floors = np.maximum(np.percentile([one for _, one in self._past], 5, axis=0), FLOOR_LEAST)
        above = [float(level - floor) for level, floor in zip(self._smooth, floors, strict=False)]
        order = sorted(range(self.count), key=lambda i: -above[i])
        first = order[0]
        was, self.speaking = self.speaking, above[first] >= SPEAKS
        if was and not self.speaking:
            self.quiet_since = now
        clear = self.speaking and (self.count == 1 or above[first] - above[order[1]] >= CLEAR)
        lead = first if clear else None
        self._leads.append((now, lead))
        while now - self._leads[0][0] > TOGETHER_OVER:
            self._leads.popleft()
        shares = [sum(1 for _, one in self._leads if one == i) / len(self._leads) for i in range(self.count)]
        self.together = now - self._leads[0][0] >= TOGETHER_OVER * 0.9 and sum(share >= TOGETHER for share in shares) >= 2
        if lead is None or lead == self.who:
            self._rival = None if lead == self.who else self._rival
            return
        if self._rival is None or self._rival[0] != lead:
            self._rival = (lead, now)
        if now - self._rival[1] >= TAKES_OVER:
            self.who, self._rival = lead, None


# ------------------------------------------------------------ the microphones

class RoomCapture(AudioCapture):
    """A device with every input that is needed open, and a tape for each person."""

    def __init__(self, device: int | None, channels: list[int]) -> None:
        super().__init__(device=device, channel=max(channels), full=True)
        self.wanted = channels
        self.tapes: list[MasterTape] = []

    def _audio_callback(self, indata: Any, frames: int, time: Any, status: Any) -> None:
        """As for one microphone, and each tape takes its own channel out of the block."""
        super()._audio_callback(indata, frames, time, status)
        tapes = self.tapes
        if tapes:
            block = bytes(indata)
            for tape in tapes:
                tape.add(self.last_callback, block)

    def loudness(self) -> list[tuple[float, list[float], list[bool]]]:
        """The blocks since the last look: (when, dB of each person's channel, whether it was too loud)."""
        out = []
        while True:
            try:
                when, raw = self.audio_queue.get_nowait()
            except queue.Empty:
                return out
            samples = np.frombuffer(raw, dtype=self.dtype)
            sound = samples[:len(samples) - len(samples) % self.channels].reshape(-1, self.channels)[:, [c - 1 for c in self.wanted]].astype(np.float32)
            if not len(sound):
                continue
            if self.dtype == np.int16:
                sound /= 32768.0
            power = 10 * np.log10(np.mean(sound * sound, axis=0) + 1e-10)
            out.append((when, [float(p) for p in power], [bool(p) for p in np.abs(sound).max(axis=0) >= 0.99]))


def file_name(name: str) -> str:
    """A person's name as a folder and a file can have it."""
    clean = " ".join(re.sub(r'[<>:"/\\|?*.\x00-\x1f]', " ", name).split())[:40].strip()
    return f"{clean or 'Someone'} mic"


def people_of(said: Any) -> list[dict[str, Any]]:
    """[{name, channel, camera?}], checked. Raises Refused."""
    if not isinstance(said, list) or not 1 <= len(said) <= MOST:
        raise Refused(f"There can be from 1 to {MOST} people")
    out: list[dict[str, Any]] = []
    for one in said:
        if not isinstance(one, dict):
            raise Refused("That wasn't understood")
        name, channel = " ".join(str(one.get("name") or "").split())[:40], one.get("channel")
        if not name:
            raise Refused("Everyone needs a name")
        if isinstance(channel, bool) or not isinstance(channel, int) or not 1 <= channel <= 64:
            raise Refused(f"Choose a microphone for {name}")
        if any(p["channel"] == channel for p in out):
            raise Refused(f"{name} has the same microphone as {next(p['name'] for p in out if p['channel'] == channel)}")
        folder, n = file_name(name), 2
        while any(p["folder"].casefold() == folder.casefold() for p in out):
            folder, n = f"{file_name(name)} {n}", n + 1
        out.append({"name": name, "channel": channel, "camera": str(one.get("camera") or "")[:64], "folder": folder})
    return out


class Room:
    """The one room there can be. Every call comes from the server's own thread, as every PortAudio call must."""

    def __init__(self) -> None:
        self.device = ""
        self.people: list[dict[str, Any]] = []
        self.wide = ""                      # the camera for when two talk at once
        self.mics: RoomCapture | None = None
        self.talker = Talker(1)
        self.problem = ""
        self.recording: dict[str, Any] | None = None
        self.files: list[dict[str, Any]] = []       # what this take has made so far
        self._levels: list[float] = []
        self._clipped: list[float] = []
        self._asked = 0.0
        self._next_try = 0.0

    @property
    def on(self) -> bool:
        """The microphones are the room's: nothing else here may open them."""
        return bool(self.people)

    def open(self, device: str, people: Any, wide: str = "") -> None:
        """Listen to these people on this device. Raises Refused. The same ones again change nothing but the names and cameras."""
        checked = people_of(people)
        channels = [p["channel"] for p in checked]
        same = self.mics is not None and base_name(device) == base_name(self.device) and channels == [p["channel"] for p in self.people]
        if self.recording and not same:
            raise Refused("Stop recording before you change the microphones")
        if self.recording:          # the files have the names they began with
            checked = [{**new, "folder": old["folder"]} for new, old in zip(checked, self.people, strict=False)]
        if not same:
            self.close()
        self.device, self.people, self.wide, self._asked = device, checked, wide, time.monotonic()
        if same:
            return
        try:
            self._start()
        except Refused:
            self.close()
            raise

    def _start(self) -> None:
        devices = input_devices()
        index = find_input(self.device, devices)
        if index is None:
            raise Refused(f"{base_name(self.device) or 'That microphone'} isn't connected")
        inputs, channels = next(d["channels"] for d in devices if d["index"] == index), [p["channel"] for p in self.people]
        if max(channels) > inputs:
            raise Refused(f"{base_name(self.device)} has {inputs} input{'' if inputs == 1 else 's'} only")
        mics = RoomCapture(index, channels)
        try:
            mics.start()
        except Exception as e:  # noqa: BLE001 - PortAudio errors vary
            logger.warning("The room's microphones: %s", e)
            raise Refused(f"{base_name(self.device)} couldn't be opened. Is another program using it?") from e
        self.mics, self.problem = mics, ""
        hold_devices(True)
        self.talker = Talker(len(channels))
        self._levels, self._clipped = [-100.0] * len(channels), [0.0] * len(channels)

    def _stop_mics(self) -> None:
        mics, self.mics = self.mics, None
        if mics is not None:
            mics.stop()
            hold_devices(False)

    def record(self, folder: str, take: int) -> float:
        """A file for each person in the shoot's folder, from now on. Returns when it began (seconds since 1970). Raises Refused."""
        root = Path(folder)
        if self.mics is None or not self.mics.is_alive():
            raise Refused(self.problem or "The microphones aren't on")
        if self.recording:
            raise Refused("It's recording already")
        if not root.is_absolute() or not root.is_dir():
            raise Refused("The folder for the recording isn't there")
        self.files = []
        self.recording = {"folder": root, "take": max(1, int(take)), "part": 0, "at": time.time()}
        try:
            self._tapes()
        except OSError as e:
            self.recording = None
            raise Refused(f"The recording couldn't be begun ({e.strerror or e})") from e
        return float(self.recording["at"])

    def _tapes(self) -> None:
        """Begins a file for each person: all of them, or none."""
        assert self.mics is not None and self.recording is not None
        self.recording["part"] += 1
        made: list[MasterTape] = []
        try:
            for person in self.people:
                base, part = f"{person['folder']} {self.recording['take']}", self.recording["part"]
                path = self.recording["folder"] / person["folder"] / (f"{base}.wav" if part == 1 else f"{base} part {part}.wav")
                while path.exists():
                    part += 1
                    path = path.with_name(f"{base} part {part}.wav")
                made.append(MasterTape(path, self.mics.rate, self.mics.channels, self.mics.dtype,
                                       person["channel"] if self.mics.channels > 1 else None, BITS))
        except OSError:
            for tape in made:
                tape.close()
                with contextlib.suppress(OSError):
                    tape.path.unlink()
            raise
        self.mics.tapes = made          # all at once, so that all of them begin with the same block

    def _end_tapes(self) -> None:
        """Finishes the files and notes what they are."""
        if self.mics is None or self.recording is None:
            return
        tapes, self.mics.tapes = self.mics.tapes, []
        off = time.time() - time.monotonic()
        for person, tape in zip(self.people, tapes, strict=False):
            seconds = tape.close()
            began = tape.began
            self.files.append({"name": person["name"], "file": tape.path.relative_to(self.recording["folder"]).as_posix(), "seconds": round(seconds, 3),
                               "started": round(began + off, 3) if began is not None else self.recording["at"], "problem": tape.failed})

    def stop(self) -> list[dict[str, Any]]:
        """Stops recording; the microphones stay on. Returns the files."""
        if self.recording:
            self._end_tapes()
            self.recording = None
        self._asked = time.monotonic()
        return self.files

    def close(self) -> None:
        self.stop()
        self._stop_mics()
        self.people, self.device, self.wide, self.problem = [], "", "", ""

    def step(self, now: float | None = None) -> None:
        """Every tenth of a second: how loud everyone is, and whether the device is still there."""
        now = time.monotonic() if now is None else now
        if not self.on:
            return
        if not self.recording and now - self._asked > KEPT:
            self.close()
            return
        if self.mics is not None and not self.mics.is_alive(GONE):
            logger.warning("The room's microphones stopped sending sound")
            self._end_tapes()       # what there is of it is whole
            self._stop_mics()
            self.problem, self._next_try = f"{base_name(self.device)} has stopped sending sound. Check its cable.", now + AGAIN
        if self.mics is None:
            if now >= self._next_try:
                self._next_try = now + AGAIN
                self._come_back()
            return
        for when, levels, loud in self.mics.loudness():
            self._levels = levels
            self._clipped = [when if hot else before for hot, before in zip(loud, self._clipped, strict=False)]
            self.talker.note(levels, when)
        if self.recording and not self.problem:
            self.problem = next((f"{p['name']}'s sound can't be saved ({t.failed})" for p, t in zip(self.people, self.mics.tapes, strict=False) if t.failed), "")

    def _come_back(self) -> None:
        """Opens the device again after it was unplugged, and goes on recording in a new file."""
        from .audio import rescan_devices
        said = self.problem
        with contextlib.suppress(Exception):
            rescan_devices()
        try:
            self._start()
            if self.recording:
                self._tapes()
        except (Refused, OSError):
            self._stop_mics()
            self.problem = said

    def cameras(self) -> dict[str, str]:
        """For multicam's Auto: `camera`, the one of whoever is talking (the wide one while two do), and `wide`. Empty when it isn't known."""
        if self.mics is None or self.talker.who is None:
            return {}
        both = self.talker.together and self.wide
        camera = self.wide if both else self.people[self.talker.who]["camera"] or self.wide
        return {} if not camera else {"camera": camera, **({"wide": self.wide} if self.wide else {})}

    def loudest(self) -> dict[str, Any]:
        """For the level meters (server.level): whoever is loudest now."""
        now, live = time.monotonic(), self.mics is not None
        level = float(max(self._levels, default=-100.0)) if live else -100.0
        hot = live and any(now - at < 2.0 for at in self._clipped)
        return {"open": live, "now": level, "average": level, "peak": level, "clipping": hot, "missing": not live, "lent": False,
                "state": "Too loud" if hot else "Working" if live else "No sound", "say": self.problem}

    def state(self, renew: bool = False) -> dict[str, Any]:
        """For Studio's page. renew: somebody still needs it open."""
        now = time.monotonic()
        if renew:
            self._asked = now
        talks = self.talker if self.mics is not None else None
        people = [{"name": p["name"], "channel": p["channel"], "camera": p["camera"],
                   "level": round(self._levels[i]) if self.mics is not None else None,
                   "too_loud": self.mics is not None and now - self._clipped[i] < 2.0,
                   "talking": bool(talks and talks.speaking and talks.who == i)} for i, p in enumerate(self.people)]
        rec = self.recording
        return {"on": self.on, "device": self.device, "people": people, "together": bool(talks and talks.speaking and talks.together),
                "problem": self.problem, "recording": None if rec is None else
                {"at": round(rec["at"], 3), "since": datetime.fromtimestamp(rec["at"]).astimezone().isoformat(timespec="seconds"), "take": rec["take"]}}
