"""
Sound cleaning: a run's recording of the mic (its master) made into a
clean one beside it. The raw file is never changed or removed.

The work is ffmpeg's, in a process of its own at low priority, so the
prompter never waits for it. In order: a rumble filter, mouth clicks,
noise reduction, de-essing, then the level evened out and the loudness
set. Each part is left out when its setting is off.

The clean file has the raw file's rate and its exact length, and no
part of the chain moves the sound in time, so the two lie sample for
sample on a pair of tracks in an edit.

Measured on the Pi (ffmpeg 7.1, a 79 s run at 44.1 kHz): the noise
reduction passes sound on 1/40 s late at every rate, which is taken
back off here; the limiter is in step with `latency` on; the click
remover at its own threshold of 2 rewrote 8.6% of a noisy run (and took
23 s), at 6 it touches about 0.03% (5 s). The noise reduction does next
to nothing unless its residual floor is set below the noise floor. And
the loudness meter works at 192 kHz: unless the rate is pinned (PIN)
ffmpeg may run the filters before it at that rate too, and anything
counted in samples (the padding, the cuts) then comes out wrong.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import os
import shutil
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import numpy as np

from .pipeline import Pipeline, Skip, low_priority
from .wavs import read_wav, wav_info

logger = logging.getLogger(__name__)

STRENGTH = {"light": 6, "medium": 12, "strong": 20}     # noise reduction, in dB
# What a preset sets. "auto" noise reduction picks its strength from the recording itself
PRESETS: dict[str, dict[str, Any]] = {
    "voiceover": {"noise": "auto", "learn": True, "rumble": 80, "clicks": True, "deess": "light",
                  "level": "gentle", "loudness": -16, "ceiling": -1},
    "podcast": {"noise": "auto", "learn": True, "rumble": 80, "clicks": True, "deess": "light",
                "level": "firm", "loudness": -16, "ceiling": -1},
    "tidy": {"noise": "light", "learn": True, "rumble": 60, "clicks": False, "deess": "off",
             "level": "off", "loudness": 0, "ceiling": -1},
}
CHOICES: dict[str, tuple[Any, ...]] = {
    "preset": ("voiceover", "podcast", "tidy", "custom"),
    "noise": ("auto", "off", "light", "medium", "strong"),
    "rumble": (0, 60, 80, 100),             # Hz; 0 is off
    "deess": ("off", "light", "strong"),
    "level": ("off", "gentle", "firm"),
    "loudness": (0, -14, -16, -19, -23),    # LUFS; 0 leaves it as it is
    "ceiling": (-1, -2),                    # dB, the highest a peak may be
    "bits": (24, 32),                       # the clean file: 24-bit, or 32-bit float
}
SWITCHES = ("auto", "learn", "clicks", "mp3")
SOUND = (*PRESETS["voiceover"], "bits")     # the settings that make one clean file differ from another
DEFAULTS: dict[str, Any] = {"auto": True, "preset": "voiceover", **PRESETS["voiceover"], "bits": 24, "mp3": False}

DELAY = 40          # the noise reduction passes sound on 1/40 of a second late
CLICKS = 6          # the click remover's threshold: its own (2) takes speech for clicks


def _valid(key: str, value: object) -> Any:
    """A setting's value as it is kept, or None if it is not one of that setting's."""
    if key in SWITCHES:
        return value if isinstance(value, bool) else None
    if key in CHOICES and not isinstance(value, bool):
        return next((c for c in CHOICES[key] if c == value), None)
    return None


def settings_of(saved: object, change: object = None) -> dict[str, Any]:
    """
    The settings as saved, with anything missing or wrong as it is out of
    the box; and after a change from a screen, if one is given. Choosing
    a preset sets everything the preset has; changing one of those turns
    the preset to Custom.
    """
    out = dict(DEFAULTS)
    for given in (saved, change):
        for key, value in (given.items() if isinstance(given, dict) else ()):
            kept = _valid(key, value)
            if kept is not None:
                out[key] = kept
        if given is change and isinstance(change, dict) and _valid("preset", change.get("preset")) in PRESETS:
            out.update(PRESETS[out["preset"]])
    if out["preset"] != "custom" and any(out[k] != v for k, v in PRESETS[out["preset"]].items()):
        out["preset"] = "custom"
    return out


def sound_of(settings: dict[str, Any]) -> dict[str, Any]:
    """The settings a clean file was made with: what tells it from one made another way."""
    return {key: settings[key] for key in SOUND}


def clean_path(master: Path) -> Path:
    """Where a master's clean file goes: beside it. (Not run_*: nothing takes it for a master.)"""
    return master.with_name("clean_" + master.name)


