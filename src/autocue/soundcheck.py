"""
Room tone and the sound check (HANDOVER-sound.md, Part C).

Room tone: five seconds of the room with nobody speaking, recorded on
its own ("Record room tone") or as the first part of a sound check. The
latest is kept as `roomtone.wav` (with a `.json` note) in the takes
folder, and copied into each recording's sound folder when its first run
begins, if it was made in the last ROOM_KEEP hours: it goes to the editor
with the raw files, for laying under cuts.

The sound check: the room tone, then the reader reads one line (the
script's first, or a stock line) and presses Done. The line is then
measured (speech and noise, peaks, steady tones) and cleaned with the
current settings, and the screens can play it raw and clean, and
enhanced online when asked (Auphonic charges at least three minutes of
credit for any file, so only on request). Its recordings are not takes
and belong to no recording.

The mic is recorded by the main loop (`want_path` says what to record
into; `started` and `ended` are called as it opens and closes the file),
the same way a run's master is recorded, so nothing here touches the
sound card itself.
"""

from __future__ import annotations

import asyncio
import json
import math
import shutil
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import numpy as np

from .wavs import read_wav, wav_info

ROOM_S = 5.0            # the room tone's length
SETTLE_S = 0.3          # the first moment after the mic opens is left out of the room tone
LINE_MOST_S = 30.0      # a test line ends by itself after this, Done or not
ROOM_KEEP = 12 * 3600   # a room tone older than this is from another place or day: not copied into a recording
STOCK_LINE = "The quick brown fox jumps over the lazy dog, and then the morning news begins."

# The warnings, as the handover gives them
QUIET_SPEECH = -24.0    # speech under this (dBFS, its loud moments) wants the mic turned up
TARGET_SPEECH = -18.0   # what "turn it up about N dB" aims for
GOOD = (-18.0, -6.0)    # where the peaks of a voice should be: marked on the Sound page, and never called quiet
PEAK_AIM = -8.0         # turned up no further than this for its loudest moment, or the next read is too loud
NOISY_GAP = 30.0        # less than this between speech and noise is a noisy room
HOT_PEAK = -3.0         # peaks over this: too loud
GAIN_MOST = 24.0        # the most the prompter's own gain can be, in decibels
HUM = "Turn the mic away from the computer or fan. Cleaning takes some of it out, but not all"
NO_SPEECH = 6.0         # the line less than this over the room: no speech at all


def db(power: float) -> float:
    return round(10 * math.log10(power), 1) if power > 1e-12 else -120.0


