"""autocue-conform: line the takes of a session up with the cameras' clips and write the edit."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import string
import sys
import tempfile
import time
import urllib.request
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import media, sync
from .xml import Piece, Source, sequence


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
    """Start a session folder as a copy of the template folder, its Premiere project named for the script."""
    if template is None or not template.is_dir() or root.exists():
        return
    shutil.copytree(template, root, ignore=shutil.ignore_patterns("Adobe Premiere Pro Auto-Save", "*.prlock"))
    for project in root.rglob("*.prproj"):
        target = project.with_name(f"{name}.prproj")
        if not target.exists():
            project.rename(target)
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


def place(session: dict[str, Any], takes: list[dict[str, Any]], bundle: Path,
          clips: dict[str, list[Path]], say=print) -> tuple[list[Placed], dict[int, Path]]:
    """Find every take in every camera's clips."""
    wavs: dict[int, Path] = {}
    for take in takes:
        path = bundle / Path(str(take.get("audio") or "")).name
        if take.get("audio") and path.is_file():
            wavs[take["id"]] = path
    walls = {t["id"]: t["at"] - t.get("duration", 0.0) - t.get("audioLead", 0.0) for t in takes}
    sounds = {k: media.wav_audio(p) for k, p in wavs.items()}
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
        for n, item in enumerate(group):
            known = stamped.get(item.clip.path.name)
            hint = known if known is not None else hints[n] if hints else None
            item.started, own = sync.settle(per_clip[n], hint, *((1.0,) if known is not None else ()))
            if item.started is None and known is not None:
                item.started, item.clock = known, True         # the Pi stamped its first frame itself
            elif item.started is None and hints:
                item.started, item.rough = hints[n], True      # the camera said when: right to a second or so
            for take_id, (wall, match) in per_clip[n].items():
                if own.get(take_id):
                    item.takes[take_id] = match.seconds
                    item.by_sound[take_id] = True
        # Takes not found by their own sound go by the clock
        for take_id, wall in walls.items():
            if take_id not in wavs or any(take_id in item.takes for item in group):
                continue
            for item in group:
                if item.started is not None and 0 <= wall - item.started <= item.clip.seconds - 0.5:
                    item.takes[take_id] = wall - item.started
                    item.by_sound[take_id] = False
                    break
        placed.extend(group)
    return placed, wavs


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
    return "%02d:%02d:%02d,%03d" % (ms // 3600000, ms // 60000 % 60, ms // 1000 % 60, ms % 1000)


def write(bundle: Path, out: Path, session: dict[str, Any], takes: list[dict[str, Any]],
          placed: list[Placed], wavs: dict[int, Path], edit: str) -> list[str]:
    """The synced sequence, the cutdown, a subtitle file per clip and the report."""
    out.mkdir(parents=True, exist_ok=True)
    where = places(out)
    audio_dir, subs_dir, xml_dir = where["audio"], where["subtitles"], where["xml"]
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

    def wav(take_id: int) -> Source:
        take = by_id[take_id]
        return Source(wavs[take_id], take.get("audioLength") or take.get("duration", 0.0) + 0.3,
                      channels=1, sample_rate=int(take.get("audioRate") or 48000))

    def tracks(camera: str, channels: int) -> tuple[int, ...]:
        first = cameras.index(camera) * 2 + 1
        return tuple(range(first, first + min(2, channels)))
    mic = len(cameras) * 2 + 1          # the Pi's own recording of each take, under the cameras' sound

    # ---- the Pi's sound, laid out to each clip's length so it stays in step to the sample
    rate = int(next((t.get("audioRate") for t in takes if t.get("audioRate")), 16000))
    laid: dict[Path, Source] = {}
    owner: dict[int, Placed] = {}
    for item in known:
        for take_id in item.takes:
            owner.setdefault(take_id, item)
    for item in known:
        mine = [(at, wavs[k]) for k, at in sorted(item.takes.items(), key=lambda x: x[1])
                if owner[k] is item and cameras.index(item.camera) == 0]
        if mine:
            audio_dir.mkdir(exist_ok=True)
            target = audio_dir / f"{item.clip.path.stem} prompter mic.wav"
            media.lay_takes(target, item.clip.seconds, rate, mine)
            laid[item.clip.path] = Source(target, item.clip.seconds, item.clip.timecode, channels=1, sample_rate=rate)

    # ---- everything, in step
    zero = min(p.started for p in known)
    pieces, markers = [], []
    for item in known:
        pieces.append(Piece(source(item), item.started - zero, 0.0, item.clip.seconds, item.clip.path.name,
                            video=cameras.index(item.camera) + 1, audio=tracks(item.camera, item.clip.channels)))
        if item.clip.path in laid:
            pieces.append(Piece(laid[item.clip.path], item.started - zero, 0.0, item.clip.seconds,
                                "Prompter mic", audio=(mic,)))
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

    # ---- the takes in use, cut together: the Pi's edit, with the cameras' pictures put to it
    _, cut = pi_pieces(edit) if edit else (25.0, [])
    pieces, missing = [], []
    for piece in cut:
        take_id = piece["take"]
        there = False
        for item in known:
            if take_id in item.takes:
                inside = item.takes[take_id] + piece["start"]
                if 0 <= inside and inside + piece["seconds"] <= item.clip.seconds + 0.05:
                    pieces.append(Piece(source(item), piece["at"], inside, piece["seconds"], piece["name"],
                                        video=cameras.index(item.camera) + 1,
                                        audio=tracks(item.camera, item.clip.channels)))
                    if item.clip.path in laid and not there:
                        pieces.append(Piece(laid[item.clip.path], piece["at"], inside, piece["seconds"],
                                            piece["name"], audio=(mic,)))
                    there = True
        if not there:
            if take_id in wavs:     # no picture for it: its own sound at least
                pieces.append(Piece(wav(take_id), piece["at"], piece["start"], piece["seconds"], piece["name"], audio=(mic,)))
            missing.append(piece["name"])
    if cut:
        (xml_dir / f"{name} - Cutdown.xml").write_text(sequence(f"{name} - Cutdown", fps, size, pieces), encoding="utf-8")
        # Its subtitles are the Pi's own: the cutdown is the Pi's edit, picture added
        for srt in bundle.glob("autocue_*.srt"):
            shutil.copyfile(srt, xml_dir / f"{name} - Cutdown.srt")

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
        (subs_dir / f"{item.clip.path.stem}.srt").write_text(body, encoding="utf-8")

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
    if not edit:
        report.append("No cutdown: the Pi's edit (autocue_*.xml) is not in the folder.")
    def short(path: Path) -> str:
        return str(path.relative_to(out)) if path != out else "."
    report.append(f"In {out}:")
    report.append(f"  {short(xml_dir / (name + ' - Synced.xml'))}: every clip in step, a marker on each take")
    if cut:
        report.append(f"  {short(xml_dir / (name + ' - Cutdown.xml'))}: the takes in use, cut together, with its .srt beside it")
    report.append(f"  {short(subs_dir)}: a .srt for each camera clip, on the clip's own time")
    report.append(f"  {short(audio_dir)}: the prompter mic's takes, laid out to each clip")
    where["report"].parent.mkdir(parents=True, exist_ok=True)
    where["report"].write_text("\n".join(report) + "\n", encoding="utf-8")
    return report


def cards() -> list[Path]:
    """The clip folders of the camera cards in this PC (Sony: PRIVATE/M4ROOT/CLIP)."""
    return [folder for folder in (Path(f"{letter}:/PRIVATE/M4ROOT/CLIP") for letter in string.ascii_uppercase)
            if folder.is_dir()]


def card_clips(window: tuple[float, float], slack: float = 20 * 60, folders: list[Path] | None = None) -> list[Path]:
    """
    Clips on a camera card in this PC (or in the folders given) that
    were shot during the session, going by the files' own times, with
    slack for a camera clock that is a little out.
    """
    found = []
    for folder in (cards() if folders is None else folders):
        try:
            files = sorted(p for p in folder.iterdir() if p.suffix.lower() in media.VIDEO)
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
                             "Or download the Edit zip from the remote and drag it onto this file.")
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
        for extra in (path, path.with_name(path.stem + "M01.XML")):
            target = places(root)["footage"] / extra.name
            if extra.is_file() and not (target.is_file() and target.stat().st_size == extra.stat().st_size):
                say(f"  copying {extra.name} from the card ({extra.stat().st_size / 1e6:.0f} MB)...")
                shutil.copy2(extra, target)