def note_path(master: Path) -> Path:
    return clean_path(master).with_suffix(".json")


def is_clean(master: Path, settings: dict[str, Any]) -> bool:
    """Whether a master has its clean file, made from it as it is now and with these settings."""
    try:
        note = json.loads(note_path(master).read_text(encoding="utf-8"))
        return (clean_path(master).is_file() and note.get("settings") == sound_of(settings)
                and note.get("size") == master.stat().st_size)
    except (OSError, ValueError, AttributeError):
        return False


# ----------------------------------------------------------- the recording

def survey(path: Path) -> dict[str, Any]:
    """
    A look at a recording before it is cleaned: its rate and length, the
    level of its noise (floor) and of its speech, in dB, and where its
    quietest second starts (a frame), or None if no second of it is
    still: the noise is learnt from that second.
    """
    rate, _ = wav_info(path)
    if not rate:
        raise ValueError(f"{Path(path).name}: not a WAV")
    step, frames, at = max(1, rate // 10), 0, 0
    powers: list[np.ndarray] = []
    while True:
        _, x = read_wav(path, at, 60.0)
        frames += len(x)
        whole = len(x) // step * step
        if whole:
            powers.append((x[:whole].astype(np.float64).reshape(-1, step) ** 2).mean(axis=1))
        if len(x) < 60 * rate:
            break
        at += 60
    power = np.concatenate(powers) if powers else np.zeros(0)
    heard = power[power > 1e-10]            # nothing at all (a muted mic) is not noise to learn from
    look: dict[str, Any] = {"rate": rate, "frames": frames, "floor": None, "speech": None, "quiet": None}
    if not len(heard):
        return look
    db = 10 * np.log10(heard)
    look["floor"], look["speech"] = round(float(np.percentile(db, 10)), 1), round(float(np.percentile(db, 95)), 1)
    if len(power) >= 30:
        second = np.convolve(power, np.ones(10) / 10, "valid")
        second[second <= 1e-10] = np.inf
        best = int(np.argmin(second))
        # A still second is about as quiet as the quietest tenths: with speech in it, it is well above them
        if np.isfinite(second[best]) and 10 * math.log10(second[best]) <= look["floor"] + 6:
            look["quiet"] = best * step
    return look


def strength(settings: dict[str, Any], look: dict[str, Any]) -> int:
    """How much noise to take off, in dB. By itself: more for a noisy recording, little for a good one."""
    how = settings["noise"]
    if how == "off":
        return 0
    if how != "auto":
        return STRENGTH[how]
    if look.get("floor") is None or look.get("speech") is None:
        return STRENGTH["light"]
    gap = look["speech"] - look["floor"]
    return STRENGTH["light"] if gap >= 45 else STRENGTH["medium"] if gap >= 30 else STRENGTH["strong"]


# ------------------------------------------------------------ what ffmpeg is told

START = ["-nostdin", "-hide_banner", "-nostats", "-y"]
MEASURE = "loudnorm=print_format=json"
PIN = "aformat=sample_rates={}"     # the rate held where it is put: see the note at the top


def heavy(settings: dict[str, Any], src: Path, out: Path, look: dict[str, Any]) -> list[str]:
    """
    The first pass: everything but the level, into a working file, with
    its loudness measured on the way. When the noise is learnt, the
    quietest second is put before the recording, learnt from, and cut
    off again.
    """
    rate, frames = look["rate"], look["frames"]
    nr = strength(settings, look)
    learnt = bool(nr and settings["learn"] and look.get("quiet") is not None)
    args = list(START)
    if learnt:
        args += ["-ss", f"{look['quiet'] / rate:.6f}", "-t", "1", "-i", str(src)]
    args += ["-i", str(src)]
    pin = PIN.format(rate)
    parts = [f"[0:a]{pin},apad=whole_len={rate},atrim=end_sample={rate}[n];[n][1:a]concat=n=2:v=0:a=1,{pin}" if learnt
             else f"[0:a]{pin}"]
    if settings["rumble"]:
        parts.append(f"highpass=f={settings['rumble']}")
    if settings["clicks"]:
        parts.append(f"adeclick=t={CLICKS}")
    if nr:
        floor = min(-20.0, max(-80.0, look["floor"] if look.get("floor") is not None else -50.0))
        under = max(-80.0, floor - nr - 6)      # how low the noise may be taken: left as it comes, almost nothing is
        if learnt:
            parts += ["asendcmd=c='0.0 afftdn sn start'", "asendcmd=c='1.0 afftdn sn stop'",
                      f"afftdn=nr={nr}:nf={floor:.1f}:rf={under:.1f}"]
        else:
            parts.append(f"afftdn=nr={nr}:nf={floor:.1f}:rf={under:.1f}:tn=1")
        parts += [f"atrim=start_sample={(rate if learnt else 0) + rate // DELAY}", "asetpts=PTS-STARTPTS"]
    if settings["deess"] != "off":
        parts.append(f"deesser=i={0.3 if settings['deess'] == 'light' else 0.6}")
    parts += [pin, f"apad=whole_len={frames}", f"atrim=end_sample={frames}", f"asplit[t][m];[m]{MEASURE}[z]"]
    return [*args, "-filter_complex", ",".join(parts), "-map", "[t]", "-c:a", "pcm_f32le", "-f", "wav", str(out),
            "-map", "[z]", "-f", "null", "-"]


def even(settings: dict[str, Any], gain: float, target: float, trim: float = 0.0) -> list[str]:
    """The level: brought to the loudness wanted, evened out about it, and kept under the ceiling."""
    parts = [f"volume={gain:.2f}dB"]
    if settings["level"] != "off":
        over, ratio = (4, 2) if settings["level"] == "gentle" else (-2, 3)
        threshold = min(1.0, max(0.001, 10 ** ((target + over) / 20)))
        parts.append(f"acompressor=threshold={threshold:.5f}:ratio={ratio}:attack=15:release=200")
    if trim:
        parts.append(f"volume={trim:.2f}dB")
    parts.append(f"alimiter=limit={10 ** (settings['ceiling'] / 20):.4f}:attack=5:release=50:level=0:latency=1")
    return parts


def measure(pre: Path, filters: list[str]) -> list[str]:
    """How loud the working file comes out through these filters (nothing is written)."""
    return [*START, "-i", str(pre), "-af", ",".join([*filters, MEASURE]), "-f", "null", "-"]


def finish(settings: dict[str, Any], pre: Path, out: Path, look: dict[str, Any], filters: list[str]) -> list[str]:
    """The last pass: the level set, and the clean file written at the raw file's rate and exact length."""
    rate, frames = look["rate"], look["frames"]
    pin = PIN.format(rate)
    graph = "[0:a]" + ",".join([pin, *filters, pin, f"apad=whole_len={frames}", f"atrim=end_sample={frames}",
                                f"asplit[t][m];[m]{MEASURE}[z]"])
    return [*START, "-i", str(pre), "-filter_complex", graph, "-map", "[t]", "-ar", str(rate),
            "-c:a", "pcm_s24le" if settings["bits"] == 24 else "pcm_f32le", "-f", "wav", str(out),
            "-map", "[z]", "-f", "null", "-"]


def loudness(said: str) -> float | None:
    """The loudness ffmpeg measured (LUFS), from what it printed; None if there was nothing to measure."""
    start = said.rfind("{")
    try:
        value = float(json.loads(said[start:said.index("}", start) + 1])["input_i"])
    except (ValueError, KeyError, TypeError):
        return None
    return value if math.isfinite(value) and value > -70 else None


# ------------------------------------------------------------------ the work

async def _run(args: list[str], seconds: float, tell: Callable[[float], None]) -> str:
    """Run ffmpeg, saying how far along it is (0 to 1). Returns what it printed; raises with its last words if it failed."""
    child = await asyncio.create_subprocess_exec(
        args[0], "-progress", "pipe:1", *args[1:],
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        **({"preexec_fn": low_priority} if os.name == "posix" else {}))
    assert child.stdout is not None and child.stderr is not None
    grumbles = asyncio.ensure_future(child.stderr.read())
    try:
        async for line in child.stdout:
            if line.startswith(b"out_time_us=") and seconds > 0:
                with contextlib.suppress(ValueError):
                    tell(min(1.0, max(0.0, int(line[12:]) / 1e6 / seconds)))
        await child.wait()
    except BaseException:           # stopped from outside (the prompter closing): the work stops too
        if child.returncode is None:
            child.kill()
        grumbles.cancel()
        raise
    said = (await grumbles).decode("utf-8", "replace")
    if child.returncode:
        last = [line.strip() for line in said.splitlines() if line.strip()]
        raise RuntimeError("ffmpeg: " + (last[-1] if last else f"stopped ({child.returncode})"))
    return said


async def clean(src: Path, dst: Path, settings: dict[str, Any],
                tell: Callable[[float, str], None] | None = None, ffmpeg: str = "ffmpeg") -> dict[str, Any]:
    """
    Make the clean file of a recording. Returns a few facts for the
    report: how long it is, how much noise was taken off and how, how
    loud it was and is now.
    """
    say = tell or (lambda done, words: None)
    began = time.monotonic()
    say(0.0, "Listening for the noise")
    look = await asyncio.to_thread(survey, src)
    if not look["frames"]:
        raise ValueError("There is no sound in it")
    seconds = look["frames"] / look["rate"]
    nr = strength(settings, look)
    pre, part = dst.with_name(dst.name + ".pre.part"), dst.with_name(dst.name + ".part")
    try:
        found = loudness(await _run([ffmpeg, *heavy(settings, src, pre, look)], seconds,
                                    lambda done: say(0.05 + 0.75 * done, "Cleaning")))
        wanted = settings["loudness"] or None
        filters: list[str] = []
        if found is not None and (wanted is not None or settings["level"] != "off"):
            target = wanted if wanted is not None else found       # left as it is: evened out about where it was
            gain = min(30.0, target - found)
            filters = even(settings, gain, target)
            # The evening out and the ceiling take some loudness off: measured, and given back before the ceiling
            after = loudness(await _run([ffmpeg, *measure(pre, filters)], seconds,
                                        lambda done: say(0.8 + 0.08 * done, "Setting the loudness")))
            if after is not None and abs(target - after) >= 0.1:
                filters = even(settings, gain, target, trim=min(12.0, max(-12.0, target - after)))
        now = loudness(await _run([ffmpeg, *finish(settings, pre, part, look, filters)], seconds,
                                  lambda done: say(0.88 + 0.12 * done, "Writing the clean file")))
        os.replace(part, dst)
    finally:
        for left in (pre, part):
            with contextlib.suppress(OSError):
                left.unlink(missing_ok=True)
    return {"seconds": round(seconds, 2), "rate": look["rate"], "noise": nr,
            "learnt": bool(nr and settings["learn"] and look["quiet"] is not None),
            "floor": look["floor"], "speech": look["speech"], "was": found, "loudness": now,
            "took": round(time.monotonic() - began, 1)}


class Cleaner:
    """
    The clean stage of a recording's job: each of its runs gets a clean
    file, unless it has one made with the settings as they are now.

    Args:
        pipeline: the job queue (this registers itself as its clean worker)
        masters: gives a recording's runs (the files), by its stamp
    """

    def __init__(self, pipeline: Pipeline, masters: Callable[[str], list[Path]]) -> None:
        self.pipeline, self.masters = pipeline, masters
        self.settings = dict(DEFAULTS)
        self.tool = "ffmpeg"
        self.cleaner: Callable[..., Awaitable[dict[str, Any]]] = clean
        pipeline.register("clean", self.work)

    def configure(self, saved: object, change: object = None) -> None:
        self.settings = settings_of(saved, change)

    def state(self) -> dict[str, Any]:
        """For the screens."""
        return {"settings": dict(self.settings), "presets": PRESETS, "choices": {k: list(v) for k, v in CHOICES.items()},
                "available": shutil.which(self.tool) is not None}

    def cleaned(self, stamp: str) -> dict[str, Path]:
        """A recording's clean files that are there, by the name of the run each is of."""
        return {m.name: clean_path(m) for m in self.masters(stamp) if clean_path(m).is_file()}

    async def work(self, job: dict[str, Any], queue: Pipeline) -> str:
        stamp = job["stamp"]
        if not self.masters(stamp):
            raise Skip("No sound kept to clean")
        tool = shutil.which(self.tool)
        if tool is None:
            raise RuntimeError("ffmpeg is not installed, so the sound cannot be cleaned")
        made, tried = 0, set()
        while True:
            # Looked at afresh each time round: a run recorded while this worked is cleaned too
            settings, runs = dict(self.settings), self.masters(stamp)
            todo = [m for m in runs if not is_clean(m, settings) and m not in tried]
            if not todo:
                break
            master, at = todo[0], len(runs) - len(todo)
            tried.add(master)
            await queue.clear()

            def tell(done: float, words: str, at: int = at, of: int = len(runs)) -> None:
                queue.report(job, "clean", (at + done) / of, words + (f": run {at + 1} of {of}" if of > 1 else ""))
            report = await self.cleaner(master, clean_path(master), settings, tell=tell, ffmpeg=tool)
            note_path(master).write_text(json.dumps(
                {"settings": sound_of(settings), "size": master.stat().st_size, "report": report}, indent=1), encoding="utf-8")
            made += 1
        job.setdefault("facts", {})["clean"] = len(self.cleaned(stamp))
        return f"{made} run{'' if made == 1 else 's'} cleaned" if made else "Already clean"
