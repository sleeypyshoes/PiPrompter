"""
Sound cleaning: a run's recording of the mic (its master) made into a
clean one beside it. The raw file is never changed or removed.

The work is done in processes and threads of its own at the lowest
priority, so the prompter never waits for it. In order (each part left
out when its setting is off):

1. ffmpeg: the rumble filter (24 dB an octave), narrow notches for any
   steady tones found in the noise (hum, a fan), and the mouth-click
   remover twice, gently and harder;
2. by sample: the harder click removal used in the gaps between words
   and the first 80 ms of each word, the gentler inside words; plosives
   (a thump under 80 Hz at a word's start) high-passed at 100 Hz for 80 ms;
3. the noise engine: DeepFilterNet (out of the box, when installed),
   with some of the sound before it mixed back if asked;
4. ffmpeg: the classic noise reduction (afftdn, learnt from the gaps
   between words) if that is the engine, de-essing, the tone EQ;
5. ffmpeg: the level evened out, the loudness set, the ceiling kept;
6. by sample: every gap between words turned down by a set amount,
   faded, never to silence (the level stages lift the gaps, and the
   noise in them is what is heard).

The gaps between words come from the take log (when each word was said),
or from the level when a run has no words written down.

The clean file has the raw file's rate and its exact length, and no
part of the chain moves the sound in time, so the two lie sample for
sample on a pair of tracks in an edit. The files between the stages are
bare 32-bit float samples (`shaping`), so every stage keeps the length.

Measured on the Pi (ffmpeg 7.1, a 79 s run at 44.1 kHz): afftdn passes
sound on 1/40 s late at every rate, which is taken back off here; the
limiter is in step with `latency` on; the click remover at its own
threshold of 2 rewrote 8.6% of a noisy run (and took 23 s), at 6 it
touches about 0.03% (5 s). afftdn does next to nothing unless its
residual floor is set below the noise floor. And the loudness meter
works at 192 kHz: unless the rate is pinned (PIN) ffmpeg may run the
filters before it at that rate too, and anything counted in samples
(the padding, the cuts) then comes out wrong.

Measured on Test 6 (the user's PC fan beside the mic, 2026-12-21): the
old chain left the noise between words 7 dB louder than in the raw
file, and the user found it "quite robotic"; DeepFilterNet put it 5 dB
under the raw at the same speech level, and he chose it.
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

from . import deepfilter as deepfilter_mod
from .enhance import CHOICES as ENHANCE_CHOICES
from .enhance import DEFAULTS as ENHANCE_DEFAULTS
from .finding import PLOSIVE_CUT, find_breaths, find_plosives, find_tones, notch_width
from .pipeline import Pipeline, Skip, idle_priority, in_background
from .shaping import (
    Spans,
    gaps_from_level,
    gaps_from_words,
    inside,
    merge,
    raw_to_wav,
    read_raw,
    rewrite,
    treat_stretches,
    weights,
)
from .wavs import read_wav, wav_info

logger = logging.getLogger(__name__)

STRENGTH = {"very_light": 3, "light": 6, "medium": 12, "strong": 20}     # the classic noise reduction, in dB
LIMIT = {"very_light": 6, "light": 12, "medium": 20, "strong": None, "auto": None}   # DeepFilterNet's most taken off, dB (None: all it can)
# What a preset sets. "auto" noise reduction picks its strength from the recording itself
PRESETS: dict[str, dict[str, Any]] = {
    "voiceover": {"engine": "deepfilter", "noise": "auto", "blend": 0, "learn": True, "rumble": 80, "tones": "auto",
                  "plosives": True, "clicks": "light", "deess": "light", "eq": "natural", "level": "gentle",
                  "loudness": -16, "ceiling": -1, "gaps": 10, "breaths": "reduce", "breath_db": 10, "breath_keep": False},
    "podcast": {"engine": "deepfilter", "noise": "auto", "blend": 0, "learn": True, "rumble": 80, "tones": "auto",
                "plosives": True, "clicks": "light", "deess": "light", "eq": "natural", "level": "firm",
                "loudness": -16, "ceiling": -1, "gaps": 6, "breaths": "reduce", "breath_db": 10, "breath_keep": False},
    "tidy": {"engine": "deepfilter", "noise": "light", "blend": 0, "learn": True, "rumble": 60, "tones": "auto",
             "plosives": False, "clicks": "off", "deess": "off", "eq": "natural", "level": "off",
             "loudness": 0, "ceiling": -1, "gaps": 0, "breaths": "reduce", "breath_db": 6, "breath_keep": False},
    # Nothing done to the sound: what was found is still reported, for whoever does it in post
    "post": {"engine": "off", "noise": "off", "blend": 0, "learn": True, "rumble": 0, "tones": "off",
             "plosives": False, "clicks": "off", "deess": "off", "eq": "natural", "level": "off",
             "loudness": 0, "ceiling": -1, "gaps": 0, "breaths": "leave", "breath_db": 10, "breath_keep": False},
}
CHOICES: dict[str, tuple[Any, ...]] = {
    "preset": ("voiceover", "podcast", "tidy", "post", "custom"),
    "engine": ("deepfilter", "classic", "off"),
    "noise": ("auto", "off", "very_light", "light", "medium", "strong"),
    "blend": (0, 5, 10, 20, 30),            # percent of the sound before the engine mixed back
    "rumble": (0, 60, 80, 100),             # Hz; 0 is off
    "tones": ("auto", "off"),
    "clicks": ("off", "light", "strong"),
    "deess": ("off", "light", "strong"),
    "eq": ("natural", "warm", "presence", "radio"),
    "level": ("off", "gentle", "firm"),
    "loudness": (0, -14, -16, -19, -23),    # LUFS; 0 leaves it as it is
    "ceiling": (-1, -2),                    # dB, the highest a peak may be
    "gaps": (0, 6, 10, 15),                 # dB the gaps between words are turned down; 0 is off
    "breaths": ("leave", "reduce", "replace"),  # replaced: with the room's own noise, never silence
    "breath_db": (6, 10, 15),               # dB a breath is turned down
    "bits": (24, 32),                       # the clean file: 24-bit, or 32-bit float
    # Off: raw only (nothing cleaned or enhanced, the edit raw); auto: after each recording; manual: only when Clean is pressed
    "processing": ("auto", "manual", "off"),
    **ENHANCE_CHOICES,                      # the enhanced clean online (enhance.py): kept here, so one profile drives both
}
SWITCHES = ("auto", "learn", "plosives", "breath_keep", "mp3", "check")
SOUND = (*PRESETS["voiceover"], "bits")     # the settings that make one clean file differ from another
# The simple view's one Noise control: how hard the noise is taken out and how far the gaps between words go down, together
NOISE_LEVELS: dict[str, dict[str, Any]] = {"very_gentle": {"noise": "very_light", "gaps": 6}, "gentle": {"noise": "light", "gaps": 6}, "standard": {"noise": "auto", "gaps": 10},
                                           "strong": {"noise": "strong", "gaps": 15}}
NOISE_SAYS = {      # what each does, for the screens
    "very_gentle": "Takes a little of the noise off, and leaves your voice almost as it was.",
    "gentle": "Takes more of the noise off. Hums are turned down, not cut out.",
    "standard": "Takes off all the noise it can. The normal setting.",
    "strong": "The same as full strength, with the gaps between words turned down further.",
    "custom": "Your own mix, set under More settings.",
}
# The gentler two leave some of a hum in: a notch taken right through a note the voice shares makes the voice waver. Measured
# on a real read beside a loud computer (22 Dec 2026): its level jumped 0.66 dB from one moment to the next with whole
# notches, 0.47 with half ones, 0.37 with none. Under HALF_FROM there is no voice to spare
HALF_NOTCH, HALF_FROM = ("very_light", "light"), 80
DEFAULTS: dict[str, Any] = {"auto": True, "processing": "auto", "preset": "voiceover", **PRESETS["voiceover"], "bits": 24, "mp3": False,
                            "check": True,     # the check after each recording (a card on the remote): the user, 2026-12-21
                            **ENHANCE_DEFAULTS}

DELAY = 40          # the classic noise reduction passes sound on 1/40 of a second late
CLICKS = {"light": (8, 4), "strong": (6, 3)}    # the click remover's threshold inside words, and in the gaps
ONSET = 0.08        # seconds: the start of a word, where clicks are, is treated as the gaps are
EQ = {
    "natural": [],
    "warm": ["bass=g=2:f=180:w=0.7", "treble=g=-1.5:f=9000"],
    "presence": ["equalizer=f=4000:t=o:w=1.2:g=2.5"],
    "radio": ["bass=g=2.5:f=120:w=0.7", "equalizer=f=3500:t=o:w=1:g=3", "treble=g=-2:f=11000"],
}
GAP_FADE = 0.04     # seconds over which a gap is turned down and up again
BREATH_FADE = 0.03  # and a breath
LONG_LINE = 20      # words: the breath before a line this long may be kept as it is (breath_keep)
CLIP_MOST = 3.0     # seconds of gaps the classic noise reduction learns from


def _valid(key: str, value: object) -> Any:
    """A setting's value as it is kept, or None if it is not one of that setting's."""
    if key == "clicks" and isinstance(value, bool):         # saved before there were three ways
        return "light" if value else "off"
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
    the preset to Custom. A preset saved before it had a setting gets
    that setting as the preset has it now.
    """
    out = dict(DEFAULTS)
    if isinstance(saved, dict) and _valid("preset", saved.get("preset")) in PRESETS:
        out.update(PRESETS[saved["preset"]])
    if isinstance(saved, dict) and "processing" not in saved and saved.get("auto") is False:
        out["processing"] = "manual"        # saved before there were three ways
    for given in (saved, change):
        for key, value in (given.items() if isinstance(given, dict) else ()):
            kept = _valid(key, value)
            if kept is not None:
                out[key] = kept
        if given is change and isinstance(change, dict) and _valid("preset", change.get("preset")) in PRESETS:
            out.update(PRESETS[out["preset"]])
        if given is change and isinstance(change, dict):
            if change.get("noise_level") in NOISE_LEVELS:
                out.update(NOISE_LEVELS[change["noise_level"]])
            if _valid("processing", change.get("processing")) is None and isinstance(change.get("auto"), bool):
                out["processing"] = "auto" if change["auto"] else ("manual" if out["processing"] == "auto" else out["processing"])
    out["auto"] = out["processing"] == "auto"           # the old switch, kept in step for whatever still reads it
    if out["preset"] != "custom" and any(out[k] != v for k, v in PRESETS[out["preset"]].items()):
        out["preset"] = "custom"
    return out


