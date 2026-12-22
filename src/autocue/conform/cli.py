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
import urllib.request
import zipfile
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from . import cameras as bodies
from . import cards as camera_cards
from . import launcher, live, media, sync
from .xml import Nest, Piece, Source, project, sequence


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
    editor, Misc for the rest. Without them, plain names are used.
    """
    def pick(*names: str) -> Path | None:
        try:
            return next((d for d in sorted(root.iterdir()) if d.is_dir() and d.name.lower() in names), None)
        except OSError:
            return None
    misc = pick("misc", "other", "data") or root
    return {"footage": pick("video", "footage", "clips") or root / "Footage",
            "audio": pick("audio", "sound") or root / "Audio",
            "xml": pick("xml", "edit") or root,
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


def camera_name(letter: str, model: str = "") -> str:
    """What a camera's folder and bin are called."""
    return f"Camera {letter} ({model})" if model else f"Camera {letter}"


def in_master(take: dict[str, Any], path: Path | None) -> bool:
    """Is this the run's long recording the take is a place in (not the take's own small file)?"""
    return bool(path is not None and take.get("master") and take.get("masterAt") is not None
                and path.name == Path(str(take["master"])).name)


def place(session: dict[str, Any], takes: list[dict[str, Any]], bundle: Path,
          clips: dict[str, list[Path]], say=print, also: tuple[Path, ...] = ()) -> tuple[list[Placed], dict[int, Path]]:
    """
    Find every take in every camera's clips. A take's sound is its place
    in the run's master recording (looked for in the session's folder and
    in `also`), or, from before there were masters, its own file.
    """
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
    for camera, files in clips.items():
        rolled = [e["t"] for e in session.get("events") or [] if e.get("camera") == camera and e.get("event") == "recording"]
        stamped = pi_clips(session)
        group: list[Placed] = []
        matches: dict[int, list[tuple[int, sync.Match]]] = {}
        for n, path in enumerate(files):
            clip = media.probe(path)
            say(f"  {camera}: {path.name}  {clip.seconds:.1f} s  {clip.fps:g} fps  "
                + ("reading its sound..." if clip.channels else "no sound in it: placed by the Pi's clock"))
            try:
                if not clip.channels:
                    raise ValueError("no sound in it")
                sound = media.clip_audio(clip)
            except (RuntimeError, OSError, ValueError):
                if path.name not in stamped:
                    raise
                sound = media.np.zeros(media.RATE, dtype=media.np.float32)     # no sound to go by, but the Pi stamped it
            size = sync.clip_size(len(sound))
            spectrum = sync.clip_spectrum(sound, size)
            for take_id, take_sound in sounds.items():
                match = sync.find(take_sound, sound, spectrum, size)
                if match is not None:
                    matches.setdefault(take_id, []).append((n, match))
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
        parts(group)
        # Takes not found by their own sound go by the clock
        for take_id, wall in walls.items():
            if take_id not in wavs or any(take_id in item.takes for item in group):
                continue
            for item in group:
                if item.started is not None and 0 <= wall - item.started <= item.clip.seconds - 0.5:
                    item.takes[take_id] = by_run(item, take_id, takes, wall - item.started)
                    item.by_sound[take_id] = False
                    break
        placed.extend(group)
    return placed, wavs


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