class NoClips(Exception):
    """The session folder is made, but there are no camera clips for it yet."""

    def __init__(self, root: Path, footage: Path) -> None:
        super().__init__(f"No camera clips yet. Put the camera's card in this PC and make the edit again, "
                         f"or copy the clips into {footage}")
        self.root, self.footage = root, footage


def make(source: Path | None = None, pi: str = "http://autocue.local:8000",
         edits: Path = Path.home() / "Videos" / "Autocue", template: Path | None = None,
         cameras: list[str] = (), clips_from: Path | None = None, say=print) -> Path:
    """
    The whole job: the session (fetched from the prompter, or the zip or
    folder given) as a folder with its clips, synced, and the edit
    written. Returns the session folder. Raises NoClips, RuntimeError or
    SystemExit with words for the person.
    """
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
    clips = clips_for(footage, list(cameras))
    if not cameras and clips:
        # What the Pi recorded over USB is its own camera, apart from the clips off the card
        own = [p for p in clips["A"] if p.name in pi_clips(session)]
        rest = [p for p in clips["A"] if p not in own]
        clips = {**({"A": rest} if rest else {}), **({"USB": own} if own else {})}
    if not clips:
        raise NoClips(root, footage)
    say("Syncing the clips with the takes:")
    placed, wavs = place(session, takes, bundle, clips, say)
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
        try:
            os.startfile(root)      # noqa: S606 - shows the folder in Explorer
        except OSError:
            pass


if __name__ == "__main__":
    sys.exit(main())