def noise_level(settings: dict[str, Any]) -> str:
    """Which of the simple view's Noise choices the settings are, or custom."""
    return next((name for name, sets in NOISE_LEVELS.items() if all(settings.get(k) == v for k, v in sets.items())), "custom")


def sound_of(settings: dict[str, Any]) -> dict[str, Any]:
    """The settings a clean file was made with: what tells it from one made another way."""
    return {key: settings[key] for key in SOUND}


def breaths_of(master: Path) -> tuple[list[list[float]], str]:
    """Where a run's breaths are (seconds) and what was done to them, from its clean file's note: for markers in the edit."""
    try:
        b = json.loads(note_path(master).read_text(encoding="utf-8"))["report"]["breaths"]
        at = [[float(x), float(y)] for x, y in b.get("at") or []]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return [], ""
    return at, breath_label(b)


def breath_label(b: dict[str, Any]) -> str:
    """What was done to the breaths, as a marker in the edit says it."""
    how = str(b.get("how", ""))
    return ("left as it is" if how == "leave" or not b.get("treated") else f"reduced {b.get('db', 10)} dB"
            if how.startswith("reduce") else "replaced with the room" if how == "replace" else how)


def clean_path(master: Path) -> Path:
    """Where a master's clean file goes: beside it. (Not run_*: nothing takes it for a master.)"""
    return master.with_name("clean_" + master.name)


