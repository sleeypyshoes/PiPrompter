"""
The check after a recording (HANDOVER-sound.md, Part E). With the
setting on (cleaning `check`, on out of the box), each run cleaned puts a
card on the remote (never the prompter's screen): twenty seconds of it
with speech in, to hear raw, clean and enhanced (once made), and Keep,
Adjust or Skip. Skip keeps the clean files but has this recording's edit
and delivery go raw only (the job's `facts["versions"]`). Nobody need
answer: the clean stands and everything carries on.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import numpy as np

from .wavs import read_wav, wav_header, wav_info

EXCERPT_S = 20.0


def loudest_stretch(path: Path, seconds: float = EXCERPT_S) -> float:
    """Where the stretch of `seconds` with the most sound in it begins (speech, not pauses), in seconds."""
    rate, length = wav_info(path)
    if not rate or length <= seconds:
        return 0.0
    tenths: list[float] = []
    at = 0.0
    while at < length:
        _, x = read_wav(path, at, 60.0)
        step = max(1, rate // 10)
        whole = len(x) // step * step
        if whole:
            tenths.extend((x[:whole].astype(np.float64).reshape(-1, step) ** 2).mean(axis=1).tolist())
        at += 60.0
    power = np.asarray(tenths)
    span = int(seconds * 10)
    if len(power) <= span:
        return 0.0
    sums = np.convolve(power, np.ones(span), "valid")
    return round(int(np.argmax(sums)) / 10, 1)


def excerpt(src: Path, dst: Path, start: float, seconds: float = EXCERPT_S) -> bool:
    """A 24-bit piece of a WAV, for a phone to play. False if the file is not there."""
    rate, _ = wav_info(src) if Path(src).is_file() else (0, 0)
    if not rate:
        return False
    _, x = read_wav(src, start, seconds)
    dst.parent.mkdir(parents=True, exist_ok=True)
    with open(dst, "wb") as f:
        f.write(wav_header(rate, len(x), 1, 24))
        whole = np.round(np.clip(x, -1, 1 - 1 / 8388608) * 8388607).astype("<i4")
        f.write(whole.view(np.uint8).reshape(-1, 4)[:, :3].tobytes())
    return True


class CleanCheck:
    """The card: one at a time, the latest run cleaned."""

    def __init__(self, folder: Path) -> None:
        self.folder = Path(folder)
        self.card: dict[str, Any] | None = None

    def file(self, kind: str) -> Path:
        return self.folder / f"{kind}.wav"

    def offer(self, stamp: str, name: str, master: Path, clean: Path, enhanced: Path | None = None) -> dict[str, Any]:
        """A run was cleaned: its card, with the three pieces cut from the same place."""
        start = loudest_stretch(master)
        have = {"raw": excerpt(master, self.file("raw"), start), "clean": excerpt(clean, self.file("clean"), start),
                "enhanced": bool(enhanced) and excerpt(enhanced, self.file("enhanced"), start)}
        if not have["enhanced"]:
            self.file("enhanced").unlink(missing_ok=True)
        self.card = {"stamp": stamp, "name": name, "run": master.name, "from": start, "have": have,
                     "made": time.time(), "answer": None}
        return self.card

    def enhanced(self, stamp: str, master: Path, enhanced: Path) -> bool:
        """The enhanced version of the run on the card arrived: added to it."""
        card = self.card
        if card is None or card["stamp"] != stamp or card["run"] != master.name or card["answer"] is not None:
            return False
        card["have"]["enhanced"] = excerpt(enhanced, self.file("enhanced"), card["from"])
        card["made"] = time.time()
        return card["have"]["enhanced"]

    def answer(self, what: str) -> dict[str, Any] | None:
        """keep, adjust (the card stays, for Clean again) or skip. Returns the card answered."""
        if self.card is None or what not in ("keep", "adjust", "skip"):
            return None
        self.card["answer"] = None if what == "adjust" else what
        card = self.card
        if what != "adjust":
            self.card = None
        return card

    def state(self) -> dict[str, Any]:
        return {"card": self.card}
