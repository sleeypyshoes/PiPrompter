"""
Reading a finished edit back and checking its cuts, before it is given to anybody.

A cut that plays a moment twice, or leaves a hole, sounds like a fault in
the recording. It is looked for in the XML itself, so whatever put it there
is found.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass


@dataclass
class Item:
    """A clip on a track, in frames, without the frames it shares with a crossfade."""
    start: int
    end: int
    first: int      # in the source
    last: int
    source: str
    length: int     # of the source


def items(track: ET.Element) -> list[Item]:
    """A track's clips. Beside a transition a clip's own edge is written -1 and its in or out reaches across it."""
    found: list[Item] = []
    parts = [p for p in track if p.tag in ("clipitem", "transitionitem")]
    for i, part in enumerate(parts):
        if part.tag != "clipitem":
            continue
        start, end, first, last = (int(part.findtext(k) or 0) for k in ("start", "end", "in", "out"))
        if start == -1:
            a, b = (int(parts[i - 1].findtext(k) or 0) for k in ("start", "end"))
            start = (a + b) // 2
            first += start - a
        if end == -1:
            a, b = (int(parts[i + 1].findtext(k) or 0) for k in ("start", "end"))
            end = (a + b) // 2
            last -= b - end
        inside = next((e for kind in ("sequence", "multiclip", "file") if (e := part.find(kind)) is not None), None)
        source = str(inside.get("id")) if inside is not None else ""
        if inside is not None and inside.tag == "multiclip":
            source += f" angle {live_angle(inside)}"
        found.append(Item(start, end, first, last, source, int(part.findtext("duration") or 0)))
    return found


def live_angle(multi: ET.Element) -> int:
    """Which angle of a multicam clip is the one shown, from 0. -1: none, or more than one."""
    on = [n for n, angle in enumerate(multi.findall("angle")) if angle.findtext("activevideoangle") == "TRUE"]
    return on[0] if len(on) == 1 else -1


AUTO, LIVE, WHOLE = "Auto cut", "Auto cut (live switches)", "Everything in sync"
KINDS = ("Cutdown", AUTO, LIVE)       # what a timeline of the cut is called, after the script's name


def _is_cut(name: str) -> bool:
    return any(name.endswith(f"- {kind}") for kind in KINDS)


def _sequences(xml: str) -> list[ET.Element]:
    root = ET.fromstring(xml.split("<!DOCTYPE xmeml>")[-1])
    return [s for s in root.iter("sequence") if s.find("media") is not None]


def faults(xml: str, unbroken: bool = True) -> list[str]:
    """
    What is wrong with the cuts of each cutdown in this XML, in words
    ([]: nothing). unbroken: the sound is meant to run from one end to the
    other, with no hole in it.
    """
    out: list[str] = []
    for sequence in _sequences(xml):
        name = sequence.findtext("name") or ""
        if not _is_cut(name):
            continue
        base = int(sequence.findtext("rate/timebase") or 25)

        def at(frame: int, base: int = base) -> str:
            return f"{frame // base // 60}:{frame // base % 60:02d}.{frame % base:02d}"
        shots = {edge for track in sequence.findall("media/video/track") for clip in items(track) for edge in (clip.start, clip.end)}
        for kind, called in (("video", "V"), ("audio", "A")):
            for n, track in enumerate(sequence.findall(f"media/{kind}/track"), start=1):
                clips = items(track)
                where = f"{called}{n}"
                for clip in clips:
                    if clip.end - clip.start != clip.last - clip.first or clip.end <= clip.start:
                        out.append(f"{where} at {at(clip.start)}: a clip is not as long as its place")
                    if clip.first < 0 or clip.last > clip.length + 1:
                        out.append(f"{where} at {at(clip.start)}: a clip runs past the end of its file")
                for a, b in zip(clips, clips[1:], strict=False):
                    if b.start < a.end:
                        out.append(f"{where} at {at(b.start)}: two clips overlap by {a.end - b.start} frames")
                    elif b.start > a.end and kind == "audio" and unbroken:
                        out.append(f"{where} at {at(a.end)}: a gap of {b.start - a.end} frames")
                    if b.start == a.end and b.source == a.source and b.first == a.last \
                            and not (b.source.startswith("sequence") and b.start in shots):    # each shot has its own sound
                        out.append(f"{where} at {at(b.start)}: a cut where nothing changes")
                # A moment of a recording has one place in the edit
                by_source: dict[str, list[Item]] = {}
                for clip in clips:
                    by_source.setdefault(clip.source, []).append(clip)
                for same in by_source.values():
                    same.sort(key=lambda c: c.first)
                    for a, b in zip(same, same[1:], strict=False):
                        if b.first < a.last:
                            out.append(f"{where} at {at(max(a.start, b.start))}: {a.last - b.first} frames are played twice")
    return out


@dataclass
class Seen:
    """What a stretch of a timeline shows in the end, whatever it is wrapped in: a file, and the frame of it."""
    start: int
    end: int
    file: str       # its pathurl
    first: int


def pictures(xml: str) -> dict[str, list[Seen]]:
    """
    What each timeline of the cut shows, in order, read back from the XML
    by the format's own rules: through a multicam clip to its chosen
    angle, and through a nested timeline to its topmost clip there. Two
    stretches that are one shot running on count as one.
    """
    root = ET.fromstring(xml.split("<!DOCTYPE xmeml>")[-1])
    files = {f.get("id"): f.findtext("pathurl") or "" for f in root.iter("file") if f.find("pathurl") is not None}
    nests = {s.get("id"): s for s in root.iter("sequence") if s.find("media") is not None}
    angles = {c.get("id"): c for m in root.iter("multiclip") for c in m.iterfind("angle/clip") if c.find("media") is not None}

    def shown(sequence: ET.Element, a: int, b: int) -> list[Seen]:
        out: list[Seen] = []
        free = [(a, b)]
        for track in reversed(sequence.findall("media/video/track")):
            left = []
            clips = track.findall("clipitem")
            for lo, hi in free:
                at = lo
                for clip in sorted(clips, key=lambda c: int(c.findtext("start") or 0)):
                    start, end, into = (int(clip.findtext(k) or 0) for k in ("start", "end", "in"))
                    one, two = max(at, start), min(hi, end)
                    if two <= one:
                        continue
                    if one > at:
                        left.append((at, one))
                    first = into + one - start
                    multi, nest, file = clip.find("multiclip"), clip.find("sequence"), clip.find("file")
                    if multi is not None:
                        n = live_angle(multi)
                        chosen = multi.findall("angle")[n].find("clip") if n >= 0 else None
                        film = angles[chosen.get("id")].find("media/video/track/clipitem") if chosen is not None else None
                        if film is not None:
                            first -= int(film.findtext("mediadelay") or 0)
                            # Before the angle begins and after it ends there is nothing to see
                            c, d = max(one, one - first), min(two, one + int(film.findtext("duration") or 0) - first)
                            if d > c:
                                out.append(Seen(c, d, files.get(film.find("file").get("id"), ""), first + c - one))
                    elif nest is not None:
                        out += [Seen(s.start - first + one, s.end - first + one, s.file, s.first)
                                for s in shown(nests[nest.get("id")], first, first + two - one)]
                    elif file is not None:
                        out.append(Seen(one, two, files.get(file.get("id"), ""), first))
                    at = two
                if at < hi:
                    left.append((at, hi))
            free = left
        return out
    found: dict[str, list[Seen]] = {}
    for sequence in nests.values():
        name = sequence.findtext("name") or ""
        if not _is_cut(name):
            continue
        joined: list[Seen] = []
        for seen in sorted(shown(sequence, 0, int(sequence.findtext("duration") or 0)), key=lambda s: s.start):
            last = joined[-1] if joined else None
            if last is not None and last.end == seen.start and last.file == seen.file and last.first + last.end - last.start == seen.first:
                last.end = seen.end
            else:
                joined.append(seen)
        found[name] = joined
    return found


def links(xml: str) -> list[str]:
    """
    Whether the clips that belong together are linked, read as Premiere
    reads it: by track and place in the track, crossfades counted, and
    not by the id. A linked clip must begin and end with the other, and
    be linked back; and every shot of the auto cut must have its sound.
    """
    out: list[str] = []
    for sequence in _sequences(xml):
        name = sequence.findtext("name") or ""
        tracks = {(kind, n): [p for p in track if p.tag in ("clipitem", "transitionitem")]
                  for kind in ("video", "audio") for n, track in enumerate(sequence.findall(f"media/{kind}/track"), start=1)}
        span: dict[str, tuple[int, int]] = {}
        for (kind, n), parts in tracks.items():
            track = sequence.findall(f"media/{kind}/track")[n - 1]
            if track.find("enabled") is not None:
                out.append(f"{name}: a track is switched on or off, which Premiere takes no notice of")
            clips = [p for p in parts if p.tag == "clipitem"]
            span |= {str(c.get("id")): (i.start, i.end) for c, i in zip(clips, items(track), strict=True)}
        found: dict[str, list[str]] = {}
        for _where, parts in tracks.items():
            for clip in (p for p in parts if p.tag == "clipitem"):
                me = str(clip.get("id"))
                for link in clip.findall("link"):
                    there = tracks.get((link.findtext("mediatype") or "", int(link.findtext("trackindex") or 0)), [])
                    place = int(link.findtext("clipindex") or 0)
                    other = str(there[place - 1].get("id")) if 0 < place <= len(there) else "None"
                    if other not in span or other != link.findtext("linkclipref"):
                        out.append(f"{name}: {me} is linked to something else than was meant")
                    elif span[other] != span[me]:
                        out.append(f"{name}: {me} is linked to a clip that begins or ends elsewhere")
                    else:
                        found.setdefault(me, []).append(other)
        out += [f"{name}: {a} is linked to {b}, but not back" for a, others in found.items() for b in others if a not in found.get(b, [])]
        if name.endswith((f"- {AUTO}", f"- {LIVE}")):
            sound = {str(c.get("id")) for (kind, _n), parts in tracks.items() if kind == "audio" for c in parts if c.tag == "clipitem"}
            out += [f"{name}: a shot does not have its sound linked to it" for (kind, _n), parts in tracks.items() if kind == "video"
                    for c in parts if len(sound & set(found.get(str(c.get("id")), []))) != 2]
    return out


def in_step(xml: str) -> list[str]:
    """Whether each shot of the auto cut shows the very moment its sound is from, by where its clip lies in Everything in sync."""
    every = {s.findtext("name") or "": s for s in _sequences(xml)}
    whole = next((s for n, s in every.items() if n.endswith(f"- {WHOLE}")), None)
    if whole is None:
        return []
    root = ET.fromstring(xml.split("<!DOCTYPE xmeml>")[-1])
    files = {f.get("id"): f.findtext("pathurl") or "" for f in root.iter("file") if f.find("pathurl") is not None}
    begins = {files[i.source]: i.start - i.first for t in whole.findall("media/video/track") for i in items(t)}
    out: list[str] = []
    for name, seen in pictures(xml).items():
        if not name.endswith((f"- {AUTO}", f"- {LIVE}")):
            continue
        for track in every[name].findall("media/video/track"):
            for clip in items(track):
                there = sum(max(0, min(clip.end, s.end) - max(clip.start, s.start)) for s in seen)
                if there < clip.end - clip.start - 1:       # its last frame may be one its file has not quite
                    out.append(f"{name}: at frame {clip.start} a shot has no picture for {clip.end - clip.start - there} frames")
        for track in every[name].findall("media/audio/track"):
            for clip in items(track):
                for shot in seen:
                    a, b = max(clip.start, shot.start), min(clip.end, shot.end)
                    if a < b and begins.get(shot.file, -1) + shot.first + a - shot.start != clip.first + a - clip.start:
                        out.append(f"{name}: at frame {a} the picture is not from the same moment as the sound")
    return out


def counts(xml: str) -> dict[str, int]:
    """How many clips the longest-running track of each timeline has: {timeline: clips on its first sound track}."""
    return {s.findtext("name") or "": len(items(tracks[0])) if (tracks := s.findall("media/audio/track")) else 0 for s in _sequences(xml)}