def note_path(master: Path) -> Path:
    return clean_path(master).with_suffix(".json")


def note_of(master: Path) -> dict[str, Any] | None:
    """What is noted of a master's clean file (its settings and its report), if it is of the master as it is now."""
    try:
        note = json.loads(note_path(master).read_text(encoding="utf-8"))
        ok = clean_path(master).is_file() and note.get("size") == master.stat().st_size and isinstance(note.get("report"), dict)
        return note if ok else None
    except (OSError, ValueError, AttributeError):
        return None


def level_of(master: Path) -> str | None:
    """Which of the Noise choices a master's clean file was made with (or custom); None without one."""
    note = note_of(master)
    return noise_level(note.get("settings") or {}) if note else None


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
    still. Also its power in tenths of a second (`power`, `step`), for
    finding the gaps between words when nobody wrote them down.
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
    look: dict[str, Any] = {"rate": rate, "frames": frames, "floor": None, "speech": None, "quiet": None,
                            "power": power, "step": step}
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


def gaps_of(look: dict[str, Any], words: list[tuple[float, float]] | None) -> tuple[Spans, str | None]:
    """The gaps between words, and where they came from: the words written down, the level, or nowhere."""
    if words:
        found = gaps_from_words(words, look["frames"], look["rate"])
        if found:
            return found, "words"
    if look.get("floor") is None or look.get("speech") is None:
        return [], None
    found = gaps_from_level(look["power"], look["step"], look["frames"], look["floor"], look["speech"])
    return found, ("level" if found else None)


def floor_in(power: np.ndarray, step: int, gaps: Spans) -> float | None:
    """The level of the noise between words: the middle of the tenths of a second wholly inside the gaps, in dB."""
    there = np.asarray(power)[inside(gaps, step, len(power))] if len(power) else np.zeros(0)
    there = there[there > 1e-12]
    return round(float(np.median(10 * np.log10(there))), 1) if len(there) else None


def strength(settings: dict[str, Any], look: dict[str, Any]) -> int:
    """How much noise the classic reduction takes off, in dB. By itself: more for a noisy recording, little for a good one."""
    how = settings["noise"]
    if how == "off":
        return 0
    if how != "auto":
        return STRENGTH[how]
    if look.get("floor") is None or look.get("speech") is None:
        return STRENGTH["light"]
    gap = look["speech"] - look["floor"]
    return STRENGTH["light"] if gap >= 45 else STRENGTH["medium"] if gap >= 30 else STRENGTH["strong"]


