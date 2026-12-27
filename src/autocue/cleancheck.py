"""
Hearing a recording's sound: as recorded, cleaned on the prompter, and
enhanced online. The screens play the files themselves (sound-pick.js),
so nothing is cut or copied for it: what is worked out here is a small
picture of each and how loud its speech is, so that one version is not
liked better for being louder.

`Kept` is which of them the user chose for a recording (the job's
`facts["sound"]`): it is the one switched on in the edit. Nobody has to
choose. Without a choice the cleaned is on, and the others are beside it,
switched off.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np

from .wavs import read_wav, wav_info

KINDS = ("raw", "clean", "enhanced")
BARS = 160              # in the picture of a run
LOOK_S = 0.15           # of the sound under each bar is looked at: a long run costs no more than a short one

_seen: dict[tuple[str, int, int], dict[str, Any]] = {}


def look(path: Path) -> dict[str, Any] | None:
    """How long a WAV is, its picture (0 to 100 a bar) and how loud its speech is in dB. None if it cannot be read."""
    try:
        about = path.stat()
        key = (str(path), about.st_size, int(about.st_mtime))
        if key in _seen:
            return _seen[key]
        rate, seconds = wav_info(path)
        if not rate or seconds <= 0:
            return None
        step, peaks, power = seconds / BARS, [], []
        for n in range(BARS):
            _, x = read_wav(path, n * step, min(LOOK_S, step))
            peaks.append(float(np.abs(x).max()) if len(x) else 0.0)
            power.append(float((x.astype(np.float64) ** 2).mean()) if len(x) else 0.0)
    except (OSError, ValueError):
        return None
    loud = np.sort(np.asarray(power))[-max(1, BARS * 3 // 10):].mean()        # the speech, not the pauses
    top = max(peaks) or 1.0
    found = {"seconds": round(seconds, 2), "bars": [round(100 * (p / top) ** 0.7) for p in peaks],
             "db": round(10 * float(np.log10(max(loud, 1e-10))), 1)}
    if len(_seen) > 200:
        _seen.clear()
    _seen[key] = found
    return found


def run_sound(files: dict[str, Path]) -> dict[str, Any] | None:
    """One run: its versions that are there, each with its picture and how far to turn it down to match the quietest."""
    have = {kind: found for kind in KINDS if kind in files and files[kind].is_file() and (found := look(files[kind])) is not None}
    if "raw" not in have:
        return None
    speech = [v["db"] for v in have.values() if v["db"] > -70]
    quiet = min(speech) if speech else 0.0
    return {"seconds": have["raw"]["seconds"],
            "have": {kind: {"bars": v["bars"], "gain": round(min(1.0, 10 ** ((quiet - v["db"]) / 20)), 3)} for kind, v in have.items()}}


def first_loud(run: dict[str, Any]) -> float:
    """About where the speaking starts, from the picture of the sound: for a recording with no words noted. Seconds."""
    bars = run["have"]["raw"]["bars"]
    loud = max(bars, default=0) * 0.4
    at = next((i for i, bar in enumerate(bars) if loud and bar >= loud), 0)
    return round(max(0.0, (at - 1) / max(1, len(bars)) * float(run["seconds"])), 2)


def used(kept: str | None, runs: list[dict[str, Any]], versions: str = "all") -> str:
    """The version the edit has switched on: the one kept if it is there, else the cleaned."""
    have = {kind for run in runs for kind in run["have"]}
    if kept in have:
        return str(kept)
    if versions == "raw":
        return "raw"
    return next((kind for kind in ("clean", "enhanced") if kind in have), "raw")


class CleanCheck:
    """The one message that sound was cleaned: which recordings since the last answer, the latest last."""

    def __init__(self) -> None:
        self.waiting: dict[str, str] = {}

    def offer(self, stamp: str, name: str) -> None:
        self.waiting.pop(stamp, None)
        self.waiting[stamp] = name

    def answer(self, stamp: str | None = None) -> None:
        """Heard, kept or closed: it is not asked about again."""
        if stamp is None:
            self.waiting.clear()
        else:
            self.waiting.pop(stamp, None)

    def state(self) -> dict[str, Any]:
        return {"waiting": [{"stamp": s, "name": n} for s, n in self.waiting.items()]}
