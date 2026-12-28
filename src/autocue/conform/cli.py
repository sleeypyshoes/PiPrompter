"""autocue-conform: line the takes of a session up with the cameras' clips and write the edit."""

from __future__ import annotations

import argparse
import contextlib
import json
import math
import os
import re
import shutil
import string
import sys
import tempfile
import time
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from .. import shoot, suite
from ..safefile import PART, write_safely
from ..storage import own_folder
from ..subtitles import without_fillers
from . import cameras as bodies
from . import cards as camera_cards
from . import check, clocks, launcher, live, media, sync
from . import pull as fetching
from .xml import Multi, Nest, Piece, Source, Timeline, project, run_on, sequence, url


@dataclass
class Placed:
    """A clip with its place on the Pi's clock, and where each take sits in it."""
    camera: str
    clip: media.Clip
    started: float | None = None            # on the Pi's clock (seconds), None if it could not be told
    rough: bool = False                     # placed by when the camera said it rolled, not by sound
    clock: bool = False                     # recorded by the Pi itself: placed by the Pi's own stamp on its first frame
    takes: dict[int, float] = field(default_factory=dict)      # take id -> where its WAV starts in the clip
    by_sound: dict[int, bool] = field(default_factory=dict)
    how: str = ""                           # placed with no sound to go by: in words, for the report
    pictured: bool = False                  # by its picture, held against another camera's
    heard: bool = False                     # by its sound all the same, but of the whole recording and not of a take
    alone: bool = False                     # by the camera's timecode and nothing else: to be looked at
    before: Placed | None = None            # the file this one carries on from, if the camera cut one recording into several

    def at(self, take_id: int) -> float | None:
        """Where a take's WAV starts in this clip: before it (negative) if the take began in the file before."""
        if take_id in self.takes:
            return self.takes[take_id]
        earlier = self.before.at(take_id) if self.before is not None else None
        return None if earlier is None or self.before is None else earlier - self.before.clip.seconds


def load(bundle: Path, out: Path) -> tuple[Path, dict[str, Any], list[dict[str, Any]], str]:
    """The folder of a session (a zip is unpacked into `out`), its session file, takes and the Pi's edit."""
    if bundle.is_file():
        out.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(bundle) as z:
            z.extractall(out)
        bundle = out
    sessions = sorted(bundle.glob("session_*.json"))
    lines = sorted(bundle.glob("lines_*.jsonl"))
    if not sessions or not lines:
        raise SystemExit(f"{bundle}: no session_*.json and lines_*.jsonl here. Download the Edit zip again from the "
                         "remote (older zips do not have them) and unpack it into this folder.")
    session = json.loads(sessions[-1].read_text(encoding="utf-8"))
    takes = [json.loads(line) for line in lines[-1].read_text(encoding="utf-8").splitlines() if line.strip()]
    edits = [p for p in sorted(bundle.glob("*.xml")) if "<clipitem" in p.read_text(encoding="utf-8", errors="replace")[:20000]
             and not p.stem.endswith(("_synced", "_cutdown"))]
    return bundle, session, takes, edits[-1].read_text(encoding="utf-8") if edits else ""


def places(root: Path) -> dict[str, Path]:
    """
    Where things go in a session folder. A folder made from a template
    keeps the template's own folders (found by name, any case): Video or
    Footage for the clips, Audio, XML for what is imported into the
    editor, Misc for the rest. Without them these plain names are used,
    as the suite's apps agree. A folder made before that has the rest at
    its top, and goes on so: made again, it must find what is there.
    """
    def pick(*names: str) -> Path | None:
        try:
            return next((d for d in sorted(root.iterdir()) if d.is_dir() and d.name.lower() in names), None)
        except OSError:
            return None
    before = (root / "Session").is_dir() or any(root.glob("session_*.json"))
    misc = pick("misc", "other", "data") or (root if before else root / "Misc")
    return {"footage": pick("video", "footage", "clips") or root / "Footage",
            "audio": pick("audio", "sound") or root / "Audio",
            "xml": pick("xml", "edit", "timelines") or (root if before or any(root.glob("*.xml")) else root / "XML"),
            "session": misc / "Session", "subtitles": misc / "Subtitles", "report": misc / "Report.txt"}


def from_template(template: Path | None, root: Path, name: str) -> None:
    """
    Start a session folder as a copy of the template folder, its Premiere
    project named for the script. A folder that is already there (made
    before there was a template, or being made again) is given the
    blank project if it has none: one that is there is never touched,
    it may hold an edit.
    """
    if template is None or not template.is_dir():
        return
    if root.exists():
        blank = next((p for p in sorted(template.rglob("*.prproj")) if "Auto-Save" not in str(p)), None)
        if blank is not None and not any(root.rglob("*.prproj")):
            target = root / blank.relative_to(template).parent / f"{name}.prproj"
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(blank, target)
        return
    shutil.copytree(template, root, ignore=shutil.ignore_patterns("Adobe Premiere Pro Auto-Save", "*.prlock"))
    for found in root.rglob("*.prproj"):
        target = found.with_name(f"{name}.prproj")
        if not target.exists():
            found.rename(target)
        break


def title(session: dict[str, Any], bundle: Path) -> str:
    """What the edit's files are called: the script's name."""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", str(session.get("name") or "")).strip(" .")
    return name or re.sub(r"^session_", "autocue_", sorted(bundle.glob("session_*.json"))[-1].stem)


def clips_for(bundle: Path, cameras: list[str]) -> dict[str, list[Path]]:
    found: dict[str, list[Path]] = {}
    for spec in cameras:
        name, _, where = spec.partition("=")
        if not where:
            raise SystemExit(f"--camera wants NAME=PATH, not {spec!r}")
        path = Path(where)
        files = sorted(p for p in path.iterdir() if p.suffix.lower() in media.VIDEO) if path.is_dir() else [path]
        found.setdefault(name, []).extend(files)
    if not found:
        files = sorted(p for p in bundle.iterdir() if p.suffix.lower() in media.VIDEO)
        if files:
            found["A"] = files
    return found


def by_camera(footage: Path) -> tuple[list[str], dict[str, str]]:
    """
    A recording's footage, sorted into cameras: (what to give `make` as
    its cameras, and what each letter's camera is called). Each camera's
    folder is a camera; clips at the top are told apart by the model they
    say. The camera with the most footage is A. One camera, or clips that
    do not say, and it is all camera A.
    """
    filed = [f for f in bodies.layout(footage) if f.camera and not f.proxy and f.path.suffix.lower() in media.VIDEO]
    named = {f.camera: f.label or "not said" for f in sorted(filed, key=lambda f: f.camera)}
    if len(named) < 2:
        return ([f"A={f.path}" for f in filed] if bodies.folders(footage) else [f"A={footage}"]), {}
    return [f"{letter}={f.path}" for letter in named for f in filed if f.camera == letter], named


def devices(root: Path, placed: list[Placed]) -> list[dict[str, Any]]:
    """
    The cameras of an edit, for the folder's shoot.json: each with its
    folder as it is here, or as it will be once the clips have joined
    the edit (on the prompter they are kept apart from it).
    """
    footage = places(root)["footage"]
    filed: dict[Path, bodies.Filed] = {}
    for folder in {p.clip.path.parent.parent if bodies.about(p.clip.path) else p.clip.path.parent for p in placed if root not in p.clip.path.parents}:
        filed.update({f.path: f for f in bodies.layout(folder)})
    out: dict[str, dict[str, Any]] = {}
    for item in placed:
        path = item.clip.path
        there = path.parent if root in path.parents else footage / (filed[path].into if path in filed else "")
        folder = (there.parent if there.name == bodies.PROXY else there).relative_to(root).as_posix()
        about = bodies.about(path)
        out.setdefault(folder, {"id": str(about.get("multicam") or "") or f"camera-{item.camera.lower()}", "kind": "camera",
                                "name": str(about.get("name") or bodies.label(path) or f"Camera {item.camera}"), "folder": folder})
    return list(out.values())


def camera_name(letter: str, model: str = "") -> str:
    """What a camera's folder and bin are called."""
    return f"Camera {letter} ({model})" if model else f"Camera {letter}"


def in_master(take: dict[str, Any], path: Path | None) -> bool:
    """Is this the run's long recording the take is a place in (not the take's own small file)?"""
    return bool(path is not None and take.get("master") and take.get("masterAt") is not None
                and path.name == Path(str(take["master"])).name)


SOUNDS = "sound files.json"         # in Session: what each run's sound was called in the edit, by version
SOUND_NAMES = {"raw": "1 Original", "clean": "2 Cleaned", "enhanced": "3 Enhanced"}      # as the player calls them, and in this order


def sounds_made(session: Path) -> dict[str, dict[str, str]]:
    """What the last edit called each run's sound: {run: {version: file name}}, from its note ({} if there is none)."""
    try:
        told = json.loads((session / SOUNDS).read_text(encoding="utf-8"))
        return {str(run): {k: Path(str(v)).name for k, v in files.items() if k in SOUND_NAMES} for run, files in told.items()}
    except (OSError, ValueError, AttributeError):
        return {}


def bring_back(session: dict[str, Any], bundle: Path, audio: Path) -> None:
    """
    What is sent leaves out the prompter's own copies of the runs (Session/run_...wav and its other versions): there an
    edit made again starts from the sounds the last one had, put back under the prompter's names for them.
    """
    made = sounds_made(bundle)
    for run in {*made, *(Path(str(m.get("file"))).name for m in session.get("masters") or [])}:
        if not run.startswith("run_") or (bundle / run).is_file():
            continue
        for kind in SOUND_NAMES:
            own = run if kind == "raw" else f"{kind}_{run}"
            before = audio / own if kind == "raw" else audio / kind.capitalize() / own      # 0.11.11 and older
            there = next((p for p in (audio / made.get(run, {}).get(kind, own), before) if p.is_file()), None)
            if there is not None:
                shutil.copyfile(there, bundle / own)