def engine_of(settings: dict[str, Any], deepfilter: list[str] | None) -> str:
    """The engine that takes the noise out: DeepFilterNet where it is asked for and installed, else the classic one."""
    if settings["noise"] == "off" or settings["engine"] == "off":
        return "off"
    return "deepfilter" if settings["engine"] == "deepfilter" and deepfilter else "classic"


def outer(gaps: Spans, rate: int, frames: int) -> Spans:
    """The gaps and the first moments of each word after them: where clicks are taken out harder."""
    onset = round(ONSET * rate)
    return merge((a, min(frames, b + onset)) for a, b in gaps)


def _less(spans: Spans, holes: Spans) -> Spans:
    """The spans with the holes taken out of them."""
    out: Spans = []
    for a, b in spans:
        at = a
        for h0, h1 in holes:
            if h1 <= at or h0 >= b:
                continue
            if h0 > at:
                out.append((at, h0))
            at = max(at, h1)
        if at < b:
            out.append((at, b))
    return out


def word_starts(gaps: Spans, frames: int) -> list[int]:
    """Where each word (or run of words) begins: where a gap ends."""
    return [b for _, b in gaps if b < frames]


# ------------------------------------------------------------ what ffmpeg is told

START = ["-nostdin", "-hide_banner", "-nostats", "-y"]
MEASURE = "loudnorm=print_format=json"
PIN = "aformat=sample_rates={}"     # the rate held where it is put: see the note at the top


def raw_in(rate: int, path: Path) -> list[str]:
    """ffmpeg told to read a bare float file."""
    return ["-f", "f32le", "-ar", str(rate), "-ac", "1", "-i", str(path)]


def raw_out(path: Path) -> list[str]:
    return ["-c:a", "pcm_f32le", "-f", "f32le", str(path)]


def first(settings: dict[str, Any], src: Path, outs: list[Path], look: dict[str, Any], tones: list[float]) -> list[str]:
    """
    The first pass, from the raw file: the rumble filter (two stages, 24
    dB an octave), a notch for each tone, and the click remover, gently
    into the first file and harder into the second (two files only when
    clicks are taken out).
    """
    rate, frames = look["rate"], look["frames"]
    pin = PIN.format(rate)
    parts = [f"[0:a]{pin}"]
    if settings["rumble"]:
        parts += [f"highpass=f={settings['rumble']}"] * 2
    half = settings["noise"] in HALF_NOTCH
    parts += [f"bandreject=f={f:g}:width_type=h:width={notch_width(f):g}" + (":m=0.5" if half and f >= HALF_FROM else "") for f in tones]
    end = f"{pin},apad=whole_len={frames},atrim=end_sample={frames}"
    if settings["clicks"] != "off":
        gentle, hard = CLICKS[settings["clicks"]]
        graph = (",".join(parts) + f",asplit[a][b];[a]adeclick=t={gentle},{end}[x];[b]adeclick=t={hard},{end}[y]")
        return [*START, "-i", str(src), "-filter_complex", graph,
                "-map", "[x]", *raw_out(outs[0]), "-map", "[y]", *raw_out(outs[1])]
    return [*START, "-i", str(src), "-filter_complex", ",".join([*parts, end]) + "[x]", "-map", "[x]", *raw_out(outs[0])]


def heavy(settings: dict[str, Any], src: Path, out: Path, look: dict[str, Any],
          classic: int = 0, clip: tuple[Path, int] | None = None) -> list[str]:
    """
    The pass after the engine: the classic noise reduction (`classic` dB,
    0 for none), de-essing and the tone EQ, into a working file, with its
    loudness measured on the way. When the classic reduction learns the
    noise, `clip` (a bare float file of the gaps between words, and its
    length in samples) is put before the sound, learnt from, and cut off
    again.
    """
    rate, frames = look["rate"], look["frames"]
    pin = PIN.format(rate)
    learnt = bool(classic and clip)
    args = list(START)
    if learnt:
        assert clip is not None
        args += raw_in(rate, clip[0])
    args += raw_in(rate, src)
    head = clip[1] if learnt and clip else 0
    parts = [f"[0:a]{pin}[n];[n][1:a]concat=n=2:v=0:a=1,{pin}" if learnt else f"[0:a]{pin}"]
    if classic:
        floor = min(-20.0, max(-80.0, look["floor"] if look.get("floor") is not None else -50.0))
        under = max(-80.0, floor - classic - 6)      # how low the noise may be taken: left as it comes, almost nothing is
        if learnt:
            parts += ["asendcmd=c='0.0 afftdn sn start'", f"asendcmd=c='{head / rate:.6f} afftdn sn stop'",
                      f"afftdn=nr={classic}:nf={floor:.1f}:rf={under:.1f}"]
        else:
            parts.append(f"afftdn=nr={classic}:nf={floor:.1f}:rf={under:.1f}:tn=1")
        parts += [f"atrim=start_sample={head + rate // DELAY}", "asetpts=PTS-STARTPTS"]
    if settings["deess"] != "off":
        parts.append(f"deesser=i={0.3 if settings['deess'] == 'light' else 0.6}")
    parts += EQ[settings["eq"]]
    parts += [pin, f"apad=whole_len={frames}", f"atrim=end_sample={frames}", f"asplit[t][m];[m]{MEASURE}[z]"]
    return [*args, "-filter_complex", ",".join(parts), "-map", "[t]", *raw_out(out), "-map", "[z]", "-f", "null", "-"]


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


