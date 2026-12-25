"""
Clips with no sound to go by, put in step by the camera's own clock, and checked by their picture.

A camera's timecode runs on between its clips, so a clip that was matched by
its sound says how far that clock is from the prompter's. But the clock can
jump: on 23 December 2026 one went on by a second between two clips, and
silent clips placed by the ones after it were 26 frames out. So what one clip
says is only carried to another when nothing shows a jump between them, and
the picture is asked wherever there is one to compare it with.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

STEP = 0.08             # seconds: two clips of one camera that differ by more than this lie either side of a jump
DAY = 18 * 3600         # seconds: another recording's clips tell nothing if they are from further away than this
NOTE = "clocks.json"    # in Session: what this recording's clips say of their cameras' clocks, for the recordings beside it
ENOUGH = 2              # takes found by sound before a clip is taken as a witness


@dataclass
class Witness:
    """A clip put in step by its sound: its timecode, and how far the prompter's clock was from that."""
    timecode: float
    offset: float           # when it began on the prompter's clock, less its timecode
    clip: str = ""


@dataclass
class Guess:
    """When a silent clip began, going by its timecode, and what it rests on."""
    started: float
    by: str                 # the clip it was taken from
    between: bool           # clips either side of it agree, so no jump lies between


def guesses(timecode: float, witnesses: list[Witness]) -> list[Guess]:
    """
    When a clip with this timecode may have begun. One guess: from the
    nearest witness, with none on the far side to disagree. Two: the
    clock jumped somewhere between the witnesses before and after it, and
    the timecode cannot say on which side of the jump the clip is.
    """
    known = sorted(witnesses, key=lambda w: w.timecode)
    before = next((w for w in reversed(known) if w.timecode <= timecode), None)
    after = next((w for w in known if w.timecode > timecode), None)
    if before is not None and after is not None:
        if abs(before.offset - after.offset) <= STEP:
            near = min(before, after, key=lambda w: abs(w.timecode - timecode))
            return [Guess(timecode + near.offset, near.clip, True)]
        return [Guess(timecode + w.offset, w.clip, False) for w in (before, after)]
    only = before or after
    return [Guess(timecode + only.offset, only.clip, False)] if only is not None else []


def keep(session: Path, rows: list[dict[str, Any]]) -> None:
    """Note what a recording's clips say of their cameras' clocks."""
    if rows:
        (session / NOTE).write_text(json.dumps(rows, indent=1), encoding="utf-8")


def beside(notes: list[Path], camera: str, about: float) -> list[Witness]:
    """
    What the clips of other recordings of that day say of a camera's
    clock. camera: its model and serial number. Nothing, if its timecode
    stands still between its clips.
    """
    out: list[Witness] = []
    spans: set[tuple[float, float]] = set()
    for path in notes:
        try:
            rows = json.loads(path.read_text(encoding="utf-8"))
            mine = [r for r in rows if camera and r["camera"] == camera and abs(float(r["started"]) - about) < DAY]
            out += [Witness(float(r["timecode"]), float(r["started"]) - float(r["timecode"]), str(r["clip"])) for r in mine]
            spans |= {(float(r["timecode"]), float(r.get("seconds") or 0.0)) for r in mine}
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return [] if stands_still(sorted(spans)) else out


def stands_still(spans: list[tuple[float, float]]) -> bool:
    """Whether one clip's timecode goes on from another's to the frame, clip by clip (timecode, seconds): it only runs while recording."""
    return any(length and abs(b - a - length) <= 0.1 for (a, length), (b, _) in zip(spans, spans[1:], strict=False))


# ---------------------------------------------------------------- by the picture

WIDE, HIGH, BLOCK = 320, 180, 10
STRETCH = 16.0          # seconds of picture compared at a time
REACH = 2.5             # seconds: how far from the guess the true place is looked for
MATCH = 0.5             # how alike the movement must be (1 = the same)
CLEAR = 0.12            # and by how much more than anywhere else
TIME = 90.0             # seconds one stretch may take to read: a slow computer goes without


