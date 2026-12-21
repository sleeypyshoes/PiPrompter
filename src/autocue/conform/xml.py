"""Writing an edit as Final Cut Pro 7 XML (xmeml), which Premiere and Resolve both import."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote
from xml.sax.saxutils import escape

from ..edl import rate_xml


@dataclass
class Source:
    """A file the edit uses."""
    path: Path
    seconds: float
    timecode: float = 0.0       # seconds since midnight at its start
    video: tuple[int, int] | None = None
    channels: int = 1
    sample_rate: int = 48000


@dataclass
class Nest:
    """
    A whole timeline used as one clip in another (a nested sequence):
    with two cameras, the synced timeline with both angles in it, so a
    cut of it is one clip on one track and can be made a multi-camera
    clip. number: which of the project's timelines it is, from 1.
    """
    number: int
    name: str
    seconds: float


@dataclass
class Piece:
    """A stretch of a source (a file, or a nested timeline) on the timeline, all in seconds."""
    source: Source | Nest
    at: float                   # where on the timeline
    start: float                # where in the source
    seconds: float
    name: str = ""
    video: int = 0              # video track (1 up), 0 for none
    audio: tuple[int, ...] = () # audio tracks, one per channel of the source used
    enabled: bool = True        # False: on a track that starts switched off (another version of the sound under the one heard)


def url(path: Path) -> str:
    return "file://localhost/" + quote(str(path.resolve()).replace("\\", "/").lstrip("/"), safe="/")


class _Doc:
    """One XML document being written: its files are described once, and its items numbered through."""

    def __init__(self, fps: float) -> None:
        self.fps, self.rate, self.base = fps, rate_xml(fps), round(fps)
        self.files: dict[Path, str] = {}
        self.masters: dict[Path, str] = {}      # a source's clip in a bin, if the document has bins
        self.items = 0

    def frames(self, seconds: float) -> int:
        return max(0, round(seconds * self.fps))

    def tc(self, seconds: float) -> str:
        total, base = self.frames(seconds), self.base
        return (f"{total // (base * 3600) % 24:02d}:{total // (base * 60) % 60:02d}:"
                f"{total // base % 60:02d}:{total % base:02d}")

    def file_xml(self, source: Source) -> str:
        if source.path in self.files:
            return f'<file id="{self.files[source.path]}"/>'
        self.files[source.path] = f"file-{len(self.files) + 1}"
        rate, media = self.rate, ""
        if source.video:
            media += (f'<video><samplecharacteristics>{rate}<width>{source.video[0]}</width>'
                      f'<height>{source.video[1]}</height></samplecharacteristics></video>')
        if source.channels:
            media += (f'<audio><samplecharacteristics><depth>16</depth><samplerate>{source.sample_rate}</samplerate>'
                      f'</samplecharacteristics><channelcount>{source.channels}</channelcount></audio>')
        return (f'<file id="{self.files[source.path]}"><name>{escape(source.path.name)}</name>'
                f'<pathurl>{escape(url(source.path))}</pathurl>{rate}<duration>{self.frames(source.seconds)}</duration>'
                f'<timecode>{rate}<string>{self.tc(source.timecode)}</string><frame>{self.frames(source.timecode)}</frame>'
                f'<displayformat>NDF</displayformat></timecode><media>{media}</media></file>')

    def master(self, source: Source) -> str:
        """A source as a clip in a bin: what the editor shows in its project, and what the timelines' pieces belong to."""
        ident = self.masters[source.path] = f"masterclip-{len(self.masters) + 1}"
        length, name = self.frames(source.seconds), escape(source.path.name)

        def item(kind: str, channel: int = 0) -> str:
            self.items += 1
            track = (f'<sourcetrack><mediatype>audio</mediatype><trackindex>{channel}</trackindex></sourcetrack>'
                     if kind == "audio" else "")
            return (f'<track><clipitem id="clipitem-{self.items}"><masterclipid>{ident}</masterclipid><name>{name}</name>'
                    f'<duration>{length}</duration>{self.rate}<start>0</start><end>{length}</end><in>0</in><out>{length}</out>'
                    f'{self.file_xml(source)}{track}</clipitem></track>')
        video = f'<video>{item("video")}</video>' if source.video else ""
        audio = "".join(item("audio", n) for n in range(1, source.channels + 1))
        return (f'<clip id="{ident}"><masterclipid>{ident}</masterclipid><ismasterclip>TRUE</ismasterclip>'
                f'<name>{name}</name><duration>{length}</duration>{self.rate}'
                f'<media>{video}{f"<audio>{audio}</audio>" if audio else ""}</media></clip>')

    def sequence(self, number: int, name: str, size: tuple[int, int], pieces: list[Piece],
                 markers: list[tuple[float, str, str]] = ()) -> str:
        rate, frames = self.rate, self.frames
        # Each piece becomes one item per track it sits on, linked so they move as one
        video: dict[int, list[str]] = {}
        audio: dict[int, list[str]] = {}
        heard: dict[int, bool] = {}     # an audio track is switched off when nothing on it is meant to be heard
        end = 0
        for piece in sorted(pieces, key=lambda p: p.at):
            first, length = frames(piece.at), frames(piece.at + piece.seconds) - frames(piece.at)
            inside = frames(piece.start)
            if length <= 0:
                continue
            end = max(end, first + length)
            spots: list[tuple[str, str, int, int, int]] = []      # id, kind, track, index in its track, source channel
            if piece.video:
                self.items += 1
                spots.append((f"clipitem-{self.items}", "video", piece.video, len(video.setdefault(piece.video, [])) + 1, 0))
            for channel, track in enumerate(piece.audio, start=1):
                heard[track] = heard.get(track, False) or piece.enabled
                self.items += 1
                spots.append((f"clipitem-{self.items}", "audio", track, len(audio.setdefault(track, [])) + 1, channel))
            links = "".join(f'<link><linkclipref>{i}</linkclipref><mediatype>{kind}</mediatype>'
                            f'<trackindex>{track}</trackindex><clipindex>{index}</clipindex></link>'
                            for i, kind, track, index, _ in spots) if len(spots) > 1 else ""
            nest = isinstance(piece.source, Nest)
            owner = None if nest else self.masters.get(piece.source.path)
            belongs = f'<masterclipid>{owner}</masterclipid>' if owner else ""
            label = piece.name or (piece.source.name if nest else piece.source.path.name)
            for item, kind, track, _index, channel in spots:
                source = (f'<sourcetrack><mediatype>audio</mediatype><trackindex>{channel}</trackindex></sourcetrack>'
                          if kind == "audio" else "")
                # A nested timeline is named by its id: it is written out in full where it stands by itself
                what = f'<sequence id="sequence-{piece.source.number}"/>' if nest else self.file_xml(piece.source)
                text = (f'<clipitem id="{item}">{belongs}<name>{escape(label)}</name>'
                        f'<duration>{frames(piece.source.seconds)}</duration>{rate}'
                        f'<start>{first}</start><end>{first + length}</end><in>{inside}</in><out>{inside + length}</out>'
                        f'{what}{source}{links}</clipitem>')
                (video if kind == "video" else audio)[track].append(text)

        def tracks(found: dict[int, list[str]], heard: dict[int, bool] | None = None) -> str:
            return "".join(f'<track>{"<enabled>FALSE</enabled>" if heard and heard.get(n) is False else ""}'
                           f'{"".join(found.get(n, []))}</track>' for n in range(1, max(found, default=1) + 1))

        marks = "".join(f'<marker><name>{escape(label)}</name><comment>{escape(comment)}</comment>'
                        f'<in>{frames(at)}</in><out>-1</out></marker>' for at, label, comment in markers)
        return (f'<sequence id="sequence-{number}"><name>{escape(name)}</name><duration>{end}</duration>{rate}'
                f'<timecode>{rate}<string>00:00:00:00</string><frame>0</frame>'
                f'<displayformat>NDF</displayformat></timecode>'
                f'<media><video><format><samplecharacteristics>{rate}<width>{size[0]}</width><height>{size[1]}</height>'
                f'<pixelaspectratio>square</pixelaspectratio></samplecharacteristics></format>{tracks(video)}</video>'
                f'<audio><numOutputChannels>2</numOutputChannels><format><samplecharacteristics><depth>16</depth>'
                f'<samplerate>48000</samplerate></samplecharacteristics></format>{tracks(audio, heard)}</audio></media>'
                f'{marks}</sequence>')


