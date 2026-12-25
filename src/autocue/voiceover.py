# SPDX-License-Identifier: MIT
# See LICENSE file for details

"""
The edit of a recording made in audio mode: no footage, so nothing to sync.
A session folder like the video one, laid out for a sound editor:

    Audio/<script> - Sound 1 Original[, part N].wav   each run as recorded (the masters)
    Audio/<script> - Sound 2 Cleaned[, part N].wav    each run cleaned on the prompter (where it has been)
    Audio/<script> - Sound 3 Enhanced[, part N].wav   each run cleaned online (where it has been)
    XML/<script> - Audition.xml    the Cutdown: the take to use of each line,
                                   cut together, a track a version in that
                                   order, one of them switched on, all cut at
                                   the same points, with room to pull either
                                   end out
    XML/<script> - Takes.xml       every run whole, in each version, a marker
                                   on each take and each breath
    <script> - Voiceover 1 Original.wav, 2 Cleaned.wav, 3 Enhanced.wav
                                   the Cutdown played out from each, a 10 ms
                                   fade at each cut: ready with no editor at all

The names are the video edit's (conform.cli.SOUND_NAMES) and the player's. The
one switched on is the one the user kept, else the cleaned.

Which versions go in is the Delivery setting "Versions to send": all of
them (out of the box), the clean and enhanced only, or the raw only.
    <script>.srt, <script> - cut list.csv, READ ME FIRST.txt, Misc/Session/

Both XML files are Final Cut Pro 7 XML (xmeml 4), which Audition opens as a
multitrack session, as do Premiere and Resolve. Files are named bare, as in
the video edit, so the editor asks once where they are.
"""

from __future__ import annotations

import contextlib
import shutil
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

import numpy as np

from .conform.cli import SOUND_NAMES
from .edl import rate_xml
from .wavs import read_wav, wav_header

FADE = 0.010        # seconds of fade at each cut of the finished voiceover
BITS = 24           # the finished voiceover's depth

FOLDERS = {"raw": "Raw", "clean": "Clean", "enhanced": "Enhanced"}        # where they were up to 0.11.11
VERSIONS = ("all", "processed", "raw")
ROOM_NAME = "Room tone.wav"
SAYS = {"raw": "the microphone exactly as it was recorded",
        "clean": "the same, with the noise taken down and the loudness evened on the prompter",
        "enhanced": "the same, cleaned online by Auphonic"}

READ_ME = """READ ME FIRST

This folder is one voiceover from the Autocue prompter, ready to use or to edit.

0. The quick way, on Windows with Adobe Audition: double-click
   "Open in Audition (Windows).bat". It points the session at the sound files
   wherever you have put this folder and opens the Cutdown in Audition.

1. Ready to use, no editor needed:
{ready}
2. To edit it in Adobe Audition: File, Open, and choose "{name} - Audition.xml",
   in the XML folder if there is one.
   It opens as a multitrack session, the Cutdown:
{tracks}   All are cut at the same points. To hear another, mute the one that is on and
   switch on the one you want: it stays in step. Every cut is into the whole
   recording, so either end of any piece can be pulled out for a breath or a
   fade. If Audition asks where the files are, point it at the Audio folder.
   "{name} - Takes.xml", beside it, opens every run whole, in each version, with a marker on
   each take (L3 T2: line 3, take 2) and on each breath, to find another take of
   a line. Premiere Pro and DaVinci Resolve import the same XML files.

3. Which sound is which, in the Audio folder:
{sounds}   All are the same length and line up to the sample.
{unclean}
"{name}.srt" is subtitles timed to the voiceover; the cut list says which take
of each line was used.
"""


def kinds_of(runs: dict[str, dict[str, Any]], versions: str) -> list[str]:
    """The versions that go in, in the order they are numbered: the enhanced only if some run has it, the raw unless left out."""
    return [kind for kind in SOUND_NAMES if (versions != "processed" if kind == "raw" else versions != "raw")
            and (kind != "enhanced" or any(run.get("enhanced") is not None for run in runs.values()))]


def heard_of(kinds: list[str], kept: str | None) -> str:
    """The one switched on: the one the user kept, else the cleaned, as in the video edit."""
    return next(k for k in (kept, "clean", "enhanced", "raw") if k in kinds)


def _label(run: dict[str, Any], kind: str, name: str) -> str:
    """What a clip is called: the sound it really is (another may stand in), and its piece. The XML has no names for tracks."""
    return f"Sound {SOUND_NAMES[run.get('is', {}).get(kind, kind)]} - {name}"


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

    def xml(self, run: dict[str, Any], kind: str) -> str:
        path: Path = run[kind]
        clean = kind != "raw"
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


