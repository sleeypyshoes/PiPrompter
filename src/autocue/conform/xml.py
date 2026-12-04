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
class Piece:
    """A stretch of a source on the timeline, all in seconds."""
    source: Source
    at: float                   # where on the timeline
    start: float                # where in the source
    seconds: float
    name: str = ""
    video: int = 0              # video track (1 up), 0 for none
    audio: tuple[int, ...] = () # audio tracks, one per channel of the source used


def url(path: Path) -> str:
    return "file://localhost/" + quote(str(path.resolve()).replace("\\", "/").lstrip("/"), safe="/")


def sequence(name: str, fps: float, size: tuple[int, int], pieces: list[Piece],
             markers: list[tuple[float, str, str]] = ()) -> str:
    rate = rate_xml(fps)
    base = round(fps)

    def frames(seconds: float) -> int:
        return max(0, round(seconds * fps))

    def tc(seconds: float) -> str:
        total = frames(seconds)
        return "%02d:%02d:%02d:%02d" % (total // (base * 3600) % 24, total // (base * 60) % 60,
                                        total // base % 60, total % base)

    files: dict[Path, str] = {}

    def file_xml(source: Source) -> str:
        if source.path in files:
            return f'<file id="{files[source.path]}"/>'
        files[source.path] = f"file-{len(files) + 1}"
        media = ""
        if source.video:
            media += (f'<video><samplecharacteristics>{rate}<width>{source.video[0]}</width>'
                      f'<height>{source.video[1]}</height></samplecharacteristics></video>')
        if source.channels:
            media += (f'<audio><samplecharacteristics><depth>16</depth><samplerate>{source.sample_rate}</samplerate>'
                      f'</samplecharacteristics><channelcount>{source.channels}</channelcount></audio>')
        return (f'<file id="{files[source.path]}"><name>{escape(source.path.name)}</name>'
                f'<pathurl>{escape(url(source.path))}</pathurl>{rate}<duration>{frames(source.seconds)}</duration>'
                f'<timecode>{rate}<string>{tc(source.timecode)}</string><frame>{frames(source.timecode)}</frame>'
                f'<displayformat>NDF</displayformat></timecode><media>{media}</media></file>')

    # Each piece becomes one item per track it sits on, linked so they move as one
    video: dict[int, list[str]] = {}
    audio: dict[int, list[str]] = {}
    counter = 0
    end = 0
    for piece in sorted(pieces, key=lambda p: p.at):
        first, length = frames(piece.at), frames(piece.at + piece.seconds) - frames(piece.at)
        inside = frames(piece.start)
        if length <= 0:
            continue
        end = max(end, first + length)
        spots: list[tuple[str, str, int, int, int]] = []      # id, kind, track, index in its track, source channel
        if piece.video:
            counter += 1
            spots.append((f"clipitem-{counter}", "video", piece.video, len(video.setdefault(piece.video, [])) + 1, 0))
        for channel, track in enumerate(piece.audio, start=1):
            counter += 1
            spots.append((f"clipitem-{counter}", "audio", track, len(audio.setdefault(track, [])) + 1, channel))
        links = "".join(f'<link><linkclipref>{i}</linkclipref><mediatype>{kind}</mediatype>'
                        f'<trackindex>{track}</trackindex><clipindex>{index}</clipindex></link>'
                        for i, kind, track, index, _ in spots) if len(spots) > 1 else ""
        for item, kind, track, _index, channel in spots:
            source = (f'<sourcetrack><mediatype>audio</mediatype><trackindex>{channel}</trackindex></sourcetrack>'
                      if kind == "audio" else "")
            text = (f'<clipitem id="{item}"><name>{escape(piece.name or piece.source.path.name)}</name>'
                    f'<duration>{frames(piece.source.seconds)}</duration>{rate}'
                    f'<start>{first}</start><end>{first + length}</end><in>{inside}</in><out>{inside + length}</out>'
                    f'{file_xml(piece.source)}{source}{links}</clipitem>')
            (video if kind == "video" else audio)[track].append(text)

    def tracks(found: dict[int, list[str]]) -> str:
        return "".join(f'<track>{"".join(found.get(n, []))}</track>' for n in range(1, max(found, default=1) + 1))

    marks = "".join(f'<marker><name>{escape(label)}</name><comment>{escape(comment)}</comment>'
                    f'<in>{frames(at)}</in><out>-1</out></marker>' for at, label, comment in markers)
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n<xmeml version="4">'
            f'<sequence id="sequence-1"><name>{escape(name)}</name><duration>{end}</duration>{rate}'
            f'<timecode>{rate}<string>00:00:00:00</string><frame>0</frame>'
            f'<displayformat>NDF</displayformat></timecode>'
            f'<media><video><format><samplecharacteristics>{rate}<width>{size[0]}</width><height>{size[1]}</height>'
            f'<pixelaspectratio>square</pixelaspectratio></samplecharacteristics></format>{tracks(video)}</video>'
            f'<audio><numOutputChannels>2</numOutputChannels><format><samplecharacteristics><depth>16</depth>'
            f'<samplerate>48000</samplerate></samplecharacteristics></format>{tracks(audio)}</audio></media>'
            f'{marks}</sequence></xmeml>\n')