def measure(pre: Path, filters: list[str], rate: int) -> list[str]:
    """How loud the working file comes out through these filters (nothing is written)."""
    return [*START, *raw_in(rate, pre), "-af", ",".join([*filters, MEASURE]), "-f", "null", "-"]


def finish(settings: dict[str, Any], pre: Path, out: Path, look: dict[str, Any], filters: list[str],
           bare: bool = False) -> list[str]:
    """
    The last ffmpeg pass: the level set, at the raw file's rate and exact
    length, into the clean file; or into a bare float file (`bare`) when
    the gaps between words are still to be turned down.
    """
    rate, frames = look["rate"], look["frames"]
    pin = PIN.format(rate)
    graph = "[0:a]" + ",".join([pin, *filters, pin, f"apad=whole_len={frames}", f"atrim=end_sample={frames}",
                                f"asplit[t][m];[m]{MEASURE}[z]"])
    to = raw_out(out) if bare else ["-ar", str(rate), "-c:a", "pcm_s24le" if settings["bits"] == 24 else "pcm_f32le",
                                    "-f", "wav", str(out)]
    return [*START, *raw_in(rate, pre), "-filter_complex", graph, "-map", "[t]", *to, "-map", "[z]", "-f", "null", "-"]


def loudness(said: str) -> float | None:
    """The loudness ffmpeg measured (LUFS), from what it printed; None if there was nothing to measure."""
    start = said.rfind("{")
    try:
        value = float(json.loads(said[start:said.index("}", start) + 1])["input_i"])
    except (ValueError, KeyError, TypeError):
        return None
    return value if math.isfinite(value) and value > -70 else None


# ------------------------------------------------------------ by sample

def mix_clicks(gentle: Path, hard: Path, out: Path, spans: Spans, rate: int, frames: int) -> None:
    """The harder click removal inside the spans (gaps and word starts), the gentler elsewhere, faded over 10 ms."""
    fade = round(0.01 * rate)

    def piece(start: int, n: int) -> np.ndarray:
        w = weights(start, n, spans, fade)
        return read_raw(gentle, start, n) * (1 - w) + read_raw(hard, start, n) * w
    rewrite(out, frames, rate, piece)


def noise_clip(src: Path, out: Path, gaps: Spans, quiet: int | None, rate: int) -> int:
    """
    What the classic noise reduction learns the noise from: up to three
    seconds of the gaps between words (or the quietest second, with no
    gaps), as a bare float file. Returns its length in samples, 0 if
    there was nothing to learn from.
    """
    pieces, total, most = [], 0, round(CLIP_MOST * rate)
    for a, b in sorted(gaps, key=lambda s: s[0] - s[1]):        # the longest first
        if b - a < 0.1 * rate or total >= most:
            continue
        n = min(b - a, most - total)
        pieces.append(read_raw(src, a, n))
        total += n
    if not pieces and quiet is not None:
        pieces, total = [read_raw(src, quiet, rate)], rate
    if total < 0.25 * rate:
        return 0
    with open(out, "wb") as f:
        for p in pieces:
            f.write(p.astype("<f4").tobytes())
    return total


def wav_power(path: Path, step: int) -> np.ndarray:
    """A WAV's power in stretches of `step` samples."""
    out, at = [], 0
    rate, _ = wav_info(path)
    while True:
        _, x = read_wav(path, at, 60.0)
        whole = len(x) // step * step
        if whole:
            out.append((x[:whole].astype(np.float64).reshape(-1, step) ** 2).mean(axis=1))
        if len(x) < 60 * rate:
            break
        at += 60
    return np.concatenate(out) if out else np.zeros(0)


def quiet_enough(look: dict[str, Any]) -> Spans:
    """
    With no word times: where a breath may be, the tenths of a second at
    least 12 dB under the speech, with a tenth either side (the finder's
    own rules then keep words out).
    """
    power, step, speech = look.get("power"), look.get("step"), look.get("speech")
    if power is None or not step or speech is None or not len(power):
        return []
    level = 10 * np.log10(np.asarray(power, dtype=np.float64) + 1e-20)
    low = np.flatnonzero(level <= speech - 12)
    return merge((max(0, (i - 1) * step), min(look["frames"], (i + 2) * step)) for i in low)


def kept_breaths(breaths: Spans, lines: list[tuple[float, int]] | None, rate: int) -> Spans:
    """The breaths just before a line of 20 words or more (within a second of its start): left as they are."""
    long_starts = [round(at * rate) for at, words in (lines or []) if words >= LONG_LINE]
    return [(a, b) for a, b in breaths if any(0 <= s - b <= rate for s in long_starts)]