def place(session: dict[str, Any], takes: list[dict[str, Any]], bundle: Path,
          clips: dict[str, list[Path]], say=print, also: tuple[Path, ...] = (),
          notes: list[Path] = (), unread: list[Path] | None = None) -> tuple[list[Placed], dict[int, Path]]:
    """
    Find every take in every camera's clips. A take's sound is its place
    in the run's master recording (looked for in the session's folder and
    in `also`), or, from before there were masters, its own file. notes:
    what the day's other recordings noted of the cameras' clocks. unread:
    given what could not be read. One bad clip is said and left out, and
    never stops the rest: only when none of them can be read is it an error.
    """
    bad: list[tuple[Path, Exception]] = []

    def find(name: object) -> Path | None:
        name = Path(str(name or "")).name
        return next((d / name for d in (bundle, *also) if name and (d / name).is_file()), None)
    wavs: dict[int, Path] = {}
    sounds: dict[int, Any] = {}
    for take in takes:
        path = find(take.get("master")) if take.get("masterAt") is not None else None
        if path is not None:
            wavs[take["id"]] = path
            at, length = float(take["masterAt"]), float(take.get("audioLength") or take.get("duration", 0.0) + 0.5)
            sound = media.wav_audio(path, max(0.0, at), length + min(0.0, at))
            if at < 0:      # the take's own file began a moment before the run did
                sound = media.np.concatenate([media.np.zeros(round(-at * media.RATE), dtype=sound.dtype), sound])
            sounds[take["id"]] = sound
            continue
        path = find(take.get("audio"))
        if path is not None:
            wavs[take["id"]] = path
            sounds[take["id"]] = media.wav_audio(path)
    walls = {t["id"]: t["at"] - t.get("duration", 0.0) - t.get("audioLead", 0.0) for t in takes}
    placed: list[Placed] = []
    groups: list[list[Placed]] = []
    for camera, files in clips.items():
        rolled = [e["t"] for e in session.get("events") or [] if e.get("camera") == camera and e.get("event") == "recording"]
        stamped = pi_clips(session)
        group: list[Placed] = []
        matches: dict[int, list[tuple[int, sync.Match]]] = {}
        for path in files:
            try:
                clip = media.probe(path)
            except Exception as e:  # noqa: BLE001 - whatever is wrong with it, the others are still to be edited
                bad.append((path, e))
                say(f"  {camera}: {path.name}  could not be read, so it was left out")
                continue
            say(f"  {camera}: {path.name}  {clip.seconds:.1f} s  {clip.fps:g} fps  "
                + ("reading its sound..." if clip.channels else "no sound in it: placed by the Pi's clock"))
            try:
                if not clip.channels:
                    raise ValueError("no sound in it")
                sound = media.clip_audio(clip)
            except Exception as e:  # noqa: BLE001 - as above
                if path.name not in stamped and clip.channels:
                    bad.append((path, e))
                    say(f"  {camera}: {path.name}  its sound could not be read, so it was left out")
                    continue
                sound = media.np.zeros(media.RATE, dtype=media.np.float32)     # no sound to go by, but the Pi stamped it
            size = sync.clip_size(len(sound))
            spectrum = sync.clip_spectrum(sound, size)
            for take_id, take_sound in sounds.items():
                match = sync.find(take_sound, sound, spectrum, size)
                if match is not None:
                    matches.setdefault(take_id, []).append((len(group), match))
            group.append(Placed(camera, clip))
        # Each clip is settled by the takes that agree about when it started;
        # when the camera said it rolled (one roll per clip) narrows it down
        per_clip: list[dict[int, tuple[float, sync.Match]]] = [{} for _ in group]
        for take_id, found in matches.items():
            for n, match in found:
                per_clip[n][take_id] = (walls[take_id], match)
        hints = rolled if len(rolled) == len(group) else []
        # One roll for each clip is not enough to pair them off: a clip that is not this
        # recording's (and one of its own missing) leaves the count right and every pair
        # wrong. Each clip must also run about as long as its roll did
        from ..ingest import fits
        stopped = [e["t"] for e in session.get("events") or [] if e.get("camera") == camera and e.get("event") == "stopped"]
        if hints and not (len(stopped) == len(rolled) and all(
                fits((rolled[n], stopped[n]), item.clip.seconds) for n, item in enumerate(group))):
            hints = []
        for n, item in enumerate(group):
            known = stamped.get(item.clip.path.name)
            hint = known if known is not None else hints[n] if hints else None
            item.started, own = sync.settle(per_clip[n], hint, *((1.0,) if known is not None else ()))
            if item.started is None and known is None and hint is not None:
                # Nothing near when the camera said it rolled: the sound alone, if takes agree
                # (one match by itself could be chance, so two that say the same)
                free, loose = sync.settle(per_clip[n])
                if free is not None and sum(1 for ok in loose.values() if ok) >= 2:
                    item.started, own = free, loose
            if item.started is None and known is not None:
                item.started, item.clock = known, True         # the Pi stamped its first frame itself
            elif item.started is None and hints:
                item.started, item.rough = hints[n], True      # the camera said when: right to a second or so
            for take_id, (_, match) in per_clip[n].items():
                if own.get(take_id):
                    item.takes[take_id] = match.seconds
                    item.by_sound[take_id] = True
        one_at_a_time(group, per_clip)
        heard_by_the_run(group, session, find, say)
        parts(group)
        groups.append(group)
        placed.extend(group)
    if bad and not placed:
        raise RuntimeError(f"No edit made: {' and '.join(p.name for p, _e in bad[:3])}{f' and {len(bad) - 3} more' if len(bad) > 3 else ''} "
                           f"could not be read ({bad[0][1]})") from bad[0][1]
    if unread is not None:
        unread += [p for p, _e in bad]
    without_sound(placed, (min(walls.values(), default=0.0), max((t["at"] for t in takes), default=0.0)), notes, say)
    for group in groups:
        # Takes not found by their own sound go by the clock
        for take_id, wall in walls.items():
            if take_id not in wavs or any(take_id in item.takes for item in group):
                continue
            for item in group:
                if item.started is not None and 0 <= wall - item.started <= item.clip.seconds - 0.5:
                    item.takes[take_id] = by_run(item, take_id, takes, wall - item.started)
                    item.by_sound[take_id] = False
                    break
    return placed, wavs


def one_at_a_time(group: list[Placed], per_clip: list[dict[int, tuple[float, sync.Match]]]) -> None:
    """
    A camera makes one clip at a time. One that was put where another of
    its clips already lies, on the word of fewer takes, was matched by
    chance (23 December 2026: a clip of 13 seconds, by one line that was
    said again): those matches are not believed, and it is settled again
    by the others, if there are any.
    """
    def said(item: Placed) -> int:
        return sum(item.by_sound.values())
    for n in sorted(range(len(group)), key=lambda n: said(group[n])):
        item, matches = group[n], dict(per_clip[n])
        while item.started is not None and item.by_sound:
            over = next((o for o in group if o is not item and o.started is not None and said(o) > said(item)
                         and min(o.started + o.clip.seconds, item.started + item.clip.seconds) - max(o.started, item.started) > 1.0), None)
            if over is None:
                break
            for take_id in [k for k, ok in item.by_sound.items() if ok]:
                matches.pop(take_id, None)
            item.takes, item.by_sound = {}, {}
            item.started, own = sync.settle(matches)
            for take_id in [k for k, ok in own.items() if ok]:
                item.takes[take_id], item.by_sound[take_id] = matches[take_id][1].seconds, True


def heard_by_the_run(group: list[Placed], session: dict[str, Any], find: Callable[[object], Path | None], say=print) -> None:
    """
    A clip no take places, though it has sound: ten seconds and more of it
    are looked for in the prompter's own recordings, whole. A short clip
    may hold no line from beginning to end, and still be of that moment.
    """
    masters = [(m, path) for m in session.get("masters") or [] if m.get("started") and (path := find(m.get("file"))) is not None]
    for item in group:
        if item.started is not None or not item.clip.channels or not masters:
            continue
        try:
            sound = media.clip_audio(item.clip)
        except (RuntimeError, OSError, ValueError):
            continue
        length = min(len(sound), 20 * media.RATE) * 3 // 4
        first = (len(sound) - length) // 2
        piece = sound[first:first + length]
        if length < 5 * media.RATE or float(media.np.abs(piece).max(initial=0.0)) < 1e-4:
            continue
        found = [(match, m) for m, path in masters if (match := sync.find(piece, media.wav_audio(path))) is not None and match.strength >= sync.SURE]
        if found:
            match, master = max(found, key=lambda f: f[0].strength)
            began = float(master["started"]) + match.seconds - first / media.RATE
            if not any(o.started is not None and min(o.started + o.clip.seconds, began + item.clip.seconds) - max(o.started, began) > 1.0 for o in group):
                item.started = began
                item.how, item.heard = "found by its sound in the prompter's whole session", True


def whose(item: Placed) -> str:
    """The camera a clip is from, so that it is known in another recording: its model and serial number ("" if it says no model)."""
    model, serial = bodies.body(item.clip.path)
    model = model or media.device(item.clip.path)
    return f"{model} {serial}".strip()


def witnesses(placed: list[Placed]) -> list[Placed]:
    """The clips whose sound says for certain when they began, and that have a timecode."""
    return [p for p in placed if p.started is not None and p.clip.timecode and not p.rough and not p.clock and not p.alone
            and (p.heard or p.pictured or sum(p.by_sound.values()) >= clocks.ENOUGH)]


def stops_between(placed: list[Placed], camera: str) -> bool:
    """
    Whether a camera's timecode stands still while it is not recording
    ("rec run"): each clip's goes on from the one before it to the frame,
    though they were not one recording. It says nothing of when.
    """
    mine = sorted((p for p in placed if p.camera == camera and p.clip.timecode), key=lambda p: p.clip.timecode)
    return any(abs(b.clip.timecode - a.clip.timecode - a.clip.seconds) <= 0.1 and b.before is not a for a, b in zip(mine, mine[1:], strict=False))


def without_sound(placed: list[Placed], during: tuple[float, float], notes: list[Path] = (), say=print) -> None:
    """
    The clips no take was heard in (the camera recorded no sound): each
    goes by its own timecode, as the nearest clip of that camera that was
    heard says, never across a jump of the camera's clock, and is held
    against the picture of a camera that is in step. during: when the
    first take began and the last ended. One placed by its picture then
    says how the clock stood for the others.
    """
    waiting = [item for item in placed if not (item.clock or item.how or (item.started is not None and not item.rough))]
    useless = {c for c in {p.camera for p in placed} if stops_between(placed, c)}
    asked: dict[int, set[int]] = {}         # the places a clip's picture was looked for already
    while waiting:
        left = [item for item in waiting if not _by_picture(item, placed, during, notes, useless, asked.setdefault(id(item), set()), say)]
        if len(left) == len(waiting):
            break
        waiting = left
    for item in waiting:
        found = _guesses(item, placed, during, notes, useless)
        if len(found) == 1:
            item.started, item.rough, item.alone = found[0].started, False, True
            item.how = (f"NO SOUND TO GO BY: placed by the camera's timecode alone, as {found[0].by} says"
                        + ("" if found[0].between else ", and nothing shows that its clock did not jump between the two")
                        + ". Check it by eye")
        elif item.started is not None:
            continue
        elif len(found) > 1:
            item.how = (f"no sound to go by, and the camera's clock jumped somewhere between {found[0].by} and {found[1].by}, "
                        "so its timecode can't say when it began")
        elif item.camera in useless:
            item.how = "no sound to go by, and the camera's timecode stands still between its clips, so it can't say when it began"
        else:
            item.how = ("nothing in its sound to go by, and no other clip says how the camera's clock stood. If other sessions of the "
                        "day have been put in step since, make this edit again")


