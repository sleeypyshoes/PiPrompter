# SPDX-License-Identifier: MIT
# See LICENSE file for details

"""
The edit of a recording made in audio mode: no footage, so nothing to sync.
A session folder like the video one, laid out for a sound editor:

    Audio/Raw/      each run as recorded (the masters)
    Audio/Clean/    each run cleaned (where it has been)
    <script> - Audition.xml        the Cutdown: the take to use of each line,
                                   cut together, the clean sound on track 1 and
                                   the raw on track 2 (switched off), cut at the
                                   same points, with room to pull either end out
    <script> - Takes.xml           every run whole, clean and raw, a marker on
                                   each take
    <script> - Voiceover.wav       the Cutdown played out, clean (raw where a
                                   run has not been cleaned), a 10 ms fade at
                                   each cut: ready with no editor at all
    <script> - Voiceover raw.wav   the same from the raw sound
    <script>.srt, <script> - cut list.csv, READ ME FIRST.txt, Session/

Both XML files are Final Cut Pro 7 XML (xmeml 4), which Audition opens as a
multitrack session, as do Premiere and Resolve. Files are named bare, as in
the video edit, so the editor asks once where they are.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

import numpy as np

from .edl import rate_xml
from .wavs import read_wav, wav_header

FADE = 0.010        # seconds of fade at each cut of the finished voiceover
BITS = 24           # the finished voiceover's depth

READ_ME = """READ ME FIRST

This folder is one voiceover from the Autocue prompter, ready to use or to edit.

0. The quick way, on Windows with Adobe Audition: double-click
   "Open in Audition (Windows).bat". It points the session at the sound files
   wherever you have put this folder and opens the Cutdown in Audition.

1. Ready to use, no editor needed:
     "{name} - Voiceover.wav"      the take the reader chose of each line, cut
                                   together in script order, cleaned.
     "{name} - Voiceover raw.wav"  the same cut from the sound as recorded.

2. To edit it in Adobe Audition: File, Open, and choose "{name} - Audition.xml".
   It opens as a multitrack session, the Cutdown:
     Track 1  the clean sound
     Track 2  the raw sound, cut at the same points (switched off: turn it on to
              hear the raw, or swap a piece for its raw version)
   Every cut is into the whole recording, so either end of any piece can be
   pulled out for a breath or a fade. If Audition asks where the files are,
   point it at Audio/Clean, then Audio/Raw.
   "{name} - Takes.xml" opens every run whole, clean and raw, with a marker on
   each take (L3 T2: line 3, take 2), to find another take of a line.
   Premiere Pro and DaVinci Resolve import the same XML files.