def treat_breaths(src: Path, out: Path, breaths: Spans, how: str, db: float, noise: Path | None,
                  rate: int, frames: int) -> None:
    """
    The breaths turned down by `db`, or replaced with the room's own
    noise (looped from `noise`, a bare float file), faded in and out.
    Nothing moves: the breath's place is kept, never cut.
    """
    fade = round(BREATH_FADE * rate)
    bed = np.fromfile(noise, dtype="<f4") if noise is not None and noise.is_file() else np.zeros(0, dtype=np.float32)
    down = 10 ** (-abs(db) / 20)

    def piece(start: int, n: int) -> np.ndarray:
        x = read_raw(src, start, n)
        w = weights(start, n, breaths, fade)
        if how == "replace" and len(bed):
            room = bed[(start + np.arange(n)) % len(bed)]
            return x * (1 - w) + room * w
        return x * (1 - w * (1 - down))
    rewrite(out, frames, rate, piece)


def final_gain(start: int, n: int, gaps: Spans, db: float, breaths: Spans, rate: int) -> np.ndarray:
    """
    The last step's gain: the gaps between words `db` lower, the breaths
    in them left at what their own treatment made them (so Leave leaves
    them, and none is turned down twice).
    """
    g = 1.0 - weights(start, n, gaps, round(GAP_FADE * rate)) * (1.0 - 10 ** (-abs(db) / 20))
    if breaths:
        w = weights(start, n, breaths, round(BREATH_FADE * rate))
        g = g * (1 - w) + w
    return g.astype(np.float32)


# ------------------------------------------------------------------ the work

