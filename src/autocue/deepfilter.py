"""
DeepFilterNet 3, the noise remover the cleaning uses out of the box: its
own program (`deep-filter`, the model built in), run at the lowest
priority on one core.

Measured on the Pi 4 (2026-12-21, v0.5.6, a 242 s run): 0.57 to 0.6 of
real time, 149 MB at most, one core whatever the number of cores. It
reads 16-bit or 32-bit float WAVs (not 24-bit) and writes 16-bit, so the
sound goes in raised to a peak of -1 dBFS and the gain is taken off
again after. With -D it is in step with what it was given, sample for
sample, but ends 1,440 samples short: the rest is filled with silence.
It works at 48 kHz; any other rate goes there and back with ffmpeg.
Its LADSPA plug-in is no use here: it gives up when fed faster than
real time.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import time
from collections.abc import Callable
from pathlib import Path

from .pipeline import idle_priority, in_background
from .shaping import peak, read_raw, rewrite, wav_to_raw
from .wavs import wav_header

RATE = 48000
PACE = {"rtf": 0.6}       # seconds of work per second of sound, last seen: for the progress bar


def find() -> list[str] | None:
    """How to run it (a command line), or None if it is not installed."""
    places: list[object] = [os.environ.get("AUTOCUE_DEEPFILTER"), shutil.which("deep-filter"),
                            Path.home() / ".local" / "bin" / "deep-filter"]
    if os.name == "nt":
        places.append(Path(os.environ.get("LOCALAPPDATA", "")) / "Autocue" / "bin" / "deep-filter.exe")
    for place in places:
        if place and Path(str(place)).is_file():
            return [str(place)]
    return None


async def _ffmpeg(ffmpeg: str, args: list[str]) -> None:
    child = await asyncio.create_subprocess_exec(
        ffmpeg, "-nostdin", "-hide_banner", "-v", "error", "-y", *args,
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
        **({"preexec_fn": idle_priority} if os.name == "posix" else {}))
    _, said = await child.communicate()
    if child.returncode:
        raise RuntimeError("ffmpeg: " + (said.decode("utf-8", "replace").strip().splitlines() or ["failed"])[-1])


async def run(tool: list[str], src: Path, dst: Path, rate: int, frames: int, *, limit: float | None = None,
              blend: float = 0.0, ffmpeg: str = "ffmpeg", tell: Callable[[float], None] | None = None) -> dict[str, float]:
    """
    The noise taken out of `src` (a bare float file) into `dst` (another,
    of exactly `frames` samples). `limit`: the most it may take off, in
    dB (None: as much as it can). `blend`: how much of `src` is mixed
    back, 0 to 1. Returns how long it took.
    """
    say = tell or (lambda done: None)
    work = dst.with_name("." + dst.name + ".df")
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    began = time.monotonic()
    try:
        top = await in_background(lambda: peak(src, frames, rate))
        gain = 10 ** (-1 / 20) / top if top > 1e-9 else 1.0
        given = work / "sound.wav"
        if rate == RATE:
            await in_background(lambda: _wav(src, given, frames, rate, gain))
        else:
            lifted = work / "lifted.f32"
            await in_background(lambda: rewrite(lifted, frames, rate, lambda s, n: read_raw(src, s, n) * gain))
            await _ffmpeg(ffmpeg, ["-f", "f32le", "-ar", str(rate), "-ac", "1", "-i", str(lifted),
                                   "-af", f"aresample={RATE}", "-c:a", "pcm_f32le", str(given)])
        args = [*tool, "-D", "-o", str(work / "out"), *(["-a", f"{limit:g}"] if limit else []), str(given)]
        child = await asyncio.create_subprocess_exec(
            *args, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
            **({"preexec_fn": idle_priority} if os.name == "posix" else {}))
        said = asyncio.ensure_future(child.communicate())
        seconds, started = frames / rate, time.monotonic()
        try:
            while not said.done():
                say(min(0.95, (time.monotonic() - started) / max(1.0, seconds * PACE["rtf"])))
                await asyncio.wait({said}, timeout=1.0)
        except BaseException:           # stopped from outside: the work stops too
            if child.returncode is None:
                child.kill()
            said.cancel()
            raise
        _, grumbles = said.result()
        made = work / "out" / given.name
        if child.returncode or not made.is_file():
            last = [line for line in grumbles.decode("utf-8", "replace").splitlines() if line.strip()]
            raise RuntimeError("DeepFilterNet: " + (last[-1].strip() if last else f"stopped ({child.returncode})"))
        took = time.monotonic() - started
        PACE["rtf"] = max(0.05, took / max(0.1, seconds))
        back = work / "back.f32"
        if rate == RATE:
            await in_background(lambda: wav_to_raw(made, back, frames))
        else:
            await _ffmpeg(ffmpeg, ["-i", str(made), "-af", f"aresample={rate}", "-f", "f32le", "-c:a", "pcm_f32le", str(back)])
        keep = 1.0 - blend

        def mixed(start: int, n: int):
            return read_raw(back, start, n) * (keep / gain) + read_raw(src, start, n) * blend
        await in_background(lambda: rewrite(dst, frames, rate, mixed))
        say(1.0)
        return {"took": round(time.monotonic() - began, 1), "rtf": round(took / max(0.1, seconds), 3)}
    finally:
        with contextlib.suppress(OSError):
            shutil.rmtree(work, ignore_errors=True)


def _wav(src: Path, dst: Path, frames: int, rate: int, gain: float) -> None:
    """A bare float file as a 32-bit float WAV, raised by `gain`."""
    step = 60 * rate
    with open(dst, "wb") as f:
        f.write(wav_header(rate, frames, 1, 32))
        for start in range(0, frames, step):
            f.write((read_raw(src, start, min(step, frames - start)) * gain).astype("<f4").tobytes())
