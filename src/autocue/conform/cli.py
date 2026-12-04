"""autocue-conform: line the takes of a session up with the cameras' clips and write the edit."""

from __future__ import annotations

import argparse
import json
import re
import sys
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
        group: list[Placed] = []
        matches: dict[int, list[tuple[int, sync.Match]]] = {}
        for n, path in enumerate(files):
            clip = media.probe(path)
            say(f"  {camera}: {path.name}  {clip.seconds:.1f} s  {clip.fps:g} fps  reading its sound...")
            sound = media.clip_audio(clip)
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
            item.started, own = sync.settle(per_clip[n], hints[n] if hints else None)
            if item.started is None and hints:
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
    name = re.sub(r"^session_", "autocue_", sorted(bundle.glob("session_*.json"))[-1].stem)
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
            target = out / f"{item.clip.path.stem}_pi.wav"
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
    (out / f"{name}_synced.xml").write_text(sequence(f"Synced {name}", fps, size, pieces, markers), encoding="utf-8")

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
        (out / f"{name}_cutdown.xml").write_text(sequence(f"Cutdown {name}", fps, size, pieces), encoding="utf-8")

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
        (out / f"{item.clip.path.stem}.srt").write_text(body, encoding="utf-8")

    # ---- what happened
    for item in placed:
        if item.started is None:
            report.append(f"Camera {item.camera}, {item.clip.path.name}: NOT PLACED. None of the takes was found in its sound.")
            continue
        sure = sum(1 for ok in item.by_sound.values() if ok and True)
        by_clock = [k for k in item.takes if not item.by_sound.get(k)]
        how = "by when the camera said it rolled (ROUGH: check it by eye)" if item.rough else f"{sure} take{'s' if sure != 1 else ''} found by sound"
        report.append(f"Camera {item.camera}, {item.clip.path.name}: {len(item.takes)} takes, {how}"
                      + (f", {len(by_clock)} put by the clock (take {', '.join(map(str, sorted(by_clock)))})" if by_clock and not item.rough else "") + ".")
    lost = sorted(k for k in wavs if not any(k in item.takes for item in known))
    if lost:
        report.append(f"In no clip: take {', '.join(map(str, lost))} (the camera was not rolling, or the clip is not here).")
    if missing:
        report.append("In the cutdown without a picture: " + "; ".join(missing) + ".")
    if not edit:
        report.append("No cutdown: the Pi's edit (autocue_*.xml) is not in the folder.")
    report.append(f"Written to {out}: {name}_synced.xml" + (f", {name}_cutdown.xml" if cut else "")
                  + ", a .srt for each clip, and <clip>_pi.wav (the prompter mic's takes laid out to the clip, "
                    "in step with it to the sample). The cutdown uses the .srt from the zip.")
    (out / f"{name}_conform.txt").write_text("\n".join(report) + "\n", encoding="utf-8")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="autocue-conform", description=__doc__)
    parser.add_argument("bundle", type=Path, help="the Edit zip from the remote, or the folder it was unpacked into")
    parser.add_argument("--camera", action="append", default=[], metavar="NAME=PATH",
                        help="a camera's clip, or the folder of its clips (default: camera A is every clip in the folder)")
    parser.add_argument("--out", type=Path, help="where to write (default: the session's folder)")
    args = parser.parse_args(argv)
    if not args.bundle.exists():
        print(f"{args.bundle}: not found", file=sys.stderr)
        return 2
    out = args.out or (args.bundle if args.bundle.is_dir() else args.bundle.with_suffix(""))
    bundle, session, takes, edit = load(args.bundle, out)
    clips = clips_for(bundle, args.camera)
    if not clips:
        print(f"No camera clips in {bundle}. Copy them in, or point at them with --camera A=<folder>.", file=sys.stderr)
        return 2
    print("Reading the clips:")
    try:
        placed, wavs = place(session, takes, bundle, clips)
    except RuntimeError as e:
        print(str(e), file=sys.stderr)
        return 1
    for line in write(bundle, out, session, takes, placed, wavs, edit):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