def levels(path: Path, skip: float = 0.0) -> dict[str, Any]:
    """A file's noise and speech (dBFS: the quiet and loud tenths of a second), its average and its highest peak."""
    rate, _ = wav_info(path)
    _, x = read_wav(path, skip, 600.0)
    if not rate or not len(x):
        return {"seconds": 0.0, "floor": None, "speech": None, "average": None, "peak": None}
    step = max(1, rate // 10)
    whole = len(x) // step * step
    power = (x[:whole].astype(np.float64).reshape(-1, step) ** 2).mean(axis=1) if whole else np.zeros(0)
    heard = power[power > 1e-12]
    peak = float(np.abs(x).max())
    out: dict[str, Any] = {"seconds": round(len(x) / rate, 2), "floor": None, "speech": None,
                           "average": db(float(power.mean())) if len(power) else None,
                           "peak": round(20 * math.log10(peak), 1) if peak > 1e-6 else -120.0}
    if len(heard):
        tenths = 10 * np.log10(heard)
        out["floor"] = round(float(np.percentile(tenths, 10)), 1)
        out["speech"] = round(float(np.percentile(tenths, 95)), 1)
    return out


def how_much_up(speech: float | None, peak: float | None) -> int:
    """How many decibels louder a voice should be, or 0. One whose peaks are where the Sound page wants them is loud enough."""
    if speech is None or speech >= QUIET_SPEECH or (peak is not None and peak >= GOOD[0]):
        return 0
    return max(0, round(min(TARGET_SPEECH - speech, PEAK_AIM - peak if peak is not None else GAIN_MOST)))


def warnings(room: dict[str, Any] | None, line: dict[str, Any], tones: list[float]) -> list[str]:
    """What the reader is told after a sound check, plainly. Nothing when all is well."""
    out = []
    speech, peak = line.get("speech"), line.get("peak")
    floor = room["average"] if room and room.get("average") is not None else line.get("floor")
    if speech is None or (room and room.get("average") is not None and speech - room["average"] < NO_SPEECH):
        # The line is no louder than the room: nobody spoke, or the mic is off or muted
        return ["No speech was heard. Is the mic on, and was the line read?"]
    if up := how_much_up(speech, peak):
        out.append(f"Turn the mic up about {up} dB")
    if peak is not None and peak > HOT_PEAK:
        out.append("Too loud: turn the mic down")
    if speech is not None and floor is not None and speech - floor < NOISY_GAP:
        out.append("The room is noisy. Is something running near the mic?")
    for hz in tones[:3]:
        out.append(f"A hum or fan at {round(hz)} Hz")
    return out


def verdict(result: dict[str, Any], warned: list[str] | None = None) -> dict[str, Any] | None:
    """
    The one thing to say about a test, and the one thing to do about it:
    {good, say, do, gain}. The worst comes first; the rest waits for the
    next test. `gain` is how many decibels would put a quiet voice right.
    """
    line, room = result.get("line"), result.get("room")
    if not line:
        return None
    warned = result.get("warnings") or [] if warned is None else warned
    speech, tones = line.get("speech"), result.get("tones") or []

    def said(start: str) -> bool:
        return any(w.startswith(start) for w in warned)
    if said("No speech"):
        return {"good": False, "say": "I couldn't hear you", "do": "Check the microphone is on and near you, then test again", "gain": 0}
    if said("Too loud"):
        return {"good": False, "say": "You're too loud", "do": "Turn the input level down, or move back a little", "gain": 0}
    if said("Turn the mic up"):
        more = min(int(GAIN_MOST), max(1, how_much_up(speech, line.get("peak"))))
        return {"good": False, "say": "You're too quiet", "do": "Move closer, or turn the input level up, then test again", "gain": more}
    if said("The room is noisy"):
        if tones:
            return {"good": False, "say": "Your room is noisy, with a steady hum", "do": HUM, "gain": 0}
        return {"good": False, "say": "Your room is noisy", "do": "Turn the mic away from the noise, switch it off, or move closer to the mic", "gain": 0}
    if tones:
        return {"good": False, "say": "There's a steady hum", "do": HUM, "gain": 0}
    return {"good": True, "say": "Your sound is good", "do": "Nothing to change" if room else "Nothing to change. Listen to it below", "gain": 0}


class SoundCheck:
    """
    One sound check (or room tone) at a time. `phase`: idle, room, line,
    cleaning, done or failed. `folder` is where its files go
    (`<takes>/soundcheck`); `room_file` is the room tone kept between
    checks.
    """

    def __init__(self, folder: Path, room_file: Path, changed: Callable[[], Awaitable[None]] | None = None) -> None:
        self.folder, self.room_file, self.changed = Path(folder), Path(room_file), changed
        self.phase = "idle"
        self.only_room = False
        self.line_text = ""
        self.result: dict[str, Any] = {}
        self.problem = ""
        self.until = 0.0            # when the phase under way ends by itself (time.monotonic)
        self.made = 0.0             # when the files were last made (for the pages to fetch them fresh)
        self.enhancing = False
        self._recording: Path | None = None
        self._tape: Any = None
        self._task: asyncio.Task[None] | None = None
        self._work: asyncio.Task[None] | None = None

    # ------------------------------------------------------------ the mic

    def want_path(self) -> Path | None:
        """What the main loop should be recording the mic into now, or None."""
        return self._recording

    def started(self, tape: Any) -> None:
        self._tape = tape

    def ended(self, tape: Any) -> None:
        if tape is self._tape:
            self._tape = None

    def recording(self) -> bool:
        return self._recording is not None

    # ------------------------------------------------------------ steps

    def file(self, kind: str) -> Path:
        return self.folder / {"room": "room.wav", "raw": "line.wav", "clean": "line_clean.wav",
                              "enhanced": "line_enhanced.wav"}[kind]

    def busy(self) -> bool:
        return self.phase in ("room", "line", "cleaning") or self.enhancing

    async def begin(self, line: str = "", only_room: bool = False) -> None:
        """Start: the room tone first (Quiet please), then the line unless only the room was asked for."""
        await self.cancel()
        self.folder.mkdir(parents=True, exist_ok=True)
        for kind in ("room", "raw", "clean", "enhanced"):
            self.file(kind).unlink(missing_ok=True)
        self.only_room, self.line_text = only_room, (line.strip() or STOCK_LINE)[:300]
        self.result, self.problem = {}, ""
        self._go("room", self.file("room"), ROOM_S + SETTLE_S)
        self._task = asyncio.create_task(self._timer())
        await self._tell()

    def _go(self, phase: str, path: Path | None, seconds: float) -> None:
        self.phase, self._recording = phase, path
        self.until = time.monotonic() + seconds

    async def _timer(self) -> None:
        try:
            while self.phase in ("room", "line"):
                await asyncio.sleep(0.1)
                if time.monotonic() >= self.until:
                    await self.next()
        except asyncio.CancelledError:
            pass

    async def next(self) -> None:
        """The room tone is done (or the reader pressed Done on the line): on to the next step."""
        if self.phase == "room":
            await self._stopped()
            if self.only_room:
                await self._keep_room()
                self.phase = "done"
                await self._tell()
                return
            self._go("line", self.file("raw"), LINE_MOST_S)
            await self._tell()
        elif self.phase == "line":
            await self._stopped()
            self.phase = "cleaning"
            await self._tell()
            self._work = asyncio.create_task(self._finish())

    async def _stopped(self) -> None:
        """Ask the main loop to close the file, and wait (a little) until it has."""
        self._recording = None
        for _ in range(40):
            if self._tape is None:
                break
            await asyncio.sleep(0.05)

    def abandon(self) -> None:
        """A read began: the check stops where it is, with nothing kept (the screens hear at the next change)."""
        if self._task is not None and not self._task.done():
            self._task.cancel()
        self._recording, self._tape = None, None
        if self.phase in ("room", "line"):
            self.phase, self.problem = "failed", "A read began, so the sound check stopped"

    async def lost(self) -> None:
        """The microphone went in the middle: the test stops there and says so."""
        if self.phase not in ("room", "line"):
            return
        if self._task is not None and not self._task.done():
            self._task.cancel()
        self._recording, self._tape = None, None
        self.phase, self.problem = "failed", "The microphone was unplugged. Plug it in and test again"
        await self._tell()

    async def cancel(self) -> None:
        if self._task is not None and not self._task.done() and self._task is not asyncio.current_task():
            self._task.cancel()
        self._recording = None
        if self.phase in ("room", "line", "cleaning"):
            await self._stopped()
            self.phase = "idle"
            await self._tell()

    async def _keep_room(self) -> None:
        """The room tone just recorded becomes the one kept (without its first moment), with a note."""
        room = self.file("room")
        rate, seconds = wav_info(room)
        if not rate or seconds < 1.0:
            self.problem = "No sound came from the mic"
            return
        await asyncio.to_thread(trim_start, room, self.room_file, SETTLE_S)
        found = levels(self.room_file)
        self.room_file.with_suffix(".json").write_text(json.dumps({"made": time.time(), **found}), encoding="utf-8")
        self.result["room"] = found
        if self.room_kept is not None:
            self.room_kept()

    async def _finish(self) -> None:
        try:
            await self._keep_room()
            line = self.file("raw")
            if not line.is_file() or wav_info(line)[1] < 0.5:
                raise RuntimeError("No sound came from the mic")
            self.result["line"] = levels(line)
            from .cleaning import survey
            from .finding import find_tones
            room = self.room_file if self.room_file.is_file() else line
            look = await asyncio.to_thread(survey, room)
            tones = await asyncio.to_thread(find_tones, room, look) if look.get("frames") else []
            self.result["tones"] = [round(t, 1) for t in tones]
            self.result["warnings"] = warnings(self.result.get("room"), self.result["line"], tones)
            await self.reclean()
        except Exception as e:  # noqa: BLE001 - shown to the reader as it is
            self.phase, self.problem = "failed", str(e)[:200]
            await self._tell()

    # ------------------------------------------------------------ cleaning it

    clean_fn: Callable[..., Awaitable[dict[str, Any]]] | None = None      # cleaning.clean, given by the server
    room_kept: Callable[[], None] | None = None                          # told when a room tone is kept (the profile takes it)
    settings_fn: Callable[[], dict[str, Any]] | None = None
    enhancer: Any = None

    async def reclean(self) -> None:
        """Clean the line again with the settings as they are now (quick: a few seconds of sound)."""
        line = self.file("raw")
        if not line.is_file() or self.clean_fn is None or self.settings_fn is None:
            return
        self.phase = "cleaning"
        await self._tell()
        try:
            settings = dict(self.settings_fn())
            report = await self.clean_fn(line, self.file("clean"), settings)
            self.result["clean"] = {**{k: v for k, v in levels(self.file("clean")).items() if k in ("speech", "floor", "peak")},
                                    "preset": settings.get("preset"), "engine": report.get("engine")}
            self.phase = "done"
        except Exception as e:  # noqa: BLE001
            self.phase, self.problem = "failed", f"Cleaning failed: {str(e)[:160]}"
        self.made = time.time()
        await self._tell()

    async def enhance(self) -> None:
        """The enhanced version of the line, online. Asked for by hand: it uses credit."""
        line = self.file("raw")
        if self.enhancer is None or not line.is_file() or self.enhancing:
            return
        self.enhancing, self.problem = True, ""
        await self._tell()
        try:
            problem = await self.enhancer.check()
            if problem:
                raise RuntimeError(problem)
            settings = dict(self.settings_fn()) if self.settings_fn else {}
            await self.enhancer.enhance(line, self.file("enhanced"), settings, lambda *_: None)
            self.result["enhanced"] = {k: v for k, v in levels(self.file("enhanced")).items() if k in ("speech", "floor", "peak")}
        except Exception as e:  # noqa: BLE001
            self.problem = f"Enhancing failed: {str(e)[:160]}"
        self.enhancing = False
        self.made = time.time()
        await self._tell()

    # ------------------------------------------------------------ for the screens

    def state(self) -> dict[str, Any]:
        left = max(0.0, self.until - time.monotonic()) if self.phase in ("room", "line") else 0.0
        have = {k: self.file(k).is_file() for k in ("raw", "clean", "enhanced")} if self.phase in ("done", "failed", "cleaning") else {}
        return {"phase": self.phase, "onlyRoom": self.only_room, "line": self.line_text, "left": round(left, 1),
                "result": self.result, "problem": self.problem, "verdict": verdict(self.result), "have": have, "made": self.made,
                "enhancing": self.enhancing, "room": room_note(self.room_file)}

    async def _tell(self) -> None:
        if self.changed is not None:
            await self.changed()


def room_note(room_file: Path) -> dict[str, Any] | None:
    """The room tone kept: when it was made and how loud it is, or None."""
    try:
        note = json.loads(Path(room_file).with_suffix(".json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not Path(room_file).is_file():
        return None
    return {"made": note.get("made"), "floor": note.get("average"), "seconds": note.get("seconds"),
            "fresh": time.time() - float(note.get("made") or 0) <= ROOM_KEEP}


def trim_start(src: Path, dst: Path, seconds: float) -> None:
    """A copy of a WAV without its first `seconds`, at the same rate and depth (24-bit)."""
    from .wavs import wav_header
    rate, _ = wav_info(src)
    _, x = read_wav(src, seconds, 600.0)
    part = Path(dst).with_suffix(".part")
    with open(part, "wb") as f:
        f.write(wav_header(rate, len(x), 1, 24))
        whole = np.round(np.clip(x, -1, 1 - 1 / 8388608) * 8388607).astype("<i4")
        f.write(whole.view(np.uint8).reshape(-1, 4)[:, :3].tobytes())
    part.replace(dst)


def copy_room(room_file: Path, folder: Path) -> Path | None:
    """The room tone into a recording's sound folder, if one was made lately and it is not there already."""
    note = room_note(room_file)
    target = Path(folder) / "roomtone.wav"
    if note is None or not note["fresh"] or target.exists():
        return None
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(room_file, target)
    return target