def _item(n: str, label: str, run: dict[str, Any], files: _Files, kind: str, at: int, first: int, last: int,
          fps: float) -> str:
    return (f'<clipitem id="clipitem-{n}"><name>{escape(label)}</name>'
            f'<duration>{_frames(run["seconds"], fps)}</duration>{rate_xml(fps)}'
            f'<start>{at}</start><end>{at + last - first}</end><in>{first}</in><out>{last}</out>'
            f'{files.xml(run, kind)}<sourcetrack><mediatype>audio</mediatype><trackindex>1</trackindex></sourcetrack>'
            '</clipitem>')


def cutdown_xml(name: str, fps: float, cuts: list[dict[str, Any]], runs: dict[str, dict[str, Any]],
                kinds: tuple[str, ...] | list[str] = ("raw", "clean"), heard: str = "clean") -> str:
    """The take to use of each line end to end: one track a version, one on and the rest off, cut at the same frames."""
    files, tracks, at = _Files(fps), {k: [] for k in kinds}, 0
    for n, cut in enumerate(cuts, start=1):
        run = runs[cut["run"]]
        first = _frames(cut["start"], fps)
        last = first + _frames(cut["seconds"], fps)
        if last <= first:
            continue
        for kind in kinds:
            tracks[kind].append(_item(f"{kind[0]}{n}", _label(run, kind, cut["name"]), run, files, kind, at, first, last, fps))
        at += last - first
    rate = next(iter(runs.values()))["rate"] if runs else 48000
    return _sequence(f"{name} - Cutdown", fps, [(k == heard, tracks[k]) for k in kinds], at, rate)


def takes_xml(name: str, fps: float, runs: dict[str, dict[str, Any]],
              kinds: tuple[str, ...] | list[str] = ("raw", "clean"), heard: str = "clean") -> str:
    """Every run whole, one after another, a track a version, with a marker on each take and each breath."""
    files, tracks, marks, at = _Files(fps), {k: [] for k in kinds}, [], 0
    for n, run in enumerate(runs.values(), start=1):
        last = _frames(run["seconds"], fps)
        if last <= 0:
            continue
        label = run["path"].stem
        for kind in kinds:
            tracks[kind].append(_item(f"{kind[0]}{n}", _label(run, kind, label), run, files, kind, at, 0, last, fps))
        found = [(take["label"], at + _frames(take["at"], fps)) for take in run["takes"]]
        how = run.get("breaths_how") or "found"
        found += [(f"breath, {how}", at + _frames(a, fps)) for a, _b in run.get("breaths") or []]
        marks += sorted(found, key=lambda m: m[1])
        at += last + _frames(1.0, fps)          # a second's gap between runs
    rate = next(iter(runs.values()))["rate"] if runs else 48000
    return _sequence(f"{name} - Takes", fps, [(k == heard, tracks[k]) for k in kinds], at, rate, marks)