def _guesses(item: Placed, placed: list[Placed], during: tuple[float, float], notes: list[Path], useless: set[str]) -> list[clocks.Guess]:
    """When a clip may have begun by its timecode: while something was read, and near when the camera said it rolled, if it did."""
    if not item.clip.timecode or item.camera in useless:
        return []
    known = [clocks.Witness(p.clip.timecode, p.started - p.clip.timecode, p.clip.path.name) for p in witnesses(placed) if p.camera == item.camera]
    known += clocks.beside(list(notes), whose(item), during[0])
    return [g for g in clocks.guesses(item.clip.timecode, known) if g.started < during[1] and g.started + item.clip.seconds > during[0]
            and (item.started is None or abs(g.started - item.started) <= 5)]


def _by_picture(item: Placed, placed: list[Placed], during: tuple[float, float], notes: list[Path], useless: set[str],
                asked: set[int], say=print) -> bool:
    """Put a clip in step by its picture, against a camera whose sound was heard. False: it does not say."""
    tries = [g.started for g in _guesses(item, placed, during, notes, useless)] or ([item.started] if item.started is not None else [])
    tries = [t for t in tries if round(t) not in asked]
    asked |= {round(t) for t in tries}
    for other in sorted((p for p in witnesses(placed) + [p for p in placed if p.started is not None and sum(p.by_sound.values())]
                         if p.camera != item.camera and not p.pictured), key=lambda p: -p.clip.seconds):
        best: tuple[float, float] | None = None
        for began in tries:
            if min(began + item.clip.seconds, other.started + other.clip.seconds) - max(began, other.started) < 12:
                continue
            say(f"  {item.camera}: {item.clip.path.name} has no sound to go by: comparing its picture with {other.clip.path.name}...")
            seen = clocks.by_picture(item.clip.path, item.clip.seconds, other.clip.path, other.clip.seconds, other.started, began,
                                     other.clip.fps)
            if seen is not None and (best is None or seen[1] > best[1]):
                best = seen
        if best is not None:
            item.started, item.rough, item.pictured = best[0], False, True
            item.how = f"no sound to go by, put in step by its picture, against {other.clip.path.name}"
            return True
    return False


def parts(group: list[Placed]) -> None:
    """
    The files of one long recording a camera cut up, put end to end: each
    begins as the one before it ends. The one with the most takes found
    in it says when, so one with none of its own (a take that runs on
    into it is found in neither) is placed too.
    """
    of = {item.clip.path: item for item in group}
    lengths = {path: item.clip.seconds for path, item in of.items()}
    for paths in camera_cards.recordings(list(of), lengths.get):
        files = [of[path] for path in paths]
        placed = [n for n, item in enumerate(files) if item.started is not None]
        if len(files) < 2 or not placed:
            continue
        sure = max(placed, key=lambda n: (sum(files[n].by_sound.values()), not files[n].rough))
        began = [0.0]
        for item in files[:-1]:
            began.append(began[-1] + item.clip.seconds)
        base = (files[sure].started or 0.0) - began[sure]
        # One that its own sound puts somewhere else is no part of this after all
        if any(item.started is not None and item.by_sound and abs(item.started - base - at) > 1 for item, at in zip(files, began, strict=True)):
            continue
        for item, at in zip(files, began, strict=True):
            item.clock, item.rough = item.clock or (item.started is None and not files[sure].rough), item.rough or files[sure].rough
            item.started = base + at
        for item, before in zip(files[1:], files, strict=False):
            item.before = before