def small(path: Path) -> Path:
    """The camera's own small copy of a clip, if it lies beside it or in the card's SUB folder: quicker to read, frame for frame the same."""
    names = (f"{path.stem}S03{path.suffix}", f"{path.stem}S03.MP4")
    return next((p for folder in (path.parent, path.parent / "Proxy", path.parent.parent / "SUB") for n in names if (p := folder / n).is_file()), path)


def movement(path: Path, start: float, seconds: float, fps: float) -> np.ndarray | None:
    """How much moves in the picture from frame to frame, evened out. None if it cannot be read."""
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        return None
    frames = round(seconds * fps)
    try:
        raw = subprocess.run([ffmpeg, "-v", "error", "-threads", "2", "-ss", f"{max(0.0, start):.4f}", "-i", str(small(path)), "-an",
                              "-vf", f"fps={fps:.6g},scale={WIDE}:{HIGH}:flags=fast_bilinear", "-frames:v", str(frames),
                              "-pix_fmt", "gray", "-f", "rawvideo", "-"], capture_output=True, timeout=TIME, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    pictures = np.frombuffer(raw[:len(raw) // (WIDE * HIGH) * WIDE * HIGH], np.uint8).reshape(-1, HIGH, WIDE)
    if len(pictures) < 4 * fps:
        return None
    moved = np.stack([np.abs(b.astype(np.int16) - a).reshape(HIGH // BLOCK, BLOCK, WIDE // BLOCK, BLOCK).mean(axis=(1, 3))
                      for a, b in zip(pictures, pictures[1:], strict=False)])
    moved = np.concatenate([moved[:1], moved])
    much = np.log(np.maximum(moved - np.median(moved, axis=0) - 0.5, 0).reshape(len(moved), -1).mean(axis=1) + 0.02)
    around = max(3, round(fps) | 1)
    return much - np.convolve(np.pad(much, around // 2, mode="edge"), np.ones(around) / around, "valid")


def alike(one: np.ndarray, other: np.ndarray, reach: int) -> tuple[float, float, float]:
    """Where `other` fits in `one`, which begins `reach` frames before it: (frames from the middle, how alike, how alike elsewhere at best)."""
    n = min(len(other), len(one) - 2 * reach)
    if n < 50:
        return 0.0, 0.0, 0.0
    fit = np.array([np.corrcoef(one[k:k + n], other[:n])[0, 1] for k in range(2 * reach + 1)])
    fit = np.nan_to_num(fit)
    best = int(fit.argmax())
    elsewhere = np.concatenate([fit[:max(0, best - 8)], fit[best + 9:]])
    part = 0.0
    if 0 < best < 2 * reach:
        a, b, c = fit[best - 1:best + 2]
        part = 0.5 * (a - c) / (a - 2 * b + c) if a - 2 * b + c else 0.0
    return best - reach + part, float(fit[best]), float(elsewhere.max()) if len(elsewhere) else 0.0


def by_picture(silent: Path, silent_seconds: float, other: Path, other_seconds: float, other_started: float, guess: float,
               fps: float) -> tuple[float, float] | None:
    """
    When a silent clip began, by its picture: what moves in it against
    what moves in another camera's clip that is in step, around the guess.
    (when, how alike), or None if the pictures do not say clearly.
    """
    first = max(guess + REACH, other_started) + 1.0
    last = min(guess + silent_seconds - REACH, other_started + other_seconds) - 1.0
    if last - first < 6.0:
        return None
    seconds = min(STRETCH, last - first)
    places = [first] if last - first < 2 * STRETCH else [first + (last - first - STRETCH) * x for x in (0.0, 0.5, 1.0)]
    reach = round(REACH * fps)
    found = []
    for at in places:
        one = movement(silent, at - guess - reach / fps, seconds + 2 * reach / fps, fps)
        two = movement(other, at - other_started, seconds, fps)
        if one is None or two is None:
            continue
        out, much, elsewhere = alike(one, two, reach)
        if much >= MATCH and much - elsewhere >= CLEAR and abs(out) < reach:
            found.append((out / fps, much))
    # Found further on in the silent clip than guessed: it began that much earlier. Stretches that say different things say nothing
    if not found or max(o for o, _ in found) - min(o for o, _ in found) > 1.5 / fps:
        return None
    return guess - float(np.median([o for o, _ in found])), float(np.median([m for _, m in found]))