def render(cuts: list[dict[str, Any]], runs: dict[str, dict[str, Any]], target: Path, kind: str,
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
            source = run[kind]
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


def _clear_old(root: Path, name: str, runs: dict[str, dict[str, Any]]) -> None:
    """What an edit made before this one left here: other names for the same sounds, or a version that is not to go in now."""
    old = [root / f"{name} - Voiceover{which}.wav" for which in ("", " clean", " raw", *(f" {n}" for n in SOUND_NAMES.values()))]
    old += [root / "Audio" / folder / f"{'' if kind == 'raw' else kind + '_'}{run['path'].name}"
            for kind, folder in FOLDERS.items() for run in runs.values()]
    old += [root / "Audio" / "Enhanced" / f"clean_{run['path'].name}" for run in runs.values()]
    old += [root / "Audio" / f"{name} - Sound {n}{part}.wav" for n in SOUND_NAMES.values()
            for part in ("", *(f", part {i}" for i in range(1, len(runs) + 1)))]
    for path in old:
        path.unlink(missing_ok=True)
    for folder in FOLDERS.values():
        with contextlib.suppress(OSError):
            (root / "Audio" / folder).rmdir()                  # only if it is empty


def make(root: Path, name: str, fps: float, cuts: list[dict[str, Any]], runs: dict[str, dict[str, Any]],
         texts: dict[str, str], session_files: list[Path], say=print, versions: str = "all",
         room: Path | None = None, kept: str | None = None, logs: list[Path] = ()) -> dict[str, Any]:
    """
    The session folder at `root`. `runs` by their file name, each with
    `path` (the raw master), `clean` and `enhanced` (those files, or
    None), `seconds`, `rate`, `bits`, `tc` (time of day it began, seconds
    since midnight), `takes` ([{label, at}], `at` seconds into the run)
    and `breaths` ([[start, end]], seconds) with `breaths_how`. `cuts` in
    order, each `{run, name, start, seconds}` (seconds into the run).
    `texts`: file name in the folder to its text. `versions`: all,
    processed (clean and enhanced) or raw. `room`: the room tone recorded
    before the read, if there is one (copied as Audio/Room tone.wav).
    `kept`: the version the user chose, which is then the one heard.
    `logs`: multicam's logs of its takes, for Session/takes.
    Returns what was made.
    """
    kinds = kinds_of(runs, versions if versions in VERSIONS else "all")
    heard = heard_of(kinds, kept)
    from .conform.cli import places
    where = places(root)
    session, audio, xml = where["session"], where["audio"], where["xml"]
    for folder in (session, audio, xml):
        folder.mkdir(parents=True, exist_ok=True)
    _clear_old(root, name, runs)
    unclean = [key for key, run in runs.items() if run.get("clean") is None]
    unenhanced = [key for key, run in runs.items() if run.get("enhanced") is None]
    placed: dict[str, dict[str, Any]] = {}
    for n, (key, run) in enumerate(runs.items(), start=1):
        given = {"raw": run["path"], "clean": run.get("clean"), "enhanced": run.get("enhanced")}
        here = {**run, "is": {}}
        part = f", part {n}" if len(runs) > 1 else ""
        for kind in kinds:
            # A version a run lacks: the next best stands in, under its own name, so every track plays through
            real = kind if given[kind] is not None else "clean" if kind == "enhanced" and given["clean"] is not None else "raw"
            target = audio / f"{name} - Sound {SOUND_NAMES[real]}{part}.wav"
            if real not in here["is"].values():
                shutil.copy2(given[real], target)
            here[kind], here["is"][kind] = target, real
        here["path"] = Path(run["path"].name)      # names the run on the Takes timeline
        placed[key] = here
    say(f"{len(runs)} run{'' if len(runs) == 1 else 's'}, {len(runs) - len(unclean)} cleaned, {len(runs) - len(unenhanced)} enhanced")
    (xml / f"{name} - Audition.xml").write_text(cutdown_xml(name, fps, cuts, placed, kinds, heard), encoding="utf-8")
    (xml / f"{name} - Takes.xml").write_text(takes_xml(name, fps, placed, kinds, heard), encoding="utf-8")
    seconds = 0.0
    for kind in kinds:
        seconds = render(cuts, placed, root / f"{name} - Voiceover {SOUND_NAMES[kind]}.wav", kind)
    say(f"Voiceover: {len(cuts)} piece{'' if len(cuts) == 1 else 's'}, {seconds:.1f} s")
    for filename, text in texts.items():
        (root / filename).write_text(text, encoding="utf-8")
    for path in session_files:
        if path.is_file():
            shutil.copy2(path, session / path.name)
    for path in logs:
        (session / "takes").mkdir(exist_ok=True)
        shutil.copy2(path, session / "takes" / path.name)
    if room is not None and room.is_file():
        shutil.copy2(room, audio / ROOM_NAME)
    from .conform import launcher
    launcher.write(root, audition=True)
    on = "     (this is the one switched on)"
    ready = "   The read the reader chose of each line, cut together in script order:\n"
    ready += "".join(f'     "{name} - Voiceover {SOUND_NAMES[k]}.wav"{on if k == heard and len(kinds) > 1 else ""}\n' for k in kinds)
    tracks = "".join(f"     Track {i}  Sound {SOUND_NAMES[k]}{'' if k == heard else ' (switched off)'}\n" for i, k in enumerate(kinds, start=1))
    sounds = "".join(f"     Sound {SOUND_NAMES[k]}: {SAYS[k]}.\n" for k in kinds)
    note = ""
    if unclean and "clean" in kinds:
        note += ("\nNot cleaned (the original stands in on the Cleaned track):\n" + "".join(f"     {key}\n" for key in unclean))
    if "enhanced" in kinds and unenhanced:
        note += ("\nNot enhanced (the next best stands in on the Enhanced track):\n" + "".join(f"     {key}\n" for key in unenhanced))
    if room is not None and room.is_file():
        note += (f"\n\"Audio/{ROOM_NAME}\" is the room with nobody speaking, recorded before the read: lay it\n"
                 "under a cut or a pause that needs the room's sound.\n")
    (root / "READ ME FIRST.txt").write_text(READ_ME.format(name=name, ready=ready, tracks=tracks, unclean=note,
                                                           sounds=sounds), encoding="utf-8")
    return {"seconds": round(seconds, 2), "pieces": len(cuts), "runs": len(runs), "unclean": len(unclean),
            "enhanced": len(runs) - len(unenhanced) if "enhanced" in kinds else 0, "versions": kinds}