def by_run(item: Placed, take_id: int, takes: list[dict[str, Any]], clock: float) -> float:
    """Where a take its own sound did not find is in a clip: as the takes around it in the run's recording say, else the clock."""
    by_id = {t["id"]: t for t in takes}
    take = by_id[take_id]
    if take.get("masterAt") is None:
        return clock
    said = sorted(at - by_id[k]["masterAt"] for k, at in item.takes.items()
                  if item.by_sound.get(k) and by_id[k].get("master") == take.get("master") and by_id[k].get("masterAt") is not None)
    exact = said[len(said) // 2] + take["masterAt"] if said else clock
    return exact if abs(exact - clock) <= 1 else clock


def inside(item: Placed, piece: dict[str, Any]) -> tuple[int, float] | None:
    """
    Where in a clip a piece of the cutdown begins, and the take that says
    so: the first line of the piece the clip's sound has, or failing that
    one it is placed by some other way. None: the clip has none of it.
    """
    parts = piece.get("parts") or [piece]
    placed = [(p["take"], p["start"], at) for p in parts if (at := item.at(p["take"])) is not None]
    sure = [p for p in placed if item.by_sound.get(p[0])]
    return next(((take, at + start) for take, start, at in sure or placed), None)


def _from(piece: dict[str, Any], seconds: float) -> dict[str, Any]:
    """What is left of a piece after its first so many seconds. It carries on: nothing is taken out there."""
    return {**piece, "at": piece["at"] + seconds, "start": piece["start"] + seconds, "seconds": piece["seconds"] - seconds, "why": "", "fade": False,
            **({"parts": [{**p, "start": p["start"] + seconds} for p in piece["parts"]]} if piece.get("parts") else {})}


def at_the_edges(cut: list[dict[str, Any]], known: list[Placed], fps: float, where=inside) -> list[dict[str, Any]]:
    """
    A piece that runs through several lines, cut where a camera's clip
    begins or ends inside it, on a frame: what the clip has of it keeps its
    picture. The sound runs on through (xml.run_on). A piece of one line is
    left as it is, but where a recording goes on in another file
    (at_the_joins), or where `where` goes by the synced timeline and no
    camera has all of it. where: as `inside`, which says where in a clip a piece begins.
    """
    def covers(item: Placed, piece: dict[str, Any]) -> bool:
        found = where(item, piece)
        return found is not None and found[1] >= -0.5 / fps and found[1] + piece["seconds"] <= item.clip.seconds + 1.5 / fps
    out = []
    waiting = list(reversed(cut))
    while waiting:
        piece = waiting.pop()
        if len(piece.get("parts") or []) > 1 or not (where is inside or any(covers(item, piece) for item in known)):
            edges = []
            for item in known:
                found = where(item, piece)
                if found is not None:
                    edges += [math.ceil(round(-found[1] * fps, 3)), math.floor(round((item.clip.seconds - found[1]) * fps, 3))]
            first = min((e for e in edges if 2 <= e <= round(piece["seconds"] * fps) - 2), default=None)
            if first is not None:
                waiting.append(_from(piece, first / fps))
                piece = {**piece, "seconds": first / fps}
        out.append(piece)
    return out


def at_the_joins(cut: list[dict[str, Any]], known: list[Placed], fps: float, where=inside) -> list[dict[str, Any]]:
    """The cutdown's pieces, those that run on from one file of a recording into the next cut there, on a frame."""
    out = []
    waiting = list(reversed(cut))
    while waiting:
        piece = waiting.pop()
        for item in known:
            if not any(after.before is item for after in known):
                continue
            found = where(item, piece)
            begins = found[1] if found is not None else -1.0
            first = (round(item.clip.seconds * fps) - round(begins * fps)) / fps
            if begins >= 0 and first > 0 and first + 0.5 / fps < piece["seconds"] and begins + piece["seconds"] > item.clip.seconds + 0.05:
                waiting.append(_from(piece, first))
                piece = {**piece, "seconds": first}
        out.append(piece)
    return out


def pi_clips(session: dict[str, Any]) -> dict[str, float]:
    """The clips the Pi recorded itself (a camera on USB): file name -> when its first frame was taken."""
    return {str(e["file"]): float(e["t"]) for e in session.get("events") or []
            if e.get("event") == "clip" and isinstance(e.get("file"), str) and isinstance(e.get("t"), (int, float))}


def pull(session: dict[str, Any], footage: Path, pi: str, say=print) -> None:
    """Fetch the clips the Pi recorded itself into the footage folder, if they are not there yet."""
    for name in pi_clips(session):
        name = Path(name).name
        target = footage / name
        try:
            with fetching.opened(f"{pi.rstrip('/')}/clips/{name}", 30) as r:
                size = int(r.headers.get("Content-Length") or 0)
                if target.is_file() and size and target.stat().st_size == size:
                    continue
                say(f"  fetching {name} from the prompter ({size / 1e6:.0f} MB)...")
                footage.mkdir(parents=True, exist_ok=True)
                part = target.with_name(name + ".part")
                with open(part, "wb") as f:
                    shutil.copyfileobj(r, f, 1 << 20)
                part.replace(target)
        except OSError as e:
            if target.is_file():
                continue
            code = getattr(e, "code", None)
            say(f"  {name}: " + ("the prompter is still finishing it. Try again in a minute." if code == 425
                                 else "no longer on the prompter." if code == 404
                                 else f"couldn't fetch it from {pi} ({e})."))


def pi_pieces(edit: str) -> tuple[float, list[dict[str, Any]]]:
    """The pieces of the Pi's own edit (the takes in use, trimmed, in script order)."""
    fps = float(re.search(r"<timebase>(\d+)</timebase>", edit).group(1)) if "<timebase>" in edit else 25.0
    names: dict[str, str] = {}
    pieces = []
    for item in re.findall(r"<clipitem .*?</clipitem>", edit, re.S):
        file_id = re.search(r'<file id="([^"]+)"', item).group(1)
        name = re.search(r"<file id=[^>]*><name>([^<]+)</name>", item)
        if name:
            names[file_id] = name.group(1)
        take = re.search(r"take_(\d+)\.wav", names.get(file_id, ""))
        number = {k: int(re.search(rf"<{k}>(-?\d+)</{k}>", item).group(1)) for k in ("start", "end", "in", "out")}
        if take:
            pieces.append({"take": int(take.group(1)), "name": re.search(r"<name>([^<]*)</name>", item).group(1),
                           "at": number["start"] / fps, "start": number["in"] / fps,
                           "seconds": (number["out"] - number["in"]) / fps})
    return fps, pieces


def stamp(seconds: float) -> str:
    ms = max(0, round(seconds * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


@dataclass
class Shot:
    """A stretch of one piece of the cutdown, and the clip of the camera that was live in it."""
    at: float                   # on the timeline
    seconds: float
    first: int                  # frames into the piece
    item: Placed | None = None  # None: which camera was live is not known, or it has no clip of it
    start: float = 0.0          # where in the clip


def shots(piece: dict[str, Any], wall: float, fps: float, spans: list[tuple[float, float, str]],
          known: list[Placed], lag: float = 0.0, begins_in: Callable[[Placed], float] | None = None) -> list[Shot]:
    """
    A piece of the cutdown split where the live camera changed, on whole
    frames of the timeline. wall: when the piece begins, on the Pi's
    clock. spans: (from, until, camera), the camera as the edit names it.
    lag: how much later than asked the piece begins, to be on a frame of
    the main clip: the other cameras' pictures move with it. begins_in:
    where in a clip the piece begins by the synced timeline, in whole
    frames, if that is to say it.
    Empty when no live camera's clip covers any of it.
    """
    base, end = round(piece["at"] * fps), round((piece["at"] + piece["seconds"]) * fps)
    live_at: list[tuple[int, int, Placed, float]] = []
    for since, until, camera in spans:
        for item in known:
            if item.camera != camera:
                continue
            if begins_in is not None:
                begins, runs_to = begins_in(item), item.clip.seconds
            else:
                found, runs_to = inside(item, piece), item.clip.seconds + 0.05
                begins = found[1] + lag if found is not None else wall - item.started
            # The frames of the piece this camera was live for and this clip has
            first = max(base, base + math.ceil(round(-begins * fps, 3)),
                        round((piece["at"] + max(since - wall, 0.0)) * fps))
            last = min(end, base + math.floor(round((runs_to - begins) * fps, 3)),
                       round((piece["at"] + min(until - wall, piece["seconds"])) * fps))
            if last > first:
                live_at.append((first, last, item, (round(begins * fps) + first - base) / fps))
    out: list[Shot] = []

    def add(first: int, last: int, item: Placed | None, start: float) -> None:
        if last > first:
            out.append(Shot(first / fps, (last - first) / fps, first - base, item, max(0.0, start)))
    at = base
    for first, last, item, start in sorted(live_at, key=lambda x: x[:2]):
        if last <= at:
            continue            # two clips of one camera over the same moment: the first will do
        add(at, first, None, 0.0)
        begin = max(at, first)
        add(begin, last, item, start + (begin - first) / fps)
        at = last
    if out:
        add(at, end, None, 0.0)
    return out


DATED = re.compile(r"(Freestyle|Recording|Session) \d+ \w+ \d{4} [\d.]+|Untitled|autocue_[\d_-]+")      # what a take is called until somebody names it
MOST_ANGLES = 4         # Adobe gives four as the most a multicam clip may bring in from this kind of file


@dataclass
class Shown:
    """A stretch of the auto cut: one shot, or a stretch with no picture (item None)."""
    at: float                   # in the cut
    seconds: float
    moment: float               # where it lies in Everything in sync: picture and sound are both of then
    item: Placed | None
    name: str = ""
    fade: bool = False          # something was taken out before it: the sound crosses over


def one_shot(shown: list[Shown], fps: float) -> list[Shown]:
    """The same stretches without the cuts where nothing changes: the picture is the same clip, running on."""
    def frames(seconds: float) -> int:
        return round(seconds * fps)
    out: list[Shown] = []
    for s in sorted(shown, key=lambda s: s.at):
        last = out[-1] if out else None
        if last is not None and last.item is s.item and frames(last.at + last.seconds) == frames(s.at) \
                and frames(last.moment) - frames(last.at) == frames(s.moment) - frames(s.at):
            out[-1] = replace(last, seconds=s.at + s.seconds - last.at)
        elif frames(s.at + s.seconds) > frames(s.at):
            out.append(s)
    return out


def angles_of(show: Shown, known: list[Placed], spots: dict[Path, float]) -> list[Placed]:
    """
    The clips to choose from in a shot, one for each camera: the one that
    covers most of it. A camera that was not recording just then has the
    clip it made beside the one shown, so the multicam stays the same one
    (it is black there); one with no clip in that recording has none.
    In the order of the cameras.
    """
    def over(item: Placed, first: float, last: float) -> float:
        return min(last, spots[item.clip.path] + item.clip.seconds) - max(first, spots[item.clip.path])
    main = spots[show.item.clip.path]
    chosen = {show.item.camera: show.item}
    for camera in sorted({p.camera for p in known} - {show.item.camera}):
        beside = [p for p in known if p.camera == camera and over(p, main, main + show.item.clip.seconds) > 0]
        if beside:
            chosen[camera] = max(beside, key=lambda p: (max(0.0, over(p, show.moment, show.moment + show.seconds)),
                                                        over(p, main, main + show.item.clip.seconds)))
    return [chosen[c] for c in sorted(chosen)]


def against_the_log(seen: list[check.Seen], known: list[Placed], followed: list[tuple[float, float, str]], fps: float) -> list[str]:
    """
    The finished picture held against the switch log: every stretch must
    show the camera that was live, unless that one has no clip of it. It
    goes by when each clip began, a few frames' grace at each switch.
    """
    of = {url(p.clip.path): p for p in known}
    out = []
    for clip in seen:
        item = of.get(clip.file)
        if item is None:
            out.append(f"frame {clip.start} shows a clip that is none of the cameras'")
            continue
        length = clip.end - clip.start
        for frame in {length // 2, 4, length - 5} if length > 10 else {length // 2}:
            wall = item.started + (clip.first + frame) / fps
            live_then = next((camera for since, until, camera in followed if since <= wall < until), None)
            near = min((abs(wall - edge) for since, until, _ in followed for edge in (since, until)), default=9.0)
            if live_then in (None, item.camera) or near <= 4 / fps:
                continue
            if any(p.camera == live_then and p.started + 0.1 <= wall < p.started + p.clip.seconds - 0.1 for p in known):
                out.append(f"at frame {clip.start + frame} camera {item.camera} is shown, and camera {live_then} was live")
                break
    return out


def not_there(shown: list[Shown], known: list[Placed], spots: dict[Path, float],
              followed: list[tuple[float, float, str]], fps: float) -> dict[str, dict[bool, list[float]]]:
    """For each camera, where in the cut it has no picture for some of a stretch: {camera: {it was live: [when], it was not: [when]}}."""
    out: dict[str, dict[bool, list[float]]] = {}
    for camera in sorted({p.camera for p in known}):
        found: dict[bool, list[float]] = {True: [], False: []}
        for s in shown:
            if s.item is None or s.item.camera == camera:
                continue
            first = s.moment
            has = sum(max(0.0, min(first + s.seconds, spots[p.clip.path] + p.clip.seconds) - max(first, spots[p.clip.path]))
                      for p in known if p.camera == camera)
            if has < s.seconds - 1.5 / fps:
                middle = s.item.started + first - spots[s.item.clip.path] + s.seconds / 2
                found[any(c == camera and since <= middle < until for since, until, c in followed)].append(s.at)
        out[camera] = found
    return out


def copied(source: Path, target: Path) -> None:
    """A file copied in one step: a power cut never leaves half of it under its own name."""
    part = target.with_name(target.name + PART)
    try:
        shutil.copyfile(source, part)
        part.replace(target)
    finally:
        with contextlib.suppress(OSError):
            part.unlink(missing_ok=True)


def write(bundle: Path, out: Path, session: dict[str, Any], takes: list[dict[str, Any]],
          placed: list[Placed], wavs: dict[int, Path], edit: str) -> list[str]:
    """The synced sequence, the cutdown, a subtitle file per clip and the report."""
    out.mkdir(parents=True, exist_ok=True)
    where = places(out)
    audio_dir, subs_dir, xml_dir = where["audio"], where["subtitles"], where["xml"]
    called: dict[str, Path] = {}

    def own_name(item: Placed) -> str:
        """What a clip's own files are called: its name, with its camera's letter if another camera has a clip of that name."""
        stem, n = item.clip.path.stem, 1
        while called.setdefault(stem.lower(), item.clip.path) != item.clip.path:
            stem, n = f"{item.clip.path.stem} camera {item.camera}" + (f" {n}" if n > 1 else ""), n + 1
        return stem
    xml_dir.mkdir(parents=True, exist_ok=True)
    name = title(session, bundle)
    by_id = {t["id"]: t for t in takes}
    report: list[str] = [f"Session {session.get('name') or name}: {len(takes)} takes, {len(wavs)} with sound."]
    known = [p for p in placed if p.started is not None]
    if not known:
        report.append("No clip could be placed: none of the reads was found in any clip's sound.")
        return report
    main = known[0]
    fps, size = main.clip.fps, (main.clip.width, main.clip.height)
    cameras = list(dict.fromkeys(p.camera for p in placed))

    def source(item: Placed) -> Source:
        return Source(item.clip.path, item.clip.seconds, item.clip.timecode, (item.clip.width, item.clip.height),
                      min(2, item.clip.channels), item.clip.sample_rate, item.clip.fps, item.clip.drop)

    whole: dict[Path, Source] = {}

    def master(take_id: int) -> Source | None:
        """The run's long recording a take is in, as a file the edit cuts into."""
        path = wavs.get(take_id)
        if not in_master(by_id[take_id], path):
            return None
        if path not in whole:
            from ..wavs import wav_info
            rate, seconds = wav_info(path)
            began = next((m.get("started") for m in session.get("masters") or []
                          if Path(str(m.get("file"))).name == path.name), None)
            clock = time.localtime(began) if began else None
            tc = clock.tm_hour * 3600 + clock.tm_min * 60 + clock.tm_sec + began % 1 if clock else 0.0
            whole[path] = Source(path, seconds, tc, channels=1, sample_rate=rate or 48000)
        return whole[path]

    def wav(take_id: int) -> Source:
        take = by_id[take_id]
        return Source(wavs[take_id], take.get("audioLength") or take.get("duration", 0.0) + 0.3,
                      channels=1, sample_rate=int(take.get("audioRate") or 48000))

    def tracks(camera: str, channels: int) -> tuple[int, ...]:
        first = cameras.index(camera) * 2 + 1
        return tuple(range(first, first + min(2, channels)))
    mic = len(cameras) * 2 + 1          # the Pi's own recording of each take, under the cameras' sound

    # ---- which versions of the mic's runs go in: the enhanced and clean ones beside a run in the
    # bundle, and the raw unless "Versions to send" leaves it out. One track each, always in the same
    # order (original, cleaned, enhanced) and cut at the same points; one is switched on: the one the
    # user kept, else the cleaned.
    numbers = sorted(bundle.glob("edit_*.json"))
    told = json.loads(numbers[-1].read_text(encoding="utf-8")) if numbers else {}
    run_files = {p for p in wavs.values() if p.name.startswith("run_")}

    def sibling(path: Path, kind: str) -> Path | None:
        other = path.with_name(f"{kind}_{path.name}")
        return other if other.is_file() else None
    kinds = [k for k in ("enhanced", "clean") if any(sibling(p, k) for p in run_files)]
    if told.get("versions") != "processed" or not kinds:
        kinds.append("raw")
    best = list(kinds)                  # what stands in for one a run lacks goes by this order
    kinds.sort(key=list(SOUND_NAMES).index)
    heard = told.get("sound") if told.get("sound") in kinds else next((k for k in ("clean", "enhanced") if k in kinds), "raw")
    parts = {p: n for n, p in enumerate(sorted(run_files), start=1)}
    made: dict[str, dict[str, str]] = {}               # what each run's sound is called here, kept for the next time

    def sound_file(path: Path, kind: str) -> Path:
        """A run's sound as the editor gets it, named so that it says what it is."""
        if path not in parts:                           # from before there were runs
            return audio_dir / path.name
        called_ = f"{name} - Sound {SOUND_NAMES[kind]}" + (f", part {parts[path]}" if len(parts) > 1 else "") + ".wav"
        made.setdefault(path.name, {})[kind] = called_
        # The same sound under the name it had before this (0.11.11 and older): it would only be one more to wonder about
        old = audio_dir / path.name if kind == "raw" else audio_dir / kind.capitalize() / f"{kind}_{path.name}"
        if old.resolve() != path.resolve() and old.is_file():
            old.unlink()
            if kind != "raw":
                with contextlib.suppress(OSError):
                    old.parent.rmdir()                  # only if it is empty
        return audio_dir / called_
    track_of = {k: mic + i for i, k in enumerate(kinds)}
    raw_track = track_of.get("raw", mic)
    versions: dict[Path, dict[str, Source]] = {}       # the run's own file -> its other versions, as the edit uses them

    # ---- the Pi's sound, laid out to each clip's length so it stays in step to the sample
    rate = int(next((t.get("audioRate") for t in takes if t.get("audioRate")), 16000))
    laid: dict[Path, Source] = {}
    owner: dict[int, Placed] = {}
    for item in known:
        for take_id in item.takes:
            owner.setdefault(take_id, item)
    for item in known:
        mine = [(at, wavs[k]) for k, at in sorted(item.takes.items(), key=lambda x: x[1])
                if owner[k] is item and cameras.index(item.camera) == 0 and master(k) is None]
        if mine:
            audio_dir.mkdir(exist_ok=True)
            target = audio_dir / f"{own_name(item)} prompter mic.wav"
            media.lay_takes(target, item.clip.seconds, rate, mine)
            laid[item.clip.path] = Source(target, item.clip.seconds, item.clip.timecode, channels=1, sample_rate=rate)

    # ---- the runs' long recordings, each put where its takes were found in a clip.
    # An edit cuts on frames, and a run begins at no particular point of the clip's
    # frames: cut as it is, sound and picture would be up to half a frame apart. So
    # the run is copied whole with a few milliseconds of silence before it, enough
    # that it begins on one of the clip's frames, and cuts in both then agree exactly.
    from ..wavs import pad_wav
    runs: dict[Path, tuple[Source, float]] = {}       # the run's own file -> (what the edit uses, when that begins on the Pi's clock)
    stepped: dict[Path, tuple[Placed, int]] = {}      # the run's own file -> (the clip it is in step with, the frame of the clip it begins on)
    for item in known:
        offsets: dict[Path, list[float]] = {}
        for take_id, at in item.takes.items():
            if master(take_id) is not None and item.by_sound.get(take_id):
                offsets.setdefault(wavs[take_id], []).append(at - by_id[take_id]["masterAt"])
        for path, found in offsets.items():
            if path in runs:
                continue
            begins = sorted(found)[len(found) // 2]            # seconds into the clip (before it, if negative)
            frame = math.floor(begins * item.clip.fps)
            ahead = begins - frame / item.clip.fps              # how far past that frame the run begins
            used = whole[path]
            try:
                audio_dir.mkdir(parents=True, exist_ok=True)
                target = sound_file(path, "raw") if "raw" in kinds else audio_dir / path.name
                if target.resolve() == path.resolve():
                    target = audio_dir / f"{path.stem} in step.wav"
                for kind in (k for k in kinds if k != "raw"):
                    other = sibling(path, kind)
                    if other is not None:
                        beside = sound_file(path, kind)
                        pad_wav(other, beside, ahead)
                        versions.setdefault(path, {})[kind] = Source(beside, used.seconds + ahead,
                                                                      max(0.0, used.timecode - ahead), channels=1,
                                                                      sample_rate=used.sample_rate)
                if "raw" in kinds or path not in versions:      # a run with no other version keeps its raw, whatever was asked
                    pad_wav(path, target, ahead)
                used = Source(target, used.seconds + ahead, max(0.0, used.timecode - ahead), channels=1,
                              sample_rate=used.sample_rate)
                stepped[path] = (item, frame)
            except (OSError, ValueError):
                frame, ahead = 0, 0.0                           # as it is, then: within half a frame
            runs[path] = (used, item.started + begins - ahead)
    for take_id in wavs:                # a run found in no clip goes by the Pi's clock
        run = master(take_id)
        if run is not None and run.path not in runs:
            take = by_id[take_id]
            used = run
            with contextlib.suppress(OSError):
                # Beside the other runs, where the editor is sent: not left among the prompter's working files
                audio_dir.mkdir(parents=True, exist_ok=True)
                target = sound_file(run.path, "raw") if "raw" in kinds else audio_dir / run.path.name
                if target.resolve() != run.path.resolve():
                    if "raw" in kinds:
                        copied(run.path, target)
                    used = Source(target, run.seconds, run.timecode, channels=1, sample_rate=run.sample_rate)
                for kind in kinds:
                    other = sibling(run.path, kind) if kind != "raw" else None
                    if other is not None:
                        beside = sound_file(run.path, kind)
                        copied(other, beside)
                        versions.setdefault(run.path, {})[kind] = Source(beside, run.seconds, run.timecode,
                                                                          channels=1, sample_rate=run.sample_rate)
            runs[run.path] = (used, take["at"] - take.get("duration", 0.0) - take.get("audioLead", 0.0)
                                 - take["masterAt"])

    # A recorder's file is as old as the moment it stopped. Ours are written hours later, all at once: whoever goes by
    # that (AnySync does, to know how the files of one recorder lie in the day) would find them out of place and use none.
    ended = [(files, began + files.seconds) for path, (run, began) in runs.items() for files in (run, *versions.get(path, {}).values())]
    ended += [(files, item.started + files.seconds) for item in known if (files := laid.get(item.clip.path)) is not None]
    for files, at in ended:
        if files.path.parent == audio_dir:
            with contextlib.suppress(OSError):
                os.utime(files.path, (at, at))

    # ---- everything, in step
    # Each on a whole frame, and counted from the main camera's clip beside it: rounded each by itself, two could be a
    # frame further apart than they were
    zero = min([p.started for p in known] + [began for _, began in runs.values()])
    spots: dict[Path, float] = {}

    def on_frame(seconds: float) -> float:
        return round(seconds * fps) / fps
    for item in sorted(known, key=lambda p: (p.camera != main.camera, p.started)):
        beside = max((p for p in known if p.camera == main.camera), key=lambda p: min(p.started + p.clip.seconds, item.started + item.clip.seconds)
                     - max(p.started, item.started))
        if item.before is not None and item.before.clip.path in spots:
            spots[item.clip.path] = on_frame(spots[item.before.clip.path] + item.before.clip.seconds)
        elif item.camera != main.camera and beside.started < item.started + item.clip.seconds and item.started < beside.started + beside.clip.seconds:
            spots[item.clip.path] = spots[beside.clip.path] + on_frame(item.started - beside.started)
        else:
            spots[item.clip.path] = on_frame(item.started - zero)
    run_spots = {path: spots[stepped[path][0].clip.path] + stepped[path][1] / stepped[path][0].clip.fps if path in stepped else began - zero
                 for path, (_run, began) in runs.items()}
    run_spots = {path: on_frame(at) for path, at in run_spots.items()}

    # A take from before there were long recordings, or what is left of one in the next file of a clip, is not in any of
    # the sound laid out so far. It is put in by itself: the cut takes its sound from this timeline.
    loose: dict[int, tuple[float, float]] = {}          # take id -> (where its own file would begin here, from where in it)
    for take_id in wavs:
        if master(take_id) is not None:
            continue
        item = owner.get(take_id)
        if item is None:
            t = by_id[take_id]
            loose[take_id] = (on_frame(t["at"] - t.get("duration", 0.0) - t.get("audioLead", 0.0) - zero), 0.0)
        elif item.clip.path not in laid:
            loose[take_id] = (on_frame(spots[item.clip.path] + item.takes[take_id]), 0.0)
        else:
            into = item.clip.seconds - item.takes[take_id]
            if into + 0.1 < wav(take_id).seconds and any(p.before is item for p in known):
                loose[take_id] = (on_frame(spots[item.clip.path] + item.takes[take_id]), into)
    early = min(0.0, *spots.values(), *run_spots.values(), *(at for at, _ in loose.values()))
    spots, run_spots = {k: v - early for k, v in spots.items()}, {k: v - early for k, v in run_spots.items()}
    loose = {k: (at - early, into) for k, (at, into) in loose.items()}
    pieces, markers = [], []

    def version(path: Path, kind: str, raw: Source) -> Source:
        """A run's version as the edit uses it; one it lacks has the next best standing in."""
        have = versions.get(path, {})
        for k in best[best.index(kind):]:
            if k == "raw":
                return raw
            if k in have:
                return have[k]
        return have.get("clean") or raw

    def all_versions(path: Path, piece: Piece) -> list[Piece]:
        """
        The same piece of the mic in each version going in, a track each,
        one of them heard. The xml has no names for tracks, so each clip
        says which sound it is.
        """
        out = []
        for kind in kinds:
            source = version(path, kind, piece.source)
            is_ = next((k for k, s in versions.get(path, {}).items() if s is source), "raw")      # what is really there
            called_ = f"Sound {SOUND_NAMES[is_]}"
            out.append(replace(piece, source=source, audio=(track_of[kind],), enabled=(kind == heard),
                               name=called_ if piece.name == "Prompter mic" else f"{called_} - {piece.name}"))
        return out
    for path, (run, _began) in runs.items():
        pieces += all_versions(path, Piece(run, run_spots[path], 0.0, run.seconds, "Prompter mic", audio=(mic,)))
        # Each breath the cleaning found in the run, marked where it is
        entry = next((m for m in session.get("masters") or [] if Path(str(m.get("file"))).name == path.name), {})
        lead = run.seconds - whole[path].seconds if path in whole else 0.0
        for start, _end in entry.get("breaths") or []:
            markers.append((run_spots[path] + lead + float(start), f"breath, {entry.get('breathsHow') or 'found'}", ""))

    def moment(piece: dict[str, Any]) -> float | None:
        """When a piece of the cut begins on the synced timeline, on a frame, by the prompter's own recording (None: it has none)."""
        path = wavs.get(piece["take"])
        if master(piece["take"]) is None or path not in runs:
            return None
        ahead = runs[path][0].seconds - whole[path].seconds
        return max(0.0, on_frame(run_spots[path] + ahead + by_id[piece["take"]]["masterAt"] + piece["start"]))

    def begins_there(item: Placed, piece: dict[str, Any]) -> tuple[int, float] | None:
        """As `inside`, but by where the synced timeline has the clip and the mic: every cut agrees with that one to the frame."""
        found, at = inside(item, piece), moment(piece)
        if at is None:
            return found
        begins = at - spots[item.clip.path]
        if found is None:       # it has no line from its beginning, and may still have been rolling for some of this
            return (piece["take"], begins) if min(begins + piece["seconds"], item.clip.seconds) - max(begins, 0.0) > 2 / fps else None
        return found[0], begins
    for item in known:
        pieces.append(Piece(source(item), spots[item.clip.path], 0.0, item.clip.seconds, item.clip.path.name,
                            video=cameras.index(item.camera) + 1, audio=tracks(item.camera, item.clip.channels), enabled=False))
        if item.clip.path in laid:
            pieces.append(Piece(laid[item.clip.path], spots[item.clip.path], 0.0, item.clip.seconds,
                                "Prompter mic", audio=(raw_track,)))
    seen: set[int] = set()
    for item in known:
        for take_id, at in sorted(item.takes.items(), key=lambda x: x[1]):
            if take_id in seen:
                continue
            seen.add(take_id)
            take = by_id[take_id]
            rating = "false start" if take.get("falseStart") else {"good": "good", "ng": "no good"}.get(take.get("rating"), "")
            markers.append((spots[item.clip.path] + at + take.get("audioLead", 0.0),
                            f"L{take['sentence'] + 1} T{take['take']}" + (f" ({rating})" if rating else ""),
                            take.get("heard") or take.get("text") or ""))
    free: list[float] = []                              # each extra track's end so far
    for take_id, (at, into) in sorted(loose.items(), key=lambda x: x[1][0] + x[1][1]):
        of, begins = wav(take_id), at + math.ceil(into * fps) / fps
        n = next((n for n, end in enumerate(free) if end <= begins), len(free))
        free[n:n + 1] = [at + of.seconds + 1 / fps]
        pieces.append(Piece(of, begins, begins - at, of.seconds - (begins - at), "Prompter mic", audio=(mic + len(kinds) + n,)))
    # The cameras' own sound is off, but where a camera is all there is
    unheard = []
    for n, p in enumerate(pieces):
        if p.video and p.audio and not any(q.enabled and q.audio and q.at < p.at + p.seconds and p.at < q.at + q.seconds for q in pieces):
            pieces[n] = replace(p, enabled=True)
            unheard.append(p.name)
    synced_xml = sequence(f"{name} - Synced", fps, size, pieces, markers)
    # For the one import, the mic comes first and the cameras' own sound under it, with no empty tracks, each named
    said = {track_of[k]: f"Prompter mic, {SOUND_NAMES[k]}" for k in kinds}
    said |= {mic + len(kinds) + n: "Prompter mic, single takes" for n in range(len(free))}
    called_there = {c: bodies.label(next(p.clip.path for p in placed if p.camera == c)) or f"Camera {c}" for c in cameras}
    said |= {t: f"{called_there[c]} sound {n}" for c in cameras for n, t in enumerate(tracks(c, 2), start=1)}
    used = sorted({t for p in pieces for t in p.audio}, key=lambda t: (t < mic, t))
    renumbered = {t: n for n, t in enumerate(used, start=1)}
    on_it = {t: {p.enabled for p in pieces if t in p.audio} for t in used}
    names_of = {("audio", renumbered[t]): said.get(t, "Sound") + (" (clips off)" if on_it[t] == {False} else "") for t in used}
    names_of |= {("video", cameras.index(c) + 1): called_there[c] for c in cameras}
    synced = Timeline(f"{name} - {check.WHOLE}", [replace(p, audio=tuple(renumbered[t] for t in p.audio)) for p in pieces], markers, names_of, take=name)
    timelines = [synced]
    synced_for = max((p.at + p.seconds for p in pieces), default=0.0)

    # ---- the takes in use, cut together: the Pi's edit, with the cameras' pictures put to it
    if numbers:     # the Pi's edit as numbers (its XML cuts into the masters, and no longer names the takes)
        cut = json.loads(numbers[-1].read_text(encoding="utf-8")).get("pieces") or []
    else:
        _, cut = pi_pieces(edit) if edit else (25.0, [])
    # The auto cut is one picture track, cut where something is taken out and where the live camera was changed. Each
    # shot has its own sound linked to it, a piece of Everything in sync: pulled longer or moved, they go together.
    # Cuts made live in multicam are followed: the picture goes to the camera that was live.
    spans = live.spans(session) if len(cameras) > 1 else []
    names_there = live.who(session, {p.camera: media.device(p.clip.path) for p in reversed(placed)},
                           {p.camera: bodies.about(p.clip.path) for p in reversed(placed)}) if len(cameras) > 1 else {}
    who = names_there if spans else {}
    followed = [(since, until, who[camera]) for since, until, camera in spans if camera in who]

    def called_live(letter: str) -> str:
        """A camera as the person knows it: its name in multicam, else what its folder or its clips say."""
        named = next((n for n, c in names_there.items() if c == letter), "")
        return named or bodies.label(next(p.clip.path for p in placed if p.camera == letter)) or f"Camera {letter}"
    pieces, missing = [], []

    def heard_in_it(piece: dict[str, Any], take_id: int, t: float | None, there: bool) -> list[Piece]:
        """The mic under a piece of the plain cut (the file for other programs, which has no timelines to take it from)."""
        path = wavs.get(piece["take"])
        if t is not None and path in runs and master(piece["take"]) is not None:
            return all_versions(path, Piece(runs[path][0], piece["at"], max(0.0, t - run_spots[path]), piece["seconds"], piece["name"],
                                            audio=(mic,), fade=bool(piece.get("fade"))))
        if take_id not in wavs:
            return []
        for item in known if there else []:
            at = (t - spots[item.clip.path]) if t is not None else -1.0
            if item.clip.path in laid and take_id in item.takes and at >= 0 and at + piece["seconds"] <= item.clip.seconds + 0.05:
                return [Piece(laid[item.clip.path], piece["at"], at, piece["seconds"], piece["name"], audio=(raw_track,))]
        return [Piece(wav(take_id), piece["at"], piece["start"], piece["seconds"], piece["name"], audio=(raw_track,))]
    shown: list[Shown] = []
    live_pieces = 0
    asked = len(cut)
    whys = [str(p.get("why") or "") for p in cut]
    cut = at_the_joins(at_the_edges(cut, known, fps, begins_there), known, fps, begins_there)
    until: dict[Path, tuple[int, int]] = {}         # a main clip -> the frames of it the last piece used
    for piece in cut:
        take_id = piece["take"]
        there, t = False, moment(piece)
        length = round((piece["at"] + piece["seconds"]) * fps) - round(piece["at"] * fps)
        split: list[Shot] = []
        for item in known:
            found = begins_there(item, piece)
            if found is None:
                continue
            of, spot, room = found[0], spots[item.clip.path], round(item.clip.seconds * fps)
            if not there:
                first = round(((t - spot) if t is not None else found[1]) * fps)
                a, b = until.get(item.clip.path, (0, 0))
                # Two takes are each found in the clip by their own sound, so a piece can come out a frame
                # into the one before it: it begins where that one ended
                if t is None and piece.get("parts") and a < first < b <= first + 2:
                    first = b
                # A frame or two before the clip begins or after it ends: all of the piece moves with it
                if -2 <= first < 0:
                    first = 0
                elif 0 < first + length - room <= 2 and first >= 2:
                    first = room - length
            else:
                first = round((t - spot) * fps)
            if first < 0 or first + length > room + 1:
                continue
            begins = first / fps
            if not there:
                take_id, t = of, spot + begins
                until[item.clip.path] = (first, first + length)
                if followed:
                    split = shots(piece, t + zero + early, fps, followed, known, begins_in=lambda p, t=t: t - spots[p.clip.path])
                    live_pieces += bool(split)
                shown += [Shown(s.at, s.seconds, t + s.first / fps, s.item or item, piece["name"], bool(piece.get("fade")) and s.first == 0)
                          for s in split or [Shot(piece["at"], piece["seconds"], 0)]]
            whole_cut = Piece(source(item), piece["at"], begins, piece["seconds"], piece["name"],
                              video=cameras.index(item.camera) + 1,
                              audio=tracks(item.camera, item.clip.channels), fade=bool(piece.get("fade")), enabled=take_id not in wavs)
            if not split:
                pieces.append(whole_cut)
            else:
                if whole_cut.audio:
                    pieces.append(replace(whole_cut, video=0))
                pieces += [replace(whole_cut, at=shot.at, start=(first + shot.first) / fps,
                                   seconds=shot.seconds, audio=()) for shot in split if shot.item is None]
            there = True
        for shot in split:
            if shot.item is not None:
                pieces.append(Piece(source(shot.item), shot.at, shot.start, shot.seconds, piece["name"], video=cameras.index(shot.item.camera) + 1))
        if not there:           # no picture for it: its own sound at least
            if t is None and take_id in loose:
                t = loose[take_id][0] + piece["start"]
            if t is not None:
                shown.append(Shown(piece["at"], piece["seconds"], t, None, piece["name"], bool(piece.get("fade"))))
            missing.append(piece["name"])
        pieces += heard_in_it(piece, take_id, t, there)
    pieces = run_on(pieces, fps)
    shown = one_shot(shown, fps)
    cutdown_xml = sequence(f"{name} - Cutdown", fps, size, pieces) if cut else ""
    letters = sorted({p.camera for p in known})
    several = 2 <= len(letters) <= MOST_ANGLES
    if cut:
        nest = Nest(1, synced.name, synced_for)
        multis: dict[tuple[Path, ...], Multi] = {}
        autocut: list[Piece] = []
        for n, s in enumerate(shown, start=1):
            autocut.append(Piece(nest, s.at, s.moment, s.seconds, f"Sound - {s.name}", audio=(1, 2), fade=s.fade, group=n))
            if s.item is None:
                continue
            now = angles_of(s, known, spots) if several else [s.item]
            if len(now) < 2:            # nothing to choose between
                autocut.append(Piece(source(s.item), s.at, s.moment - spots[s.item.clip.path], s.seconds, s.name, video=1, group=n))
                continue
            zero_at = min(spots[p.clip.path] for p in now)
            key = tuple(p.clip.path for p in now)
            if key not in multis:
                multis[key] = Multi(f"{name} - multicam, recording {len(multis) + 1} (used by Auto cut)",
                                    max(spots[p.clip.path] + p.clip.seconds for p in now) - zero_at,
                                    [(source(p), spots[p.clip.path] - zero_at) for p in now])
            autocut.append(Piece(multis[key], s.at, s.moment - zero_at, s.seconds, s.name, video=1, angle=now.index(s.item), group=n))
        timelines.append(Timeline(f"{name} - {check.LIVE if live_pieces else check.AUTO}", autocut, take=name, names={
            ("video", 1): "Multicam" if multis else "Picture", ("audio", 1): f"Sound from {check.WHOLE}", ("audio", 2): f"Sound from {check.WHOLE}"}))

    # ---- one file to import that brings in everything, in bins; and what the editor double-clicks
    # With more than one camera, each has its own bin inside Footage, named as its folder is
    labels: dict[str, str] = {}
    for item in sorted(known, key=lambda item: not bodies.about(item.clip.path)):
        labels[item.camera] = labels.get(item.camera) or bodies.label(item.clip.path)
    bins = {item.clip.path: camera_name(item.camera, labels[item.camera]) for item in known} if len(cameras) > 1 else None
    premiere_xml = project(name, fps, size, timelines, bins)
    # Read back before any of it is written: an edit with a fault in its cuts never takes the place of a good one
    wrong = check.faults(premiere_xml, not missing) if cut else []
    if cut:
        wrong += check.links(premiere_xml) + check.links(cutdown_xml) + check.in_step(premiere_xml)
        seen = check.pictures(premiere_xml)[timelines[-1].name]
        wrong += against_the_log(seen, known, followed, fps)
        black = sum(b.start - a.end for a, b in zip(seen, seen[1:], strict=False)) if seen else 0
        if black > 0 and not missing:
            wrong.append(f"{black} frames have no picture")
    if wrong and any(p.get("parts") for p in cut):
        raise RuntimeError("No edit made: its cuts didn't pass the check. " + "; ".join(wrong[:3])
                           + (f"; and {len(wrong) - 3} more" if len(wrong) > 3 else "") + ". Any edit made before is as it was")
    write_safely(xml_dir / f"{name} - Synced.xml", synced_xml)
    if cut:
        write_safely(xml_dir / f"{name} - Cutdown.xml", cutdown_xml)
        # Its subtitles are the Pi's own: the cutdown is the Pi's edit, picture added
        for srt in bundle.glob("autocue_*.srt"):
            copied(srt, xml_dir / f"{name} - Cutdown.srt")
    write_safely(xml_dir / f"{name} - Premiere.xml", premiere_xml)
    launcher.write(out)

    # ---- subtitles for each clip, on the clip's own time
    for item in known:
        rows = []
        for take_id, at in sorted(item.takes.items(), key=lambda x: x[1]):
            take = by_id[take_id]
            text = without_fillers(take.get("heard") or take.get("text") or "")
            start = at + take.get("audioLead", 0.0)
            if text and not take.get("falseStart"):
                rows.append((start, start + take.get("duration", 0.0), text))
        body = ""
        for n, (start, end, text) in enumerate(rows, start=1):
            if n < len(rows):
                end = min(end, rows[n][0])
            body += f"{n}\n{stamp(start)} --> {stamp(end)}\n{text}\n\n"
        subs_dir.mkdir(parents=True, exist_ok=True)
        write_safely(subs_dir / f"{own_name(item)}.srt", body)

    # ---- what happened
    if (moved := session.get("clockMoved")) and isinstance(moved, (int, float)):
        by = f"{abs(moved):.0f} seconds" if abs(moved) < 120 else f"{abs(moved) / 60:.0f} minutes" if abs(moved) < 7200 else f"{abs(moved) / 3600:.1f} hours"
        report.append(f"The prompter's clock was {'behind' if moved > 0 else 'ahead'} and was put right by {by} while this was recorded. The edit is not "
                      "affected: the session kept one clock throughout. Its times of day are out by that much.")
    elif session.get("clockSure") is False:
        report.append("The prompter had no internet when this began, so its times of day may be wrong. The edit is not affected.")
    for item in placed:
        if item.started is None:
            report.append(f"Camera {item.camera}, {item.clip.path.name}: NOT PLACED. "
                          + (item.how[0].upper() + item.how[1:] + "." if item.how else "None of the reads was found in its sound."))
            continue
        sure = sum(1 for ok in item.by_sound.values() if ok and True)
        by_clock = [k for k in item.takes if not item.by_sound.get(k)]
        how = item.how if item.how else "by when the camera said it rolled (ROUGH: check it by eye)" if item.rough else "by the Pi's own clock" if item.clock else f"{sure} take{'s' if sure != 1 else ''} found by sound"
        report.append(f"Camera {item.camera}, {item.clip.path.name}: {len(item.takes)} takes, {how}"
                      + (f", {len(by_clock)} put by the clock (take {', '.join(map(str, sorted(by_clock)))})" if by_clock and not item.rough and not item.clock and not item.how else "") + ".")
    alone = [item.clip.path.name for item in known if item.alone]
    if alone:
        report.append(f"PLACED BY TIMECODE ALONE: {', '.join(alone)}. Look at the lips there before you use {'it' if len(alone) == 1 else 'them'}.")
    for item in known:      # a long recording: the two clocks drift apart, and a clip lies in one place
        out_by = [item.takes[k] - (run_spots[wavs[k]] + runs[wavs[k]][0].seconds - whole[wavs[k]].seconds + by_id[k]["masterAt"] - spots[item.clip.path])
                  for k, ok in item.by_sound.items() if ok and master(k) is not None and wavs[k] in runs]
        if out_by and max(map(abs, out_by)) > 1.5 / fps:
            report.append(f"{item.clip.path.name} drifts against the mic: at worst they are {max(map(abs, out_by)) * 1000:.0f} ms apart. "
                          "Check picture and sound near its beginning and end.")
    lost = sorted(k for k in wavs if not any(k in item.takes for item in known))
    if lost:
        report.append(f"In no clip: take {', '.join(map(str, lost))} (the camera was not rolling, or the clip is not here).")
    if missing:
        report.append("In the cutdown without a picture: " + "; ".join(missing) + ".")
    if spans and cut:
        if live_pieces:
            report.append(f"The cutdown follows the live cuts in {min(live_pieces, asked)} of its {asked} piece{'' if asked == 1 else 's'}: "
                          + ", ".join(f"{name} is camera {letter}" for name, letter in who.items()) + ".")
        unknown = [name for name in dict.fromkeys(camera for _, _, camera in spans) if name not in who]
        if unknown:
            report.append("Live cuts not followed, as it can't be told which clips are the camera's: "
                          + ", ".join(unknown) + ".")
    if any(p.get("parts") for p in cut):
        removed = [w for w in whys if w]
        said_why = ", ".join(f"{n} for {w}" for w, n in dict.fromkeys((w, removed.count(w)) for w in removed))
        report.append((f"The cutdown's sound is cut {len(removed)} time{'' if len(removed) == 1 else 's'}: {said_why}." if removed
                       else "The cutdown's sound is one piece from beginning to end: nothing was taken out.")
                      + " Checked: no moment is played twice, and there are no gaps or overlaps.")
    if cut:
        report.append(f"The file for Premiere has two timelines. {check.WHOLE}: every camera and every sound, whole. {timelines[-1].name.removeprefix(name + ' - ')}: "
                      "each shot with its sound linked to it, taken from the first. Switch a clip's sound off or on in the first, and it changes in the cut too.")
        if letters[1:]:
            letters_said = ", ".join(f"{called_live(c)} is Camera {n}" for n, c in enumerate(letters, start=1))
            report.append(f"In its multicam clips, {letters_said}." if several else
                          f"There are more than {MOST_ANGLES} cameras, which is the most Premiere is said to take in one multicam clip, so the shots are ordinary clips.")
        if not live_pieces and letters[1:]:
            report.append("No live switches were found to follow, so the cut stays on one camera. It is cut only where something was taken out.")
        report.append("Checked: every shot is linked to its own sound, and is from the same moment as it"
                      + (", and shows the camera that was live." if live_pieces else "."))
        if DATED.fullmatch(name):
            report.append(f'This take has no name but its date, so its folder in Premiere is called "01 {name}". '
                          "Give it a name in the prompter's list of sessions and make the edit again, or rename the folder in Premiere.")
        rates = sorted({round(p.clip.fps, 2) for p in known})
        if rates != [25]:
            report.append(f"NOT TRIED in Premiere: this edit has {' and '.join(f'{r:g}' for r in rates)} frames a second. Only 25 has been tried, so check that "
                          "picture and sound are together, near the end as well.")
        # A camera that was live and was not recording, and one that can't be chosen for a while
        for camera, moments in not_there(shown, known, spots, followed, fps).items():
            for live_one, times in moments.items():
                if times:
                    report.append((f"WARNING: the {called_live(camera)} was live but not recording at " if live_one else
                                   f"The {called_live(camera)} was not recording at ") + ", ".join(stamp(t)[3:8] for t in times[:4])
                                  + (f" and {len(times) - 4} more" if len(times) > 4 else "")
                                  + (" in the cut, so another camera is shown there." if live_one else " in the cut: chosen by hand there, it is black."))
    if unheard:
        report.append("No prompter mic goes with " + ", ".join(dict.fromkeys(unheard)) + ": the camera's own sound is switched on there.")
    if not cut:
        report.append("No cutdown: the Pi's edit (edit_*.json or autocue_*.xml) is not in the folder.")
    def short(path: Path) -> str:
        return str(path.relative_to(out)) if path != out else "."
    report.append(f"In {out}:")
    report.append(f"  {short(xml_dir / (name + ' - Synced.xml'))}: every clip in step, a marker on each read")
    if cut:
        report.append(f"  {short(xml_dir / (name + ' - Cutdown.xml'))}: the takes in use, cut together, with its .srt beside it")
    report.append(f"  {short(subs_dir)}: a .srt for each camera clip, on the clip's own time")
    report.append(f"  {short(audio_dir)}: " + ("the prompter mic, each run whole and in step with the picture: the edits cut into these"
                                                 if runs else "the prompter mic's takes, laid out to each clip"))
    room = bundle / "roomtone.wav"
    if room.is_file():
        audio_dir.mkdir(parents=True, exist_ok=True)
        copied(room, audio_dir / "Room tone.wav")
        report.append(f"  {short(audio_dir / 'Room tone.wav')}: the room with nobody speaking, recorded before the read")
    if runs:
        report.append("  The mic's tracks, from the top: " + ", ".join(SOUND_NAMES[k] for k in kinds) +
                      (f". Only {SOUND_NAMES[heard]} is switched on." if len(kinds) > 1 else "."))
        with contextlib.suppress(OSError):
            write_safely(bundle / SOUNDS, json.dumps(made, indent=1))
    where["report"].parent.mkdir(parents=True, exist_ok=True)
    write_safely(where["report"], "\n".join(report) + "\n")
    return report


def cards() -> list[Path]:
    """The clip folders of the camera cards in this PC (conform/cards.py)."""
    return [folder for letter in string.ascii_uppercase if (folder := camera_cards.card_at(f"{letter}:/")) is not None]


def card_clips(window: tuple[float, float], slack: float = 20 * 60, folders: list[Path] | None = None) -> list[Path]:
    """
    Clips on a camera card in this PC (or in the folders given) that
    were shot during the session, going by the files' own times, with
    slack for a camera clock that is a little out.
    """
    found = []
    for folder in (cards() if folders is None else folders):
        try:
            files = [p for p in camera_cards.sorted_out(folder)[0] if p.suffix.lower() in media.VIDEO]
        except OSError:
            continue
        for path in files:
            written = path.stat().st_mtime          # when the camera finished the clip
            if window[0] - slack <= written <= window[1] + slack + 3600:
                found.append(path)
    return found


def fetch(pi: str, edits: Path, template: Path | None = None, say=print) -> Path:
    """
    The recording open on the prompter, as a folder ready to edit in:
    Session/ (what the Pi made), Footage/ (the clips, copied from the
    camera card if it is in this PC). Returns the folder.
    """
    say(f"Fetching the session from {pi} ...")
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "edit.zip"
        try:
            with fetching.opened(pi.rstrip("/") + "/line-check/edit.zip", 30) as r, open(target, "wb") as f:
                shutil.copyfileobj(r, f)
        except OSError as e:
            if fetching.shut_out(e):
                raise SystemExit(fetching.let_in(pi, ask=True)) from e
            raise SystemExit(f"Couldn't reach the prompter at {pi} ({e}). Is it on, and on this network?\n"
                             "Or download the Edit zip from the remote and drag it onto this file.") from e
        return unpack(target, edits, template, say)


def unpack(bundle: Path, edits: Path, template: Path | None = None, say=print, into: Path | None = None) -> Path:
    """An Edit zip as a session folder under `edits`, named for when it was shot and its script; or in the shoot folder it has (`into`)."""
    with zipfile.ZipFile(bundle) as z:
        names = z.namelist()
        about = next((n for n in names if re.match(r"session_.*\.json$", n)), None)
        if about is None:
            raise SystemExit("That zip has no session file in it. Download the Edit zip again from the remote.")
        session = json.loads(z.read(about).decode("utf-8"))
        when = re.search(r"(\d{4}-\d\d-\d\d)_(\d\d)-(\d\d)", about)
        label = f"{when.group(1)} {when.group(2)}{when.group(3)} " if when else ""
        stamp = Path(about).stem[len("session_"):]
        root = edits / Path(about).stem
        if session.get("name"):
            named = (label + title(session, Path("."))).strip()
            root = own_folder(edits, named, stamp) if label else edits / named
        root = into or root
        edits.mkdir(parents=True, exist_ok=True)
        from_template(template, root, title(session, Path(".")))
        where = places(root)
        where["session"].mkdir(parents=True, exist_ok=True)
        z.extractall(where["session"])
    where["footage"].mkdir(parents=True, exist_ok=True)
    say(f"Session folder: {root}")
    return root


def gather(root: Path, takes: list[dict[str, Any]], say=print, folders: list[Path] | None = None) -> None:
    """Copy the session's clips from a camera card (or the folders given) into the footage folder, if not there yet."""
    times = [t["at"] for t in takes if t.get("at")]
    if not times:
        return
    window = (min(times) - 60, max(times) + 60)
    for path in (card_clips(window) if folders is None else card_clips(window, folders=folders)):
        footage = places(root)["footage"]
        if any(bodies.same(path, here) for here in footage.rglob(path.name)):
            continue
        # Another camera's clip of the same name is never written over: this one goes in a folder of its own
        folder, n = footage, 1
        while (folder / path.name).exists() and not bodies.replaces(path, folder / path.name):
            folder, n = footage / (bodies.folder_name(bodies.body(path)[0] or "Another camera") + (f" {n}" if n > 1 else "")), n + 1
        folder.mkdir(parents=True, exist_ok=True)
        for extra in (path, path.with_name(path.stem + "M01.XML")):
            if extra.is_file():
                say(f"  copying {extra.name} from the card ({extra.stat().st_size / 1e6:.0f} MB)...")
                shutil.copy2(extra, folder / extra.name)


class Missing(RuntimeError):
    """Cameras that would not be in the edit. Raised before anything of the edit is written, so one made earlier stands."""

    def __init__(self, said: str, cameras: list[str], coming: bool = False, why: str = "") -> None:
        super().__init__(said)
        self.why = why                  # the same, as something that was gone on without
        self.coming = coming            # nothing is wrong: they recorded, and their clips are not here yet
        self.cameras = cameras          # who is missing ([]: no camera at all could be placed, so there is no edit to make)


def all_there(session: dict[str, Any], placed: list[Placed], without: list[str], unread: int = 0) -> None:
    """
    Raise Missing if a camera is not in the edit: its clips do not line
    up with the takes, or it recorded and has none here. without: the
    ones the person has said to go on without. unread: how many cameras'
    clips are here and could not be read: those are not awaited.
    """
    def called(letter: str) -> str:
        first = next(p for p in placed if p.camera == letter)
        return bodies.label(first.clip.path) or f"camera {letter}"
    letters = list(dict.fromkeys(p.camera for p in placed))
    lost = [c for c in letters if not any(p.started is not None for p in placed if p.camera == c)]
    if len(lost) == len(letters):
        raise Missing("No edit made: none of the reads was heard in " + " or ".join(f"the {called(c)}'s clips" for c in lost)
                      + ". Check that they are this session's clips, and that the cameras recorded sound", [])
    gone = [called(c) for c in lost]
    why = [f"the {name}'s clips don't line up with the reads" for name in gone]
    models = {c: media.device(next(p for p in placed if p.camera == c).clip.path) for c in letters}
    rolled = list(dict.fromkeys(str(e["camera"]) for e in session.get("events") or []
                                if e.get("event") == "recording" and e.get("camera")))
    if len(rolled) - unread > len(letters) and all(models.values()):     # clips that do not say whose they are may be anyone's
        here = live.who(session, models, {c: bodies.about(next(p for p in placed if p.camera == c).clip.path) for c in letters})
        absent = [name for name in rolled if name not in here][:len(rolled) - unread - len(letters)]
        gone += absent
        why += [f"the {name} recorded, but its clips aren't in yet" for name in absent]
    if set(gone) - set(without):
        raise Missing("No edit made: " + ", and ".join(why) + ". Press Make edit again to make it without "
                      + ("it" if len(gone) == 1 else "them"), gone, coming=not lost, why=", and ".join(why))


class NoClips(Exception):
    """The session folder is made, but there are no camera clips for it yet."""

    def __init__(self, root: Path, footage: Path) -> None:
        super().__init__(f"No camera clips yet. Put the camera's card in this PC and make the edit again, "
                         f"or copy the clips into {footage}")
        self.root, self.footage = root, footage


def make(source: Path | None = None, pi: str = "http://autocue.local:8000",
         edits: Path | None = None, template: Path | None = None,
         cameras: list[str] = (), clips_from: Path | None = None, say=print,
         without: list[str] | None = None, into: Path | None = None, alone: str = "") -> Path:
    """
    The whole job: the session (fetched from the prompter, or the zip or
    folder given) as a folder with its clips, synced, and the edit
    written. Returns the session folder. Raises NoClips, RuntimeError or
    SystemExit with words for the person. without: given (if only []),
    an edit with a camera missing from it is not made, but for these.
    alone: nobody is there to ask. "lost": a camera whose clips don't line up
    is said and gone on without; "all": so is one whose clips never came.
    into: the shoot folder a zip is this session's of, whatever it is called.
    """
    if edits is None:
        edits = Path.home() / "Videos" / "Autocue"     # looked up when asked, not when this file is loaded
    if source is None:
        root = fetch(pi, edits, template, say)
    elif not source.exists():
        raise SystemExit(f"{source}: not found")
    elif source.is_file():
        root = unpack(source, edits, template, say, into)
    else:
        root = source
    # Laid out (from a template, or Session/ and Footage/) or, as at first, everything in one folder
    where = places(root)
    session_dir = where["session"] if where["session"].is_dir() else root
    footage = where["footage"] if session_dir is not root else root
    bundle, session, takes, edit = load(session_dir, session_dir)
    if footage is not root and not cameras:
        pull(session, footage, pi, say)
        gather(root, takes, say, [clips_from] if clips_from else None)
    sorted_already = not cameras and footage.is_dir() and bool(bodies.folders(footage))
    clips = clips_for(footage, by_camera(footage)[0] if sorted_already else list(cameras))
    if not cameras and not sorted_already and clips:
        # What the Pi recorded over USB is its own camera, apart from the clips off the card
        own = [p for p in clips["A"] if p.name in pi_clips(session)]
        rest = [p for p in clips["A"] if p not in own]
        clips = {**({"A": rest} if rest else {}), **({"USB": own} if own else {})}
    if not clips:
        raise NoClips(root, footage)
    say("Syncing the clips with the reads:")
    bring_back(session, bundle, where["audio"])
    notes = [n for d in others(root) if (n := places(d)["session"] / clocks.NOTE).is_file()]
    bad: list[Path] = []
    placed, wavs = place(session, takes, bundle, clips, say, (where["audio"],), notes, bad)
    if session_dir is not root:
        clocks.keep(session_dir, [{"camera": whose(p), "clip": p.clip.path.name, "timecode": p.clip.timecode, "started": p.started, "seconds": p.clip.seconds}
                                  for p in witnesses(placed) if whose(p)])
    if without is not None:
        try:
            all_there(session, placed, list(without), sum(1 for files in clips.values() if all(p in bad for p in files)))
        except Missing as e:
            if not e.cameras or not alone or (e.coming and alone != "all"):
                raise
            say(f"LEFT OUT: made without {e.why}")
    for line in write(bundle, root, session, takes, placed, wavs, edit):
        say(line)
    if session_dir is not root:
        apart = next((suite.read(p).get("clocks") for p in sorted(session_dir.glob("edit_*.json"))), None)
        said = shoot.index(root, title(session, bundle), session, takes, devices(root, placed), apart if isinstance(apart, dict) else None)
        if said:
            say(said)
    return root


def others(root: Path) -> list[Path]:
    """The other recordings' folders beside this one."""
    try:
        return [d for d in sorted(root.parent.iterdir()) if d.is_dir() and d.resolve() != root.resolve()]
    except OSError:
        return []


def project_in(root: Path) -> Path | None:
    """The Premiere project of a session folder, if it has one."""
    return next(iter(sorted(root.rglob("*.prproj"))), None) if root.is_dir() else None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="autocue-conform", description=__doc__)
    parser.add_argument("bundle", type=Path, nargs="?",
                        help="an Edit zip, or a session folder. Left out: the session open on the prompter is fetched")
    parser.add_argument("--pi", default="http://autocue.local:8000", help="where the prompter is")
    parser.add_argument("--edits", type=Path, default=Path.home() / "Videos" / "Autocue",
                        help="where session folders are made")
    parser.add_argument("--template", type=Path,
                        help="a folder to start each session folder as a copy of (its Premiere project is renamed for the script)")
    parser.add_argument("--camera", action="append", default=[], metavar="NAME=PATH",
                        help="a camera's clip, or the folder of its clips (default: camera A is every clip in the footage folder)")
    parser.add_argument("--no-open", action="store_true", help="don't open the folder at the end")
    args = parser.parse_args(argv)
    try:
        root = make(args.bundle, args.pi, args.edits, args.template, args.camera)
    except NoClips as e:
        print(f"\n{e}", file=sys.stderr)
        _open(e.root, args.no_open)
        return 2
    except RuntimeError as e:
        print(str(e), file=sys.stderr)
        return 1
    except SystemExit as e:
        if isinstance(e.code, str) and e.code.endswith(": not found"):
            print(e.code, file=sys.stderr)
            return 2
        raise
    _open(root, args.no_open)
    return 0


def _open(root: Path, quiet: bool) -> None:
    if not quiet and hasattr(os, "startfile") and "PYTEST_CURRENT_TEST" not in os.environ:
        with contextlib.suppress(OSError):
            os.startfile(root)      # noqa: S606 - shows the folder in Explorer


if __name__ == "__main__":
    sys.exit(main())