async def _run(args: list[str], seconds: float, tell: Callable[[float], None]) -> str:
    """Run ffmpeg, saying how far along it is (0 to 1). Returns what it printed; raises with its last words if it failed."""
    child = await asyncio.create_subprocess_exec(
        args[0], "-progress", "pipe:1", *args[1:],
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        **({"preexec_fn": idle_priority} if os.name == "posix" else {}))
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
                tell: Callable[[float, str], None] | None = None, ffmpeg: str = "ffmpeg",
                words: list[tuple[float, float]] | None = None,
                deepfilter: list[str] | None = None, lines: list[tuple[float, int]] | None = None,
                breaths: list[tuple[float, float]] | None = None,
                tones: list[float] | None = None) -> dict[str, Any]:
    """
    Make the clean file of a recording. `words`: when each word was said
    (seconds into the recording), if the take log has them. `deepfilter`:
    how to run DeepFilterNet, if it is installed. `lines`: where each line
    begins (seconds) and how many words it has. `breaths`: the breaths
    found last time (seconds), so a change of treatment needs no new
    search. `tones`: the hums, if they are known already (a sample is too
    short to find them in). Returns facts for the
    report: how long it is, what was found and done, how loud it was and
    is now, the noise between words before and after.
    """
    say = tell or (lambda done, words: None)
    began = time.monotonic()
    say(0.0, "Listening for the noise")
    look = await in_background(lambda: survey(src))
    if not look["frames"]:
        raise ValueError("There is no sound in it")
    rate, frames = look["rate"], look["frames"]
    seconds = frames / rate
    gaps, gaps_from = gaps_of(look, words)
    if tones is None or settings["tones"] != "auto":
        tones = await in_background(lambda: find_tones(src, look)) if settings["tones"] == "auto" else []
    plosives = (await in_background(lambda: find_plosives(src, look, word_starts(gaps, frames) if gaps_from == "words" else None))
                if settings["plosives"] else [])
    if breaths is not None:
        found_breaths = merge((round(a * rate), round(b * rate)) for a, b in breaths)
    else:
        allowed = gaps if gaps_from == "words" else quiet_enough(look)
        found_breaths = await in_background(lambda: find_breaths(src, look, allowed))
    kept = kept_breaths(found_breaths, lines, rate) if settings["breath_keep"] else []
    treated = [s for s in found_breaths if s not in kept] if settings["breaths"] != "leave" else []
    engine = engine_of(settings, deepfilter)
    temps: list[Path] = []

    def temp(name: str) -> Path:
        path = dst.with_name(f"{dst.name}.{name}.part")
        temps.append(path)
        return path
    part = temp("final")
    report: dict[str, Any] = {"seconds": round(seconds, 2), "rate": rate, "engine": engine, "noise": 0,
                              "blend": settings["blend"] if engine == "deepfilter" else 0, "learnt": False,
                              "tones": tones, "plosives": len(plosives), "clicks": settings["clicks"],
                              "plosives_at": [round(a / rate, 2) for a, _ in plosives],
                              "gaps": {"from": gaps_from, "count": len(gaps), "seconds": round(sum(b - a for a, b in gaps) / rate, 1)},
                              "floor": look["floor"], "speech": look["speech"],
                              "breaths": {"found": len(found_breaths), "treated": len(treated), "how": settings["breaths"],
                                          "db": settings["breath_db"], "kept": len(kept),
                                          "at": [[round(a / rate, 3), round(b / rate, 3)] for a, b in found_breaths]}}
    try:
        say(0.05, "Cleaning")
        # 1. Rumble, tones, clicks
        a, b = temp("a"), temp("b")
        await _run([ffmpeg, *first(settings, src, [a, b], look, tones)], seconds, lambda done: say(0.05 + 0.1 * done, "Cleaning"))
        # 2. Clicks by place, plosives
        if settings["clicks"] != "off":
            mixed = temp("c")
            spans = outer(gaps, rate, frames) if gaps else []
            await in_background(lambda: mix_clicks(a, b, mixed, spans, rate, frames))
            a = mixed
        if plosives:
            await in_background(lambda: treat_stretches(a, plosives, rate, PLOSIVE_CUT))
        say(0.2, "Cleaning")
        # 3. The engine
        classic, clip = 0, None
        if engine == "deepfilter":
            assert deepfilter is not None
            limit = LIMIT[settings["noise"]]
            done_df = temp("d")
            try:
                facts = await deepfilter_mod.run(deepfilter, a, done_df, rate, frames, limit=limit,
                                                 blend=settings["blend"] / 100, ffmpeg=ffmpeg,
                                                 tell=lambda done: say(0.2 + 0.55 * done, "Taking the noise out"))
                report.update(noise=limit or 100, deepfilter=facts)
                a = done_df
            except RuntimeError as e:       # it failed: the classic one does the work, and the report says so
                logger.warning("DeepFilterNet failed, using the classic noise reduction: %s", e)
                engine = "classic"
                report.update(engine="classic", fallback=str(e)[:200])
        if engine == "classic":
            classic = strength(settings, look)
            if classic and settings["learn"]:
                learn = temp("n")
                n = await in_background(lambda: noise_clip(a, learn, gaps, look["quiet"], rate))
                clip = (learn, n) if n else None
            report.update(noise=classic, learnt=clip is not None)
        # 3b. Breaths
        if treated:
            how, bed = settings["breaths"], None
            if how == "replace":
                bed = temp("room")
                n = await in_background(lambda: noise_clip(a, bed, _less(gaps, found_breaths), look["quiet"], rate))
                if not n:           # nothing to replace them with: turned down instead, never silenced
                    how, bed = "reduce", None
                    report["breaths"]["how"] = "reduce (no room noise to replace them with)"
            breathed = temp("br")
            await in_background(lambda: treat_breaths(a, breathed, treated, how, settings["breath_db"], bed, rate, frames))
            a = breathed
        # 4. Classic noise reduction, de-essing, tone
        pre = temp("pre")
        found = loudness(await _run([ffmpeg, *heavy(settings, a, pre, look, classic, clip)], seconds,
                                    lambda done: say(0.75 + 0.08 * done, "Cleaning")))
        # 5. The level
        wanted = settings["loudness"] or None
        filters: list[str] = []
        if found is not None and (wanted is not None or settings["level"] != "off"):
            target = wanted if wanted is not None else found       # left as it is: evened out about where it was
            gain = min(30.0, target - found)
            filters = even(settings, gain, target)
            # The evening out and the ceiling take some loudness off: measured, and given back before the ceiling
            after = loudness(await _run([ffmpeg, *measure(pre, filters, rate)], seconds,
                                        lambda done: say(0.83 + 0.05 * done, "Setting the loudness")))
            if after is not None and abs(target - after) >= 0.1:
                filters = even(settings, gain, target, trim=min(12.0, max(-12.0, target - after)))
        lower = settings["gaps"] if gaps else 0
        last = temp("last") if lower else part
        now = loudness(await _run([ffmpeg, *finish(settings, pre, last, look, filters, bare=bool(lower))], seconds,
                                  lambda done: say(0.88 + 0.08 * done, "Writing the clean file")))
        # 6. The gaps between words turned down
        if lower:
            say(0.96, "Writing the clean file")
            await in_background(lambda: raw_to_wav(last, part, frames, rate, settings["bits"],
                                                   lambda s, n, x: x * final_gain(s, n, gaps, lower, found_breaths, rate)))
        say(1.0, "Writing the clean file")
        after_power = await in_background(lambda: wav_power(part, look["step"]))
        os.replace(part, dst)
    finally:
        for left in temps:
            with contextlib.suppress(OSError):
                left.unlink(missing_ok=True)
    report.update(was=found, loudness=now, lowered=lower,
                  floor_gaps={"before": floor_in(look["power"], look["step"], gaps),
                              "after": floor_in(after_power, look["step"], gaps)},
                  took=round(time.monotonic() - began, 1))
    return report