def at_the_joins(cut: list[dict[str, Any]], known: list[Placed], fps: float) -> list[dict[str, Any]]:
    """The cutdown's pieces, those that run on from one file of a recording into the next cut there, on a frame."""
    out = []
    waiting = list(reversed(cut))
    while waiting:
        piece = waiting.pop()
        for item in known:
            if not any(after.before is item for after in known):
                continue
            at = item.at(piece["take"])
            inside = at + piece["start"] if at is not None else -1.0
            first = (round(item.clip.seconds * fps) - round(inside * fps)) / fps
            if inside >= 0 and first > 0 and first + 0.5 / fps < piece["seconds"] and inside + piece["seconds"] > item.clip.seconds + 0.05:
                waiting.append({**piece, "at": piece["at"] + first, "start": piece["start"] + first, "seconds": piece["seconds"] - first})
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
            with urllib.request.urlopen(f"{pi.rstrip('/')}/clips/{name}", timeout=30) as r:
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
          known: list[Placed]) -> list[Shot]:
    """
    A piece of the cutdown split where the live camera changed, on whole
    frames of the timeline. wall: when the piece begins, on the Pi's
    clock. spans: (from, until, camera), the camera as the edit names it.
    Empty when no live camera's clip covers any of it.
    """
    base, end = round(piece["at"] * fps), round((piece["at"] + piece["seconds"]) * fps)
    live_at: list[tuple[int, int, Placed, float]] = []
    for since, until, camera in spans:
        for item in known:
            if item.camera != camera:
                continue
            at = item.at(piece["take"])
            inside = at + piece["start"] if at is not None else wall - item.started
            # The frames of the piece this camera was live for and this clip has
            first = max(base, base + math.ceil(round(-inside * fps, 3)),
                        round((piece["at"] + max(since - wall, 0.0)) * fps))
            last = min(end, base + math.floor(round((item.clip.seconds + 0.05 - inside) * fps, 3)),
                       round((piece["at"] + min(until - wall, piece["seconds"])) * fps))
            if last > first:
                live_at.append((first, last, item, (round(inside * fps) + first - base) / fps))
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
        report.append("No clip could be placed: none of the takes was found in any clip's sound.")
        return report
    main = known[0]
    fps, size = main.clip.fps, (main.clip.width, main.clip.height)
    cameras = list(dict.fromkeys(p.camera for p in placed))

    def source(item: Placed) -> Source:
        return Source(item.clip.path, item.clip.seconds, item.clip.timecode, (item.clip.width, item.clip.height),
                      min(2, item.clip.channels), item.clip.sample_rate)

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
    # bundle, and the raw unless "Versions to send" leaves it out. One track each, best first, the
    # best one heard and the others under it switched off, all cut at the same points.
    numbers = sorted(bundle.glob("edit_*.json"))
    told = json.loads(numbers[-1].read_text(encoding="utf-8")) if numbers else {}
    run_files = {p for p in wavs.values() if p.name.startswith("run_")}

    def sibling(path: Path, kind: str) -> Path | None:
        other = path.with_name(f"{kind}_{path.name}")
        return other if other.is_file() else None
    kinds = [k for k in ("enhanced", "clean") if any(sibling(p, k) for p in run_files)]
    if told.get("versions") != "processed" or not kinds:
        kinds.append("raw")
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
                target = audio_dir / path.name
                if target.resolve() == path.resolve():
                    target = audio_dir / f"{path.stem} in step.wav"
                for kind in kinds[:-1] if "raw" in kinds else kinds:
                    other = sibling(path, kind)
                    if other is not None:
                        folder = audio_dir / kind.capitalize()
                        folder.mkdir(parents=True, exist_ok=True)
                        pad_wav(other, folder / other.name, ahead)
                        versions.setdefault(path, {})[kind] = Source(folder / other.name, used.seconds + ahead,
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
                target = audio_dir / run.path.name
                if target.resolve() != run.path.resolve():
                    if "raw" in kinds:
                        shutil.copyfile(run.path, target)
                    used = Source(target, run.seconds, run.timecode, channels=1, sample_rate=run.sample_rate)
                for kind in kinds:
                    other = sibling(run.path, kind) if kind != "raw" else None
                    if other is not None:
                        folder = audio_dir / kind.capitalize()
                        folder.mkdir(parents=True, exist_ok=True)
                        shutil.copyfile(other, folder / other.name)
                        versions.setdefault(run.path, {})[kind] = Source(folder / other.name, run.seconds, run.timecode,
                                                                          channels=1, sample_rate=run.sample_rate)
            runs[run.path] = (used, take["at"] - take.get("duration", 0.0) - take.get("audioLead", 0.0)
                                 - take["masterAt"])

    # ---- everything, in step
    zero = min([p.started for p in known] + [began for _, began in runs.values()])
    pieces, markers = [], []

    def version(path: Path, kind: str, raw: Source) -> Source:
        """A run's version as the edit uses it; one it lacks has the next best standing in."""
        have = versions.get(path, {})
        for k in kinds[kinds.index(kind):]:
            if k == "raw":
                return raw
            if k in have:
                return have[k]
        return have.get("clean") or raw

    def all_versions(path: Path, piece: Piece) -> list[Piece]:
        """The same piece of the mic in each version going in, a track each, the first heard."""
        return [replace(piece, source=version(path, kind, piece.source), audio=(track_of[kind],), enabled=(i == 0),
                        name=piece.name + ("" if kind == "raw" or piece.name != "Prompter mic" else f" {kind}"))
                for i, kind in enumerate(kinds)]
    for path, (run, began) in runs.items():
        pieces += all_versions(path, Piece(run, began - zero, 0.0, run.seconds, "Prompter mic", audio=(mic,)))
        # Each breath the cleaning found in the run, marked where it is
        entry = next((m for m in session.get("masters") or [] if Path(str(m.get("file"))).name == path.name), {})
        lead = run.seconds - whole[path].seconds if path in whole else 0.0
        for start, _end in entry.get("breaths") or []:
            markers.append((began - zero + lead + float(start), f"breath, {entry.get('breathsHow') or 'found'}", ""))

    def mic_piece(take_id: int, piece: dict[str, Any], item: Placed | None = None, inside: float = 0.0) -> list[Piece]:
        """A cut into the run's whole recording, at the same moment as the picture's: either end can be pulled out."""
        path = wavs[take_id]
        used = runs[path][0] if path in runs else master(take_id)
        if item is not None and path in stepped and stepped[path][0] is item:
            start = inside - stepped[path][1] / item.clip.fps      # the picture's own frame, counted from where the run begins
        else:
            start = by_id[take_id]["masterAt"] + piece["start"] + (used.seconds - whole[path].seconds)
        return all_versions(path, Piece(used, piece["at"], max(0.0, start), piece["seconds"], piece["name"], audio=(mic,)))
    for item in known:
        pieces.append(Piece(source(item), item.started - zero, 0.0, item.clip.seconds, item.clip.path.name,
                            video=cameras.index(item.camera) + 1, audio=tracks(item.camera, item.clip.channels)))
        if item.clip.path in laid:
            pieces.append(Piece(laid[item.clip.path], item.started - zero, 0.0, item.clip.seconds,
                                "Prompter mic", audio=(raw_track,)))
    seen: set[int] = set()
    for item in known:
        for take_id, at in sorted(item.takes.items(), key=lambda x: x[1]):
            if take_id in seen:
                continue
            seen.add(take_id)
            take = by_id[take_id]
            rating = "false start" if take.get("falseStart") else {"good": "good", "ng": "no good"}.get(take.get("rating"), "")
            markers.append((item.started - zero + at + take.get("audioLead", 0.0),
                            f"L{take['sentence'] + 1} T{take['take']}" + (f" ({rating})" if rating else ""),
                            take.get("heard") or take.get("text") or ""))
    (xml_dir / f"{name} - Synced.xml").write_text(sequence(f"{name} - Synced", fps, size, pieces, markers), encoding="utf-8")
    timelines = [(f"{name} - Synced", pieces, markers)]
    synced_for = max((p.at + p.seconds for p in pieces), default=0.0)

    # ---- the takes in use, cut together: the Pi's edit, with the cameras' pictures put to it
    if numbers:     # the Pi's edit as numbers (its XML cuts into the masters, and no longer names the takes)
        cut = json.loads(numbers[-1].read_text(encoding="utf-8")).get("pieces") or []
    else:
        _, cut = pi_pieces(edit) if edit else (25.0, [])
    # With two cameras the angles lie one above the other, and cut up like that the cuts are hard to see and
    # no use for a multi-camera clip. So in the one-import project each cut is of the whole synced timeline,
    # nested: one clip on one track, both angles inside it, with the prompter mic's sound under it.
    nest = Nest(1, f"{name} - Synced", synced_for)
    # Cuts made live in multicam are followed: the picture goes to the camera that was live. In the nested
    # version its clip lies on a track above, so every angle is still there underneath. The sound is not cut.
    spans = live.spans(session) if len(cameras) > 1 else []
    who = live.who(session, {p.camera: media.device(p.clip.path) for p in reversed(placed)},
                   {p.camera: bodies.about(p.clip.path) for p in reversed(placed)}) if spans else {}
    followed = [(since, until, who[camera]) for since, until, camera in spans if camera in who]
    pieces, missing, nested = [], [], []
    live_pieces = 0
    asked = len(cut)
    cut = at_the_joins(cut, known, fps)
    for piece in cut:
        take_id = piece["take"]
        there = False
        split: list[Shot] = []
        for item in known:
            at = item.at(take_id)
            if at is not None:
                inside = at + piece["start"]
                if item.before is not None and -0.75 / fps < inside < 0:
                    inside = 0.0                    # cut on the frame nearest to where the file before ends
                if inside >= 0 and inside + piece["seconds"] <= item.clip.seconds + 0.05:
                    if not there and followed:
                        split = shots(piece, item.started + inside, fps, followed, known)
                        live_pieces += bool(split)
                    if not there:
                        nested.append(Piece(nest, piece["at"], item.started - zero + inside, piece["seconds"],
                                            piece["name"], video=1))
                    whole_cut = Piece(source(item), piece["at"], inside, piece["seconds"], piece["name"],
                                      video=cameras.index(item.camera) + 1,
                                      audio=tracks(item.camera, item.clip.channels))
                    if not split:
                        pieces.append(whole_cut)
                    else:
                        if whole_cut.audio:
                            pieces.append(replace(whole_cut, video=0))
                        pieces += [replace(whole_cut, at=shot.at, start=(round(inside * fps) + shot.first) / fps,
                                           seconds=shot.seconds, audio=()) for shot in split if shot.item is None]
                    long = master(take_id)
                    if long is not None and not there:
                        pieces += mic_piece(take_id, piece, item, inside)
                    elif item.clip.path in laid and take_id in item.takes and not there:
                        pieces.append(Piece(laid[item.clip.path], piece["at"], inside, piece["seconds"],
                                            piece["name"], audio=(raw_track,)))
                    elif not there and take_id not in item.takes and take_id in wavs:
                        pieces.append(Piece(wav(take_id), piece["at"], piece["start"], piece["seconds"], piece["name"],
                                            audio=(raw_track,)))     # the rest of a take that began in the file before
                    there = True
        for shot in split:
            if shot.item is not None:
                picture = Piece(source(shot.item), shot.at, shot.start, shot.seconds, piece["name"],
                                video=cameras.index(shot.item.camera) + 1)
                pieces.append(picture)
                nested.append(replace(picture, video=2))
        if not there:
            if take_id in by_id and master(take_id) is not None:
                pieces += mic_piece(take_id, piece)
            elif take_id in wavs:     # no picture for it: its own sound at least
                pieces.append(Piece(wav(take_id), piece["at"], piece["start"], piece["seconds"], piece["name"], audio=(raw_track,)))
            missing.append(piece["name"])
    if cut:
        (xml_dir / f"{name} - Cutdown.xml").write_text(sequence(f"{name} - Cutdown", fps, size, pieces), encoding="utf-8")
        if len(cameras) > 1:
            sound = [replace(p, audio=(p.audio[0] - mic + 1,)) for p in pieces
                     if not p.video and len(p.audio) == 1 and p.audio[0] >= mic]
            timelines.append((f"{name} - Cutdown", nested + sound, []))
        else:
            timelines.append((f"{name} - Cutdown", pieces, []))
        # Its subtitles are the Pi's own: the cutdown is the Pi's edit, picture added
        for srt in bundle.glob("autocue_*.srt"):
            shutil.copyfile(srt, xml_dir / f"{name} - Cutdown.srt")

    # ---- one file to import that brings in everything, in bins; and what the editor double-clicks
    # With more than one camera, each has its own bin inside Footage, named as its folder is
    labels: dict[str, str] = {}
    for item in sorted(known, key=lambda item: not bodies.about(item.clip.path)):
        labels[item.camera] = labels.get(item.camera) or bodies.label(item.clip.path)
    bins = {item.clip.path: camera_name(item.camera, labels[item.camera]) for item in known} if len(cameras) > 1 else None
    (xml_dir / f"{name} - Premiere.xml").write_text(project(name, fps, size, timelines, bins), encoding="utf-8")
    launcher.write(out)

    # ---- subtitles for each clip, on the clip's own time
    for item in known:
        rows = []
        for take_id, at in sorted(item.takes.items(), key=lambda x: x[1]):
            take = by_id[take_id]
            text = (take.get("heard") or take.get("text") or "").strip()
            start = at + take.get("audioLead", 0.0)
            if text and not take.get("falseStart"):
                rows.append((start, start + take.get("duration", 0.0), text))
        body = ""
        for n, (start, end, text) in enumerate(rows, start=1):
            if n < len(rows):
                end = min(end, rows[n][0])
            body += f"{n}\n{stamp(start)} --> {stamp(end)}\n{text}\n\n"
        subs_dir.mkdir(parents=True, exist_ok=True)
        (subs_dir / f"{own_name(item)}.srt").write_text(body, encoding="utf-8")

    # ---- what happened
    for item in placed:
        if item.started is None:
            report.append(f"Camera {item.camera}, {item.clip.path.name}: NOT PLACED. None of the takes was found in its sound.")
            continue
        sure = sum(1 for ok in item.by_sound.values() if ok and True)
        by_clock = [k for k in item.takes if not item.by_sound.get(k)]
        how = "by when the camera said it rolled (ROUGH: check it by eye)" if item.rough else "by the Pi's own clock" if item.clock else f"{sure} take{'s' if sure != 1 else ''} found by sound"
        report.append(f"Camera {item.camera}, {item.clip.path.name}: {len(item.takes)} takes, {how}"
                      + (f", {len(by_clock)} put by the clock (take {', '.join(map(str, sorted(by_clock)))})" if by_clock and not item.rough and not item.clock else "") + ".")
    lost = sorted(k for k in wavs if not any(k in item.takes for item in known))
    if lost:
        report.append(f"In no clip: take {', '.join(map(str, lost))} (the camera was not rolling, or the clip is not here).")
    if missing:
        report.append("In the cutdown without a picture: " + "; ".join(missing) + ".")
    if spans and cut:
        if live_pieces:
            report.append(f"The cutdown follows the live cuts in {min(live_pieces, asked)} of its {asked} pieces: "
                          + ", ".join(f"{name} is camera {letter}" for name, letter in who.items()) + ".")
        unknown = [name for name in dict.fromkeys(camera for _, _, camera in spans) if name not in who]
        if unknown:
            report.append("Live cuts not followed, as it can't be told which clips are the camera's: "
                          + ", ".join(unknown) + ".")
    if not cut:
        report.append("No cutdown: the Pi's edit (edit_*.json or autocue_*.xml) is not in the folder.")
    def short(path: Path) -> str:
        return str(path.relative_to(out)) if path != out else "."
    report.append(f"In {out}:")
    report.append(f"  {short(xml_dir / (name + ' - Synced.xml'))}: every clip in step, a marker on each take")
    if cut:
        report.append(f"  {short(xml_dir / (name + ' - Cutdown.xml'))}: the takes in use, cut together, with its .srt beside it")
    report.append(f"  {short(subs_dir)}: a .srt for each camera clip, on the clip's own time")
    report.append(f"  {short(audio_dir)}: " + ("the prompter mic, each run whole and in step with the picture: the edits cut into these"
                                                 if runs else "the prompter mic's takes, laid out to each clip"))
    room = bundle / "roomtone.wav"
    if room.is_file():
        audio_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(room, audio_dir / "Room tone.wav")
        report.append(f"  {short(audio_dir / 'Room tone.wav')}: the room with nobody speaking, recorded before the read")
    if runs:
        said = {"enhanced": "enhanced (cleaned online, in Enhanced)", "clean": "clean (cleaned on the prompter, in Clean)",
                "raw": "raw (as recorded)"}
        report.append("  The mic's tracks, from the top: " + ", ".join(said[k] for k in kinds) +
                      (". Only the top one is switched on." if len(kinds) > 1 else "."))
    where["report"].parent.mkdir(parents=True, exist_ok=True)
    where["report"].write_text("\n".join(report) + "\n", encoding="utf-8")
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
            with urllib.request.urlopen(pi.rstrip("/") + "/line-check/edit.zip", timeout=30) as r, open(target, "wb") as f:
                shutil.copyfileobj(r, f)
        except OSError as e:
            raise SystemExit(f"Couldn't reach the prompter at {pi} ({e}). Is it on, and on this network?\n"
                             "Or download the Edit zip from the remote and drag it onto this file.") from e
        return unpack(target, edits, template, say)


def unpack(bundle: Path, edits: Path, template: Path | None = None, say=print) -> Path:
    """An Edit zip as a session folder under `edits`, named for when it was shot and its script."""
    with zipfile.ZipFile(bundle) as z:
        names = z.namelist()
        about = next((n for n in names if re.match(r"session_.*\.json$", n)), None)
        if about is None:
            raise SystemExit("That zip has no session file in it. Download the Edit zip again from the remote.")
        session = json.loads(z.read(about).decode("utf-8"))
        when = re.search(r"(\d{4}-\d\d-\d\d)_(\d\d)-(\d\d)", about)
        label = f"{when.group(1)} {when.group(2)}{when.group(3)} " if when else ""
        root = edits / (label + title(session, Path("."))).strip() if session.get("name") else edits / Path(about).stem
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


class NoClips(Exception):
    """The session folder is made, but there are no camera clips for it yet."""

    def __init__(self, root: Path, footage: Path) -> None:
        super().__init__(f"No camera clips yet. Put the camera's card in this PC and make the edit again, "
                         f"or copy the clips into {footage}")
        self.root, self.footage = root, footage


def make(source: Path | None = None, pi: str = "http://autocue.local:8000",
         edits: Path | None = None, template: Path | None = None,
         cameras: list[str] = (), clips_from: Path | None = None, say=print) -> Path:
    """
    The whole job: the session (fetched from the prompter, or the zip or
    folder given) as a folder with its clips, synced, and the edit
    written. Returns the session folder. Raises NoClips, RuntimeError or
    SystemExit with words for the person.
    """
    if edits is None:
        edits = Path.home() / "Videos" / "Autocue"     # looked up when asked, not when this file is loaded
    if source is None:
        root = fetch(pi, edits, template, say)
    elif not source.exists():
        raise SystemExit(f"{source}: not found")
    elif source.is_file():
        root = unpack(source, edits, template, say)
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
    say("Syncing the clips with the takes:")
    placed, wavs = place(session, takes, bundle, clips, say, (where["audio"],))
    for line in write(bundle, root, session, takes, placed, wavs, edit):
        say(line)
    return root


def project_in(root: Path) -> Path | None:
    """The Premiere project of a session folder, if it has one."""
    return next(iter(sorted(root.rglob("*.prproj"))), None) if root.is_dir() else None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="autocue-conform", description=__doc__)
    parser.add_argument("bundle", type=Path, nargs="?",
                        help="an Edit zip, or a session folder. Left out: the recording open on the prompter is fetched")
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