HEAD = '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n<xmeml version="4">'


def sequence(name: str, fps: float, size: tuple[int, int], pieces: list[Piece],
             markers: list[tuple[float, str, str]] = ()) -> str:
    """One timeline, as a document of its own."""
    return f'{HEAD}{_Doc(fps).sequence(1, name, size, pieces, markers)}</xmeml>\n'


def project(name: str, fps: float, size: tuple[int, int],
            timelines: list[tuple[str, list[Piece], list[tuple[float, str, str]]]],
            cameras: dict[Path, str] | None = None) -> str:
    """
    Everything for the editor in one import: the clips in a Footage bin,
    the sound in an Audio bin, and the timelines in a Sequences bin,
    their pieces belonging to those clips (so nothing is brought in
    twice). timelines: (name, pieces, markers) for each. cameras: which
    camera's bin each clip goes in, inside Footage, when there are
    several cameras.
    """
    doc = _Doc(fps)
    footage: dict[Path, Source] = {}
    sound: dict[Path, Source] = {}
    for _name, pieces, _markers in timelines:
        for piece in pieces:
            if not isinstance(piece.source, Nest):
                (footage if piece.source.video else sound).setdefault(piece.source.path, piece.source)

    def bin_xml(title: str, inside: str) -> str:
        return f'<bin><name>{escape(title)}</name><children>{inside}</children></bin>'
    bins = ""
    if footage and cameras and len(set(cameras.values())) > 1:
        inside = ""
        for camera in sorted(set(cameras.values())):
            inside += bin_xml(camera, "".join(doc.master(s) for p, s in sorted(footage.items()) if cameras.get(p) == camera))
        inside += "".join(doc.master(s) for p, s in sorted(footage.items()) if p not in cameras)
        bins += bin_xml("Footage", inside)
    elif footage:
        bins += bin_xml("Footage", "".join(doc.master(s) for _p, s in sorted(footage.items())))
    if sound:
        bins += bin_xml("Audio", "".join(doc.master(s) for _p, s in sorted(sound.items())))
    made = "".join(doc.sequence(n, title, size, pieces, markers)
                   for n, (title, pieces, markers) in enumerate(timelines, start=1))
    return (f'{HEAD}<project><name>{escape(name)}</name><children>{bins}{bin_xml("Sequences", made)}'
            f'</children></project></xmeml>\n')
