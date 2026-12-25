"""
Comparing how hard a recording's sound is cleaned, before choosing (the user,
2026-12-22): about 15 seconds of the recording itself, at each strength and
all as loud as each other, to switch between while it plays. Nothing of
the recording is changed for it; the whole of it is only cleaned once a
strength is chosen (Cleaner.settings_for).

A sample is made by the same code, with the same settings, as the whole
clean, so it is what the recording would get. Where the whole recording
is already cleaned that way, or enhanced, the sample is cut from it.

One set at a time, in a folder of its own beside the recordings, thrown
away when the comparing ends. It is made only while nothing else is
going on: it stops for a read, a recording, a copy or an edit, and goes
again after.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import shutil
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import numpy as np

from .cleaning import NOISE_LEVELS, Cleaner, clean_path, is_clean, note_of, wav_power
from .finding import find_tones
from .pipeline import in_background
from .wavs import read_wav, wav_header, wav_info

logger = logging.getLogger(__name__)

SECONDS = 15.0
STRENGTHS = ("very_gentle", "gentle", "standard")
KINDS = ("raw", *STRENGTHS, "enhanced")
LOUDEST = -16.0         # dB: the speech in every sample is this loud, or as near as the peakiest of them allows
PEAK = 0.95
KEEP = 20 * 60.0        # seconds a set is kept if nobody says the comparing is over (a phone that went to sleep)


def best_stretch(path: Path, words: list[tuple[float, float]] | None, seconds: float = SECONDS) -> float:
    """Where to start: the stretch with the most talking in it, by the words if they are known, else by the level."""
    rate, long = wav_info(path)
    if long <= seconds or not rate:
        return 0.0
    step = max(1, rate // 10)
    power = wav_power(path, step)
    talk = np.zeros(len(power))
    if words:
        for a, b in words:
            talk[int(a * 10):int(np.ceil(b * 10))] = 1.0
    if not talk.any():
        db = 10 * np.log10(np.maximum(power, 1e-12))
        low, high = np.percentile(db, 10), np.percentile(db, 95)
        talk = (db > (low + high) / 2).astype(float)
    n = min(len(talk), round(seconds * 10))
    at = int(np.argmax(np.convolve(talk, np.ones(n), "valid"))) / 10
    return round(min(at, long - seconds), 1)


def speech_db(x: np.ndarray, rate: int) -> float:
    """How loud the talking is: the louder third of its tenths of a second, so pauses don't count."""
    step = max(1, rate // 10)
    whole = x[:len(x) // step * step].astype(np.float64).reshape(-1, step)
    if not len(whole):
        return -120.0
    power = np.sort((whole ** 2).mean(axis=1))
    return 10 * float(np.log10(max(power[-max(1, len(power) // 3):].mean(), 1e-12)))


def matched(sounds: dict[str, np.ndarray], rate: int) -> float:
    """The loudness (dB) every one of them can be brought to without any of them breaking up."""
    rooms = [speech_db(x, rate) + 20 * float(np.log10(PEAK / max(float(np.abs(x).max()), 1e-6))) for x in sounds.values()
             if len(x) and speech_db(x, rate) > -70]
    return min([LOUDEST, *rooms])


def at_level(x: np.ndarray, rate: int, level: float) -> np.ndarray:
    now, peak = speech_db(x, rate), float(np.abs(x).max()) if len(x) else 0.0
    if now <= -70 or not peak:
        return x
    return (x * min(10 ** ((level - now) / 20), PEAK / peak)).astype(np.float32)


def within(spans: list[Any] | None, at: float, seconds: float) -> list[tuple[float, float]] | None:
    """Those of a run's (start, end) that lie in the stretch, by its own clock."""
    if spans is None:
        return None
    return [(max(0.0, a - at), min(seconds, b - at)) for a, b in spans if b > at and a < at + seconds]


class Samples:
    """
    Args:
        folder: where the samples go (its own: it is emptied)
        cleaner: the cleaning, whose settings and engine are used
        masters: a recording's runs, by its stamp
        waits: "" if there is nothing to wait for, else what is going on
        enhanced: where a run's enhanced file would be
    """

    def __init__(self, folder: Path, cleaner: Cleaner, masters: Callable[[str], list[Path]], waits: Callable[[], str],
                 enhanced: Callable[[Path], Path], changed: Callable[[], Awaitable[None]] | None = None) -> None:
        self.folder, self.cleaner, self.masters = folder, cleaner, masters
        self.waits, self.enhanced, self.changed = waits, enhanced, changed
        self.poll = 0.5
        self.count = 0              # in the samples' addresses: a browser never plays one of the set before
        self.level = LOUDEST
        self.now: dict[str, Any] = {}
        self._task: asyncio.Future[None] | None = None
        self._over: asyncio.TimerHandle | None = None
        self._sweep()

    def _sweep(self) -> None:
        shutil.rmtree(self.folder, ignore_errors=True)

    def file(self, kind: str) -> Path:
        return self.folder / f"{self.count}_{kind}.wav"

    def state(self) -> dict[str, Any]:
        return dict(self.now) if self.now else {"state": "none"}

    async def start(self, stamp: str, run: int = 0, at: float | None = None) -> str:
        """Make a set, in place of the one there was. Returns "" or why not."""
        runs = self.masters(stamp)
        if not 0 <= run < len(runs):
            return "There is no sound to compare"
        if shutil.which(self.cleaner.tool) is None:
            return "ffmpeg is not installed, so the sound cannot be cleaned"
        await self.stop()
        self.count += 1
        self.now = {"state": "waiting", "id": self.count, "stamp": stamp, "run": run, "at": at, "seconds": SECONDS,
                    "progress": 0.0, "message": "", "have": []}
        self._over = asyncio.get_running_loop().call_later(KEEP, lambda: asyncio.ensure_future(self.stop()))
        self._task = asyncio.ensure_future(self._run(runs[run], stamp))
        return ""

    async def stop(self) -> None:
        """The comparing is over, or called off: the samples go."""
        if self._over is not None:
            self._over.cancel()
            self._over = None
        task, self._task = self._task, None
        if task is not None and task is not asyncio.current_task() and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self.now = {}
        await asyncio.to_thread(self._sweep)

    async def _run(self, master: Path, stamp: str) -> None:
        try:
            while True:
                while why := self.waits():
                    self.now.update(state="waiting", message=why, progress=0.0)
                    await asyncio.sleep(self.poll)
                self.now.update(state="making", message="")
                work = asyncio.ensure_future(self._make(master, stamp))
                try:
                    while not work.done() and not self.waits():
                        await asyncio.wait({work}, timeout=self.poll)
                finally:
                    if not work.done():         # something that comes first began, or the comparing was called off
                        work.cancel()
                        with contextlib.suppress(asyncio.CancelledError, Exception):
                            await work
                if not work.cancelled():
                    work.result()
                    self.now.update(state="ready", progress=1.0, message="")
                    return
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.exception("The samples could not be made")
            self.now.update(state="failed", message=str(e) or type(e).__name__)

    async def _make(self, master: Path, stamp: str) -> None:
        now, run = self.now, f"{master.parent.name}/{master.name}"
        rate, long = wav_info(master)
        if not rate or long <= 0:
            raise ValueError("There is no sound in it")
        said = self.cleaner.from_takes("speech_in_runs", stamp, run)
        if now["at"] is None:
            now["at"] = await in_background(lambda: best_stretch(master, said))
        at = now["at"] = round(max(0.0, min(float(now["at"]), long - SECONDS)), 1)
        self.folder.mkdir(parents=True, exist_ok=True)
        cut = self.folder / "cut.wav"
        sounds: dict[str, np.ndarray] = {}

        def piece(path: Path) -> np.ndarray:
            return read_wav(path, at, SECONDS)[1].astype(np.float32)
        sounds["raw"] = await in_background(lambda: piece(master))
        seconds = now["seconds"] = round(len(sounds["raw"]) / rate, 2)
        cut.write_bytes(wav_header(rate, len(sounds["raw"])) + sounds["raw"].astype("<f4").tobytes())
        # What the clean finds by listening to the whole run: 15 seconds are too few to tell a hum from a long vowel
        before = note_of(master)
        settings = self.cleaner.settings_for(stamp)
        if settings["tones"] != "auto":
            tones: list[float] = []
        elif before is not None and before.get("settings", {}).get("tones") == "auto":
            tones = list(before["report"].get("tones") or [])
        else:
            from .cleaning import survey
            tones = await in_background(lambda: find_tones(master, survey(master)))
        breaths = self.cleaner.breaths_before(master)
        todo = []
        for level in STRENGTHS:
            how = {**settings, **NOISE_LEVELS[level]}
            if is_clean(master, how):
                sounds[level] = await in_background(lambda: piece(clean_path(master)))
            else:
                todo.append((level, how))
        lines = self.cleaner.from_takes("lines_in_runs", stamp, run)
        for n, (level, how) in enumerate(todo):
            out = self.folder / f"made_{level}.wav"

            def tell(done: float, words: str, n: int = n) -> None:
                now["progress"] = round((n + done) / len(todo), 3)
            await self.cleaner.cleaner(cut, out, how, tell=tell, ffmpeg=shutil.which(self.cleaner.tool) or "ffmpeg",
                                       words=within(said, at, seconds), deepfilter=self.cleaner.deepfilter,
                                       lines=None if lines is None else [(a - at, w) for a, w in lines if at <= a < at + seconds],
                                       breaths=within(breaths, at, seconds), tones=tones)
            sounds[level] = (await in_background(lambda out=out: read_wav(out)))[1].astype(np.float32)
            out.unlink(missing_ok=True)
        cut.unlink(missing_ok=True)
        if self.enhanced(master).is_file():
            sounds["enhanced"] = await in_background(lambda: piece(self.enhanced(master)))
        self.level = matched(sounds, rate)
        for kind, x in sounds.items():
            await in_background(lambda kind=kind, x=x: self._write(kind, x, rate))
        now["have"] = [k for k in KINDS if k in sounds]

    def _write(self, kind: str, x: np.ndarray, rate: int) -> None:
        x = at_level(x, rate, self.level)
        self.file(kind).write_bytes(wav_header(rate, len(x)) + x.astype("<f4").tobytes())

    async def fresh(self) -> None:
        """An enhanced clean that has come back since joins the rest."""
        if self.now.get("state") != "ready" or "enhanced" in self.now["have"]:
            return
        runs = self.masters(self.now["stamp"])
        if self.now["run"] >= len(runs) or not self.enhanced(runs[self.now["run"]]).is_file():
            return
        now, path = self.now, self.enhanced(runs[self.now["run"]])
        rate, x = await in_background(lambda: read_wav(path, now["at"], now["seconds"]))
        await in_background(lambda: self._write("enhanced", x.astype(np.float32), rate))
        if now is self.now and "enhanced" not in now["have"]:
            now["have"] = [*now["have"], "enhanced"]
