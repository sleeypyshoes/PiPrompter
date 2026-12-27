"""
Runs in which no line was made out: the mic was too quiet, or the words
were not found in the script. The cameras rolled and the sound was kept,
so it is a recording like any other: listed, its clips filed under it,
its edit the whole of each run. Until 22 Dec 2026 these were hidden, and
their clips had nowhere to go.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .safefile import free_stamp, write_safely
from .takes import timecode

SHORTEST = 5.0          # seconds: a shorter one left on the drive by an earlier version was a start pressed by mistake
HEARD = "nothing heard"      # how one is named in the lists
RUN = re.compile(r"run_\d+_(\d\d)-(\d\d)-(\d\d)\.wav")
TEXT = "(No words made out)"


def takes(runs: list[dict[str, Any]], fps: float) -> list[dict[str, Any]]:
    """One take for each run ({file, seconds, started, rate}): the whole of it."""
    out = []
    for n, run in enumerate(runs):
        end = run["started"] + run["seconds"]
        out.append({
            "id": n + 1, "time": datetime.fromtimestamp(end).isoformat(timespec="milliseconds"), "at": round(end, 3),
            "startTimecode": timecode(run["started"], fps), "timecode": timecode(end, fps),
            "sentence": n, "take": 1, "firstWord": 0, "lastWord": 0, "text": TEXT, "duration": round(run["seconds"], 3),
            "heard": "", "words": [], "online": "done", "audio": run["file"], "audioLead": 0.0, "audioLength": round(run["seconds"], 3),
            "audioRate": run["rate"], "falseStart": False, "retired": False, "restarts": 0, "rating": "", "ratedAt": 0.0,
            "whole": True, "master": run["file"], "masterAt": 0.0})
    return out


def write(folder: Path, stamp: str, runs: list[dict[str, Any]], fps: float = 25, again: bool = False, **about: Any) -> bool:
    """Make a recording of runs with no lines, unless there is one already (`again`: that is this one, with a run more). False if none is made."""
    session, lines = folder / f"session_{stamp}.json", folder / f"lines_{stamp}.jsonl"
    runs = [r for r in runs if r["seconds"] > 0]
    if not runs or (not again and (session.exists() or lines.exists())):
        return False
    made = takes(runs, fps)
    write_safely(lines, "".join(json.dumps(t, ensure_ascii=False) + "\n" for t in made), "utf-8", "\n")
    whole = {"version": 1, "name": "Untitled", "named": False, "script": None, "mode": "video", "events": [], **about,
             "unlined": True, "text": "\n\n".join(TEXT for _ in runs), "updated": made[-1]["at"], "takes": len(made), "lines": len(made), "fps": 25,
             "masters": [{"bits": 32, **r} for r in runs],
             "files": {"lines": lines.name, "cutlist": None, "audio": f"audio_{stamp}/"}}
    write_safely(session, json.dumps(whole, ensure_ascii=False), "utf-8", None)
    return True


def bare(folder: Path, began: float, clip: str, name: str = "", part: dict[str, Any] | None = None) -> str:
    """
    A recording for a clip that belongs to none: no sound of the prompter's, only what the camera shot. Named for the clip,
    or as given. part: the part of Studio's running order it is for, as a session filmed for one says it. Returns its stamp.
    """
    stamp = free_stamp(folder, began)
    write_safely(folder / f"lines_{stamp}.jsonl", "", "utf-8", None)
    about = {"version": 1, "name": name or f"Clip {clip}", "named": True, "script": None, "mode": "video", "events": [], "unlined": True, "text": "",
             "updated": began, "takes": 0, "lines": 0, "fps": 25, "masters": [], "files": {"lines": f"lines_{stamp}.jsonl", "cutlist": None, "audio": None},
             **({"for": part} if part else {})}
    write_safely(folder / f"session_{stamp}.json", json.dumps(about, ensure_ascii=False), "utf-8", None)
    return stamp


def look(folder: Path, but: str = "") -> list[str]:
    """Runs left with no recording by an earlier version, or by the power going: made ones now. Returns their stamps."""
    from .wavs import wav_info
    made = []
    for sound in sorted(folder.glob("audio_*")):
        stamp = sound.name[len("audio_"):]
        if stamp == but or (folder / f"session_{stamp}.json").exists() or (folder / f"lines_{stamp}.jsonl").exists():
            continue
        try:
            began = datetime.strptime(stamp, "%Y-%m-%d_%H-%M-%S")
        except ValueError:
            continue
        runs = []
        for path in sorted(sound.glob("run_*.wav")):
            clock = RUN.fullmatch(path.name)
            if clock is None:
                continue
            try:
                rate, seconds = wav_info(path)
            except (OSError, ValueError, EOFError):
                continue
            at = began.replace(hour=int(clock[1]), minute=int(clock[2]), second=int(clock[3]))
            if at < began - timedelta(seconds=5):
                at += timedelta(days=1)                 # it went on past midnight
            if seconds < SHORTEST:
                continue
            runs.append({"file": f"{sound.name}/{path.name}", "rate": rate, "seconds": round(seconds, 3), "started": at.timestamp()})
        if write(folder, stamp, runs, name=began.strftime("Session %d %b %Y %H.%M")):
            made.append(stamp)
    return made