3. Which sound is which:
     Audio/Raw/    the microphone as recorded, one file for each run from Start
                   to Stop. Never changed.
     Audio/Clean/  the same runs cleaned on the prompter (noise, rumble, mouth
                   clicks, level), the same length, so they line up with the raw.
{unclean}
"{name}.srt" is subtitles timed to the voiceover; the cut list says which take
of each line was used.
"""


def _frames(seconds: float, fps: float) -> int:
    return max(0, round(seconds * fps))


def _tc(seconds: float, fps: float) -> str:
    total, base = _frames(seconds, fps), round(fps)
    return (f"{total // (base * 3600) % 24:02d}:{total // (base * 60) % 60:02d}:"
            f"{total // base % 60:02d}:{total % base:02d}")


class _Files:
    """Each sound file described once in an XML, and pointed to after that."""

    def __init__(self, fps: float) -> None:
        self.fps, self.ids = fps, {}

    def xml(self, run: dict[str, Any], clean: bool) -> str:
        path: Path = run["clean"] if clean else run["path"]
        if path.name in self.ids:
            return f'<file id="{self.ids[path.name]}"/>'
        self.ids[path.name] = f"file-{len(self.ids) + 1}"
        rate = rate_xml(self.fps)
        return (f'<file id="{self.ids[path.name]}"><name>{escape(path.name)}</name>'
                f'<pathurl>{escape(path.name)}</pathurl>{rate}'
                f'<duration>{_frames(run["seconds"], self.fps)}</duration>'
                f'<timecode>{rate}<string>{_tc(run["tc"], self.fps)}</string>'
                f'<frame>{_frames(run["tc"], self.fps)}</frame><displayformat>NDF</displayformat></timecode>'
                f'<media><audio><samplecharacteristics><depth>{24 if clean else run.get("bits", 32)}</depth>'
                f'<samplerate>{run["rate"]}</samplerate></samplecharacteristics>'
                f'<channelcount>1</channelcount></audio></media></file>')


def _sequence(name: str, fps: float, tracks: list[tuple[bool, list[str]]], length: int, rate: int,
              markers: list[tuple[str, int]] | None = None) -> str:
    """One timeline: its audio tracks (on or off, and their clip items) and its markers."""
    r = rate_xml(fps)
    marks = "".join(f"<marker><name>{escape(label)}</name><comment></comment><in>{at}</in><out>-1</out></marker>"
                    for label, at in markers or [])
    audio = "".join(f'<track><enabled>{"TRUE" if on else "FALSE"}</enabled><locked>FALSE</locked>{"".join(items)}</track>'
                    for on, items in tracks)
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n<xmeml version="4">'
            f'<sequence id="sequence-1"><name>{escape(name)}</name><duration>{length}</duration>{r}'
            f'<timecode>{r}<string>00:00:00:00</string><frame>0</frame><displayformat>NDF</displayformat></timecode>'
            f'{marks}<media><video><format><samplecharacteristics>{r}<width>1920</width><height>1080</height>'
            f'<pixelaspectratio>square</pixelaspectratio></samplecharacteristics></format><track/></video>'
            f'<audio><numOutputChannels>1</numOutputChannels><format><samplecharacteristics><depth>24</depth>'
            f'<samplerate>{rate}</samplerate></samplecharacteristics></format>{audio}</audio></media>'
            '</sequence></xmeml>\n')


def _item(n: str, label: str, run: dict[str, Any], files: _Files, clean: bool, at: int, first: int, last: int,
          fps: float) -> str:
    return (f'<clipitem id="clipitem-{n}"><name>{escape(label)}</name>'
            f'<duration>{_frames(run["seconds"], fps)}</duration>{rate_xml(fps)}'
            f'<start>{at}</start><end>{at + last - first}</end><in>{first}</in><out>{last}</out>'
            f'{files.xml(run, clean)}<sourcetrack><mediatype>audio</mediatype><trackindex>1</trackindex></sourcetrack>'
            '</clipitem>')


def cutdown_xml(name: str, fps: float, cuts: list[dict[str, Any]], runs: dict[str, dict[str, Any]]) -> str:
    """The take to use of each line end to end: clean on track 1, raw on track 2 (off), cut at the same frames."""
    files, clean, raw, at = _Files(fps), [], [], 0
    for n, cut in enumerate(cuts, start=1):
        run = runs[cut["run"]]
        first = _frames(cut["start"], fps)
        last = first + _frames(cut["seconds"], fps)
        if last <= first:
            continue
        clean.append(_item(f"c{n}", cut["name"], run, files, True, at, first, last, fps))
        raw.append(_item(f"r{n}", cut["name"], run, files, False, at, first, last, fps))
        at += last - first
    rate = next(iter(runs.values()))["rate"] if runs else 48000
    return _sequence(f"{name} - Cutdown", fps, [(True, clean), (False, raw)], at, rate)


def takes_xml(name: str, fps: float, runs: dict[str, dict[str, Any]]) -> str:
    """Every run whole, one after another, clean over raw, with a marker on each take."""
    files, clean, raw, marks, at = _Files(fps), [], [], [], 0
    for n, run in enumerate(runs.values(), start=1):
        last = _frames(run["seconds"], fps)
        if last <= 0:
            continue
        label = run["path"].stem
        clean.append(_item(f"c{n}", label, run, files, True, at, 0, last, fps))
        raw.append(_item(f"r{n}", label, run, files, False, at, 0, last, fps))
        marks += [(take["label"], at + _frames(take["at"], fps)) for take in run["takes"]]
        at += last + _frames(1.0, fps)          # a second's gap between runs
    rate = next(iter(runs.values()))["rate"] if runs else 48000
    return _sequence(f"{name} - Takes", fps, [(True, clean), (False, raw)], at, rate, marks)


def render(cuts: list[dict[str, Any]], runs: dict[str, dict[str, Any]], target: Path, clean: bool,
           fade: float = FADE) -> float:
    """
    The cutdown played out to one 24-bit WAV, piece by piece (never the
    whole read in memory), a short fade at each cut. Returns its length.
    """
    rate = next(iter(runs.values()))["rate"] if runs else 48000
    sizes = [max(0, round(cut["seconds"] * rate)) for cut in cuts]
    total = sum(sizes)
    part = target.with_name(target.name + ".part")
    with open(part, "wb") as out:
        out.write(wav_header(rate, total, 1, BITS))
        for cut, size in zip(cuts, sizes, strict=True):
            if not size:
                continue
            run = runs[cut["run"]]
            source = run["clean"] if clean else run["path"]
            got, sound = read_wav(source, cut["start"], cut["seconds"])
            if got != rate and len(sound):        # a run at another rate: brought to the voiceover's
                sound = np.interp(np.linspace(0, len(sound) - 1, round(len(sound) * rate / got)),
                                  np.arange(len(sound)), sound).astype(np.float32)
            piece = np.zeros(size, dtype=np.float32)
            piece[:min(size, len(sound))] = sound[:size]
            ramp = min(size // 2, round(fade * rate))
            if ramp:
                shape = np.linspace(0.0, 1.0, ramp, dtype=np.float32)
                piece[:ramp] *= shape
                piece[-ramp:] *= shape[::-1]
            whole = np.round(np.clip(piece, -1.0, 1.0 - 1 / 8388608) * 8388607).astype("<i4")
            out.write(whole.view(np.uint8).reshape(-1, 4)[:, :3].tobytes())
    part.replace(target)
    return total / rate


def make(root: Path, name: str, fps: float, cuts: list[dict[str, Any]], runs: dict[str, dict[str, Any]],
         texts: dict[str, str], session_files: list[Path], say=print) -> dict[str, Any]:
    """
    The session folder at `root`. `runs` by their file name, each with
    `path` (the raw master), `clean` (its clean file, or None), `seconds`,
    `rate`, `bits`, `tc` (time of day it began, seconds since midnight)
    and `takes` ([{label, at}], `at` seconds into the run). `cuts` in
    order, each `{run, name, start, seconds}` (seconds into the run).
    `texts`: file name in the folder to its text. Returns what was made.
    """
    raw_dir, clean_dir, session = root / "Audio" / "Raw", root / "Audio" / "Clean", root / "Session"
    for folder in (raw_dir, clean_dir, session):
        folder.mkdir(parents=True, exist_ok=True)
    unclean = [key for key, run in runs.items() if run.get("clean") is None]
    placed: dict[str, dict[str, Any]] = {}
    for key, run in runs.items():
        shutil.copy2(run["path"], raw_dir / run["path"].name)
        if run.get("clean") is not None:
            shutil.copy2(run["clean"], clean_dir / run["clean"].name)
        # Not cleaned: the raw stands in on the clean track, so the edit still plays
        placed[key] = {**run, "path": raw_dir / run["path"].name,
                       "clean": clean_dir / run["clean"].name if run.get("clean") is not None else raw_dir / run["path"].name}
    say(f"{len(runs)} run{'' if len(runs) == 1 else 's'}, {len(runs) - len(unclean)} cleaned")
    (root / f"{name} - Audition.xml").write_text(cutdown_xml(name, fps, cuts, placed), encoding="utf-8")
    (root / f"{name} - Takes.xml").write_text(takes_xml(name, fps, placed), encoding="utf-8")
    seconds = render(cuts, placed, root / f"{name} - Voiceover.wav", clean=True)
    render(cuts, placed, root / f"{name} - Voiceover raw.wav", clean=False)
    say(f"Voiceover: {len(cuts)} piece{'' if len(cuts) == 1 else 's'}, {seconds:.1f} s")
    for filename, text in texts.items():
        (root / filename).write_text(text, encoding="utf-8")
    for path in session_files:
        if path.is_file():
            shutil.copy2(path, session / path.name)
    from .conform import launcher
    launcher.write(root, audition=True)
    note = ("\nNot cleaned (the raw sound stands in on the clean track and in the clean voiceover):\n" +
            "".join(f"     {key}\n" for key in unclean)) if unclean else ""
    (root / "READ ME FIRST.txt").write_text(READ_ME.format(name=name, unclean=note), encoding="utf-8")
    return {"seconds": round(seconds, 2), "pieces": len(cuts), "runs": len(runs), "unclean": len(unclean)}
