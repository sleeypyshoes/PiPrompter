"""Writing an edit as Final Cut Pro 7 XML (xmeml), which Premiere and Resolve both import."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
from urllib.parse import quote
from xml.sax.saxutils import escape, quoteattr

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
    fps: float = 0.0            # a film's own frames a second (0: the timeline's)
    drop: bool = False          # its timecode is drop frame


@dataclass
class Nest:
    """
    A whole timeline used as one clip in another (a nested sequence).
    The cut's sound is one of "Everything in sync": a sound switched off
    there is off in every cut, and a cut pulled longer has more of it.
    number: which of the project's timelines it is, from 1.
    """
    number: int
    name: str
    seconds: float


@dataclass
class Multi:
    """
    All the cameras as one multicam clip (Final Cut's multiclip, which
    Premiere brings in as a multi-camera sequence): each angle a film
    and how long after the first camera it began. A piece of it says
    which angle is live, and the editor can choose another.
    """
    name: str
    seconds: float
    angles: list[tuple[Source, float]]


@dataclass
class Piece:
    """A stretch of a source (a file, a nested timeline or a multicam clip) on the timeline, all in seconds."""
    source: Source | Nest | Multi
    at: float                   # where on the timeline
    start: float                # where in the source
    seconds: float
    name: str = ""
    video: int = 0              # video track (1 up), 0 for none
    audio: tuple[int, ...] = () # audio tracks, one per channel of the source used
    angle: int = 0              # of a multicam clip: the live one, from 0
    fade: bool = False          # its sound crosses over from the piece before it, a frame each way
    enabled: bool = True        # False: its sound starts switched off (the camera's own, or another version of the one heard)
    group: int = 0              # pieces with the same number move and stretch as one (0: only a piece's own picture and sound do)


def url(path: Path) -> str:
    return "file://localhost/" + quote(str(path.resolve()).replace("\\", "/").lstrip("/"), safe="/")


def run_on(pieces: list[Piece], fps: float) -> list[Piece]:
    """
    The same edit without the cuts where nothing changes: a piece that
    carries straight on from the one before it, in the same source and on
    the same tracks, is part of it.
    """
    def frames(seconds: float) -> int:
        return round(seconds * fps)
    out: list[Piece] = []
    last: dict[tuple, int] = {}
    for piece in sorted(pieces, key=lambda p: p.at):
        where = (piece.source.number if isinstance(piece.source, Nest) else (id(piece.source), piece.angle) if isinstance(piece.source, Multi)
                 else piece.source.path)
        key = (where, piece.video, piece.audio, piece.enabled or not piece.audio, piece.group)
        n = last.get(key)
        if n is not None:
            before = out[n]
            if frames(before.at + before.seconds) == frames(piece.at) and frames(before.start) + frames(piece.at) - frames(before.at) == frames(piece.start):
                out[n] = replace(before, seconds=piece.at + piece.seconds - before.at)
                continue
        last[key] = len(out)
        out.append(piece)
    return out


@dataclass
class _Item:
    """Something on a track: a clip, or a crossfade (which has no id)."""
    text: str
    ident: str = ""
    group: object = None


@dataclass
class Timeline:
    """
    A timeline of a project. names: what its tracks are called, by
    ("video" or "audio", which one). take: the name of the take it is of.
    """
    name: str
    pieces: list[Piece]
    markers: list[tuple[float, str, str]] = field(default_factory=list)
    names: dict[tuple[str, int], str] = field(default_factory=dict)
    take: str = ""


class _Doc:
    """One XML document being written: its files are described once, and its items numbered through."""

    def __init__(self, fps: float) -> None:
        self.fps, self.rate, self.base = fps, rate_xml(fps), round(fps)
        self.files: dict[Path, str] = {}
        self.masters: dict[Path, str] = {}      # a source's clip in a bin, if the document has bins
        self.items = 0
        self.multis: dict[int, int] = {}        # a multicam clip already written out in full: its number

    def frames(self, seconds: float) -> int:
        return max(0, round(seconds * self.fps))

    @staticmethod
    def timecode(source: Source, fps: float) -> str:
        """Where a file's timecode begins. It counts whole frames, 30 to the second at 29.97, so by that and not by the clock."""
        base = round(fps)
        total = max(0, round(source.timecode * base)) % (base * 86400)
        said = (total // (base * 3600), total // (base * 60) % 60, total // base % 60, total % base)
        minutes = total // (base * 60)
        number = total - (minutes - minutes // 10) * (base // 15) if source.drop else total
        text = (":".join(f"{n:02d}" for n in said[:3])) + (";" if source.drop else ":") + f"{said[3]:02d}"
        return (f'<timecode>{rate_xml(fps)}<string>{text}</string><frame>{number}</frame>'
                f'<displayformat>{"DF" if source.drop else "NDF"}</displayformat></timecode>')

    def file_xml(self, source: Source) -> str:
        if source.path in self.files:
            return f'<file id="{self.files[source.path]}"/>'
        self.files[source.path] = f"file-{len(self.files) + 1}"
        # A film is described in its own frames, whatever the timeline runs at
        fps = source.fps or self.fps
        rate, media = rate_xml(fps), ""
        if source.video:
            media += (f'<video><samplecharacteristics>{rate}<width>{source.video[0]}</width>'
                      f'<height>{source.video[1]}</height></samplecharacteristics></video>')
        if source.channels:
            media += (f'<audio><samplecharacteristics><depth>16</depth><samplerate>{source.sample_rate}</samplerate>'
                      f'</samplecharacteristics><channelcount>{source.channels}</channelcount></audio>')
        return (f'<file id="{self.files[source.path]}"><name>{escape(source.path.name)}</name>'
                f'<pathurl>{escape(url(source.path))}</pathurl>{rate}<duration>{max(0, round(source.seconds * fps))}</duration>'
                f'{self.timecode(source, fps)}<media>{media}</media></file>')

    def multi_xml(self, multi: Multi, live: int) -> str:
        """
        A multicam clip where a piece uses it. In full the first time;
        after that its angles by id, or Premiere makes a new one of each
        piece. Each camera lies from its first frame, put in step by
        mediadelay: in points in here are not read.
        """
        known = id(multi) in self.multis
        number = self.multis.setdefault(id(multi), len(self.multis) + 1)
        angles = ""
        for n, (source, began) in enumerate(multi.angles, start=1):
            clip = f'id="multiclip-{number}-angle-{n}"'
            on = "TRUE" if n - 1 == live else "FALSE"
            if known:
                body = f'<clip {clip}/>'
            else:
                length, name = self.frames(source.seconds), escape(source.path.name)
                owner = self.masters.get(source.path)
                self.items += 1
                body = (f'<clip {clip}><name>{name}</name><duration>{self.frames(multi.seconds)}</duration>{self.rate}<media><video><track>'
                        f'<clipitem id="clipitem-{self.items}">{f"<masterclipid>{owner}</masterclipid>" if owner else ""}<name>{name}</name>'
                        f'<enabled>TRUE</enabled><duration>{length}</duration>{self.rate}<start>0</start><end>{length}</end><in>0</in><out>{length}</out>'
                        f'<mediadelay>{self.frames(began)}</mediadelay>{self.file_xml(source)}</clipitem></track></video></media></clip>')
            angles += f'<angle><activevideoangle>{on}</activevideoangle><activeaudioangle>FALSE</activeaudioangle>{body}</angle>'
        return (f'<multiclip id="multiclip-{number}"><name>{escape(multi.name)}</name><collapsed>FALSE</collapsed>'
                f'<synctype>1</synctype>{angles}</multiclip>')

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

    def _crossed(self, pieces: list[Piece]) -> set[tuple[int, int]]:
        """The cuts whose sound crosses over: (audio track, frame), where the piece asks for it and both sides have a frame to lend."""
        ends: dict[tuple[int, int], int] = {}
        starts: dict[tuple[int, int], tuple[Piece, int]] = {}
        for piece in pieces:
            first, last, inside = self.frames(piece.at), self.frames(piece.at + piece.seconds), self.frames(piece.start)
            if last - first < 4:
                continue
            for track in piece.audio:
                ends[(track, last)] = self.frames(piece.source.seconds) - (inside + last - first)      # frames left after it
                starts[(track, first)] = (piece, inside)
        return {spot for spot, (piece, inside) in starts.items() if piece.fade and inside >= 1 and ends.get(spot, 0) >= 1}

    def _crossfade(self, at: int) -> str:
        """Two frames of constant gain, one each side of the cut, as Premiere writes its own."""
        return (f'<transitionitem><start>{at - 1}</start><end>{at + 1}</end><alignment>center</alignment>'
                f'<cutPointTicks>{round(TICKS / self.fps)}</cutPointTicks>{self.rate}<effect><name>Cross Fade ( 0dB)</name>'
                f'<effectid>KGAudioTransCrossFade0dB</effectid><effecttype>transition</effecttype><mediatype>audio</mediatype>'
                f'<wipecode>0</wipecode><wipeaccuracy>100</wipeaccuracy><startratio>0</startratio><endratio>1</endratio>'
                f'<reverse>FALSE</reverse></effect></transitionitem>')

    @staticmethod
    def linked(tracks: dict[tuple[str, int], list[_Item]]) -> None:
        """
        Every track's items as text, each group's linked to each other.
        Premiere finds a linked clip by its track and its place there, not
        by its id, and counts the crossfades too (seen in saved projects,
        24 Dec 2026): so the places are only worked out here, once every
        track is whole.
        """
        groups: dict[object, list[tuple[str, str, int, int]]] = {}
        for (kind, track), found in sorted(tracks.items(), key=lambda t: (t[0][0] != "video", t[0][1])):
            for place, item in enumerate(found, start=1):
                if item.ident:
                    groups.setdefault(item.group, []).append((item.ident, kind, track, place))
        links = {group: "".join(f'<link><linkclipref>{ident}</linkclipref><mediatype>{kind}</mediatype><trackindex>{track}</trackindex>'
                                f'<clipindex>{place}</clipindex><groupindex>1</groupindex></link>' for ident, kind, track, place in found)
                 for group, found in groups.items() if len(found) > 1}
        for found in tracks.values():
            for item in found:
                item.text = item.text.replace(LINKS, links.get(item.group, "") if item.ident else "")

    def sequence(self, number: int, name: str, size: tuple[int, int], pieces: list[Piece],
                 markers: list[tuple[float, str, str]] = (), names: dict[tuple[str, int], str] | None = None) -> str:
        rate, frames = self.rate, self.frames
        # Each piece becomes one item per track it sits on, linked so they move as one
        on: dict[tuple[str, int], list[_Item]] = {}
        stereo: dict[int, int] = {}     # the tracks that hold a nested timeline's two sides: which side
        end = 0
        crossed = self._crossed(pieces)
        for n, piece in enumerate(sorted(pieces, key=lambda p: p.at)):
            first, length = frames(piece.at), frames(piece.at + piece.seconds) - frames(piece.at)
            inside = frames(piece.start)
            if length <= 0:
                continue
            end = max(end, first + length)
            spots = [("video", piece.video, 0)] if piece.video else []
            spots += [("audio", track, channel) for channel, track in enumerate(piece.audio, start=1)]
            nest = isinstance(piece.source, (Nest, Multi))
            owner = None if nest else self.masters.get(piece.source.path)
            belongs = f'<masterclipid>{owner}</masterclipid>' if owner else ""
            label = piece.name or (piece.source.name if nest else piece.source.path.name)
            for kind, track, channel in spots:
                self.items += 1
                ident = f"clipitem-{self.items}"        # taken now: a multicam clip written out in full numbers items of its own
                source = (f'<sourcetrack><mediatype>audio</mediatype><trackindex>{channel}</trackindex></sourcetrack>'
                          if kind == "audio" else "")
                # A nested timeline is named by its id: it is written out in full where it stands by itself
                what = (self.multi_xml(piece.source, piece.angle) if isinstance(piece.source, Multi)
                        else f'<sequence id="sequence-{piece.source.number}"/>' if isinstance(piece.source, Nest)
                        else self.file_xml(piece.source))
                side = ""
                if kind == "audio" and isinstance(piece.source, Nest):
                    side = ' premiereChannelType="stereo"'
                    stereo[track] = channel - 1
                # Beside a crossfade a clip's edge is the transition's: written -1, with the frame it lends in its in or out
                into, onto = kind == "audio" and (track, first) in crossed, kind == "audio" and (track, first + length) in crossed
                # Off is said of the clip: Premiere takes no notice of a track that is switched off
                off = kind == "audio" and not piece.enabled
                text = (f'<clipitem id="{ident}"{side}>{belongs}<name>{escape(label)}</name>'
                        f'<enabled>{"FALSE" if off else "TRUE"}</enabled><duration>{frames(piece.source.seconds)}</duration>{rate}'
                        f'<start>{-1 if into else first}</start><end>{-1 if onto else first + length}</end>'
                        f'<in>{inside - into}</in><out>{inside + length + onto}</out>'
                        f'{what}{source}{LINKS}</clipitem>')
                there = on.setdefault((kind, track), [])
                if into:
                    there.append(_Item(self._crossfade(first)))
                there.append(_Item(text, ident, ("group", piece.group) if piece.group else ("piece", n)))
        self.linked(on)

        def tracks(kind: str) -> str:
            out = ""
            for n in range(1, max((t for k, t in on if k == kind), default=1) + 1):
                called = (names or {}).get((kind, n))
                about = f" MZ.TrackName={quoteattr(called)}" if called else ""
                if kind == "audio" and n in stereo:
                    about += f' currentExplodedTrackIndex="{stereo[n]}" totalExplodedTrackCount="2" premiereTrackType="Stereo"'
                out += f'<track{about}>{"".join(i.text for i in on.get((kind, n), []))}</track>'
            return out

        marks = "".join(f'<marker><name>{escape(label)}</name><comment>{escape(comment)}</comment>'
                        f'<in>{frames(at)}</in><out>-1</out></marker>' for at, label, comment in markers)
        return (f'<sequence id="sequence-{number}"><name>{escape(name)}</name><duration>{end}</duration>{rate}'
                f'<timecode>{rate}<string>00:00:00:00</string><frame>0</frame>'
                f'<displayformat>NDF</displayformat></timecode>'
                f'<media><video><format><samplecharacteristics>{rate}<width>{size[0]}</width><height>{size[1]}</height>'
                f'<pixelaspectratio>square</pixelaspectratio></samplecharacteristics></format>{tracks("video")}</video>'
                f'<audio><numOutputChannels>2</numOutputChannels><format><samplecharacteristics><depth>16</depth>'
                f'<samplerate>48000</samplerate></samplecharacteristics></format>{tracks("audio")}</audio></media>'
                f'{marks}</sequence>')


LINKS = "\0links\0"         # where a clip's links go, until its track is whole
TICKS = 254016000000        # Premiere's own unit of time: so many a second
HEAD = '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n<xmeml version="4">'


def sequence(name: str, fps: float, size: tuple[int, int], pieces: list[Piece],
             markers: list[tuple[float, str, str]] = ()) -> str:
    """One timeline, as a document of its own."""
    return f'{HEAD}{_Doc(fps).sequence(1, name, size, pieces, markers)}</xmeml>\n'


def project(name: str, fps: float, size: tuple[int, int], timelines: list[Timeline], cameras: dict[Path, str] | None = None) -> str:
    """
    Everything for the editor in one import: the clips in a Footage bin,
    the sound in an Audio bin, and the timelines in a Sequences bin with
    a bin in it for each take ("01 Its name": Premiere sorts by name, so
    the number keeps them in the order given), their pieces belonging to those clips (so nothing is brought in
    twice). A timeline that another one uses comes before it. cameras:
    which camera's bin each clip goes in, inside Footage, when there are
    several cameras.
    """
    doc = _Doc(fps)
    footage: dict[Path, Source] = {}
    sound: dict[Path, Source] = {}
    for timeline in timelines:
        for piece in timeline.pieces:
            if isinstance(piece.source, Multi):
                for source, _began in piece.source.angles:
                    footage.setdefault(source.path, source)
            elif not isinstance(piece.source, Nest):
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
    # Premiere puts a multicam clip in the bin of the timeline that first uses it, so each take's are with it
    made: dict[str, str] = {}
    for n, t in enumerate(timelines, start=1):
        made[t.take] = made.get(t.take, "") + doc.sequence(n, t.name, size, t.pieces, t.markers, t.names)
    inside = "".join(bin_xml(f"{n:02d} {take}", text) if take else text for n, (take, text) in enumerate(made.items(), start=1))
    return (f'{HEAD}<project><name>{escape(name)}</name><children>{bins}{bin_xml("Sequences", inside)}'
            f'</children></project></xmeml>\n')