class Cleaner:
    """
    The clean stage of a recording's job: each of its runs gets a clean
    file, unless it has one made with the settings as they are now.

    Args:
        pipeline: the job queue (this registers itself as its clean worker)
        masters: gives a recording's runs (the files), by its stamp
        takes: the take log (LineCheck), which says when the words were
            said in each run and where each line begins
            (`speech_in_runs`, `lines_in_runs`, by stamp, then by the
            run's name as the session file has it: `audio_<stamp>/run_...wav`),
            and keeps where the breaths are (`note_breaths`)
    """

    def __init__(self, pipeline: Pipeline, masters: Callable[[str], list[Path]], takes: Any = None) -> None:
        self.pipeline, self.masters = pipeline, masters
        self.takes = takes
        self.settings = dict(DEFAULTS)
        self.tool = "ffmpeg"
        self.on_cleaned: Callable[[str, Path], Awaitable[None]] | None = None     # told after each run is cleaned (the check card)
        self.deepfilter = deepfilter_mod.find()
        self.cleaner: Callable[..., Awaitable[dict[str, Any]]] = clean
        pipeline.register("clean", self.work)

    def configure(self, saved: object, change: object = None) -> None:
        self.settings = settings_of(saved, change)

    def state(self) -> dict[str, Any]:
        """For the screens."""
        return {"settings": {**self.settings, "noise_level": noise_level(self.settings)}, "presets": PRESETS,
                "choices": {**{k: list(v) for k, v in CHOICES.items()}, "noise_level": [*NOISE_LEVELS, "custom"]}, "noiseSays": NOISE_SAYS,
                "available": shutil.which(self.tool) is not None, "deepfilter": self.deepfilter is not None}

    def settings_for(self, stamp: str) -> dict[str, Any]:
        """The settings one recording is cleaned with: as they are now, and the strength chosen for it if there is one."""
        facts = (self.pipeline.jobs.get(stamp) or {}).get("facts") or {}
        return {**self.settings, **NOISE_LEVELS.get(str(facts.get("noise_level")), {})}

    def from_takes(self, what: str, stamp: str, run: str) -> Any:
        """What the take log says of one run; None if it has nothing, or cannot be read (the level then finds the gaps)."""
        if self.takes is None:
            return None
        try:
            return getattr(self.takes, what)(stamp).get(run)
        except Exception:
            logger.exception("Could not read the take log for %s", run)
            return None

    @staticmethod
    def breaths_before(master: Path) -> list[tuple[float, float]] | None:
        """The breaths found when the run was last cleaned, if it has not changed since: no need to look again."""
        try:
            note = json.loads(note_path(master).read_text(encoding="utf-8"))
            if note.get("size") != master.stat().st_size:
                return None
            at = note["report"]["breaths"]["at"]
            return [(float(a), float(b)) for a, b in at]
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return None

    def cleaned(self, stamp: str) -> dict[str, Path]:
        """A recording's clean files that are there, by the name of the run each is of."""
        return {m.name: clean_path(m) for m in self.masters(stamp) if clean_path(m).is_file()}

    async def work(self, job: dict[str, Any], queue: Pipeline) -> str:
        stamp = job["stamp"]
        if self.settings.get("processing") == "off":
            raise Skip("Sound processing is off: raw only")
        if not self.masters(stamp):
            raise Skip("No sound kept to clean")
        tool = shutil.which(self.tool)
        if tool is None:
            raise RuntimeError("ffmpeg is not installed, so the sound cannot be cleaned")
        made, tried = 0, set()
        while True:
            # Looked at afresh each time round: a run recorded while this worked is cleaned too
            settings, runs = self.settings_for(stamp), self.masters(stamp)
            todo = [m for m in runs if not is_clean(m, settings) and m not in tried]
            if not todo:
                break
            master, at = todo[0], len(runs) - len(todo)
            tried.add(master)
            await queue.clear()

            def tell(done: float, words: str, at: int = at, of: int = len(runs)) -> None:
                queue.report(job, "clean", (at + done) / of, words + (f": run {at + 1} of {of}" if of > 1 else ""))
            run = f"{master.parent.name}/{master.name}"
            said, lines = self.from_takes("speech_in_runs", stamp, run), self.from_takes("lines_in_runs", stamp, run)
            report = await self.cleaner(master, clean_path(master), settings, tell=tell, ffmpeg=tool,
                                        words=said, deepfilter=self.deepfilter, lines=lines,
                                        breaths=self.breaths_before(master))
            note_path(master).write_text(json.dumps(
                {"settings": sound_of(settings), "size": master.stat().st_size, "report": report}, indent=1), encoding="utf-8")
            if self.takes is not None:
                with contextlib.suppress(Exception):
                    found = report.get("breaths") or {}
                    self.takes.note_breaths(stamp, run, found.get("at") or [], breath_label(found))
            if self.on_cleaned is not None:
                with contextlib.suppress(Exception):
                    await self.on_cleaned(stamp, master)
            made += 1
        job.setdefault("facts", {})["clean"] = len(self.cleaned(stamp))
        return f"{made} run{'' if made == 1 else 's'} cleaned" if made else "Already clean"
