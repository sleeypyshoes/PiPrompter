"""Timecode and frame rates of the cameras' clips, and that every camera is put in step with the mic (the whole path, rehearsed 2026-12-22)."""

import json
import shutil
import struct
import wave
import xml.etree.ElementTree as ET

import numpy as np
import pytest

from autocue.conform import cli, media
from autocue.conform.xml import Source, _Doc

from . import test_conform
from .test_conform import RATE, box, make_mp4

session = test_conform.session

NOTES = ('<NonRealTimeMeta><LtcChangeTable tcFps="25" halfStep="{half}"><LtcChange frameCount="0" value="{ltc}" status="increment"/>'
         '</LtcChangeTable><VideoFormat><VideoFrame captureFps="{fps}p" formatFps="{fps}p"/></VideoFormat>'
         '<Device manufacturer="Sony" modelName="ILCE-7M4" serialNo="1"/></NonRealTimeMeta>')


def with_notes(path, fps=25, ltc="05300110"):
    """What a Sony writes at the end of its clip, the same as in the sidecar on its card."""
    path.write_bytes(path.read_bytes() + box(b"meta", NOTES.format(fps=fps, ltc=ltc, half=str(fps == 50).lower()).encode()))


def with_tmcd(path, number, base=25, drop=False):
    """A timecode track, as DJI and others write one: a sample holding the number of the first frame."""
    entry = bytes(8) + struct.pack(">I4s", 34, b"tmcd") + bytes(6) + struct.pack(">HIIIIBB", 1, 0, int(drop), base * 1000, 1000, base, 0)
    data = path.read_bytes()
    at = len(data) + 8
    trak = box(b"trak", box(b"mdia", box(b"mdhd", bytes(12) + struct.pack(">II", 25000, 1000) + bytes(4)) +
                            box(b"hdlr", bytes(8) + b"tmcd" + bytes(13)) +
                            box(b"minf", box(b"stbl", box(b"stsd", entry) + box(b"stco", struct.pack(">III", 0, 1, at))))))
    path.write_bytes(data + box(b"mdat", struct.pack(">I", number)) + box(b"moov", trak))


@pytest.fixture
def clip(tmp_path):
    path = tmp_path / "C20261222_0001.MP4"
    make_mp4(path, np.zeros(RATE * 2))
    return path


class TestTimecode:
    def test_a_sony_clip_sent_over_wifi_without_its_sidecar(self, clip):
        with_notes(clip)
        assert media.probe(clip).timecode == 10 * 3600 + 60 + 30 + 5 / 25

    def test_at_50_a_sony_counts_25(self, clip):
        with_notes(clip, 50, "20300110")
        found = media.probe(clip)
        assert found.fps == 50 and found.timecode == 10 * 3600 + 60 + 30 + 20 / 25
        assert "<string>10:01:30:40</string>" in _Doc.timecode(Source(clip, 2.0, found.timecode), 50)

    def test_a_dji_clips_timecode_track(self, clip):
        with_tmcd(clip, (10 * 3600 + 90) * 25 + 7)
        found = media.probe(clip)
        assert found.timecode == 10 * 3600 + 90 + 7 / 25 and not found.drop

    @pytest.mark.parametrize("number, said", [(1799, "00:00:59;29"), (1800, "00:01:00;02"), (17982, "00:10:00;00"),
                                              (17981, "00:09:59;29"), (107892, "01:00:00;00")])
    def test_drop_frame_there_and_back(self, clip, number, said):
        with_tmcd(clip, number, 30, True)
        found = media.probe(clip)
        text = _Doc.timecode(Source(clip, 2.0, found.timecode, drop=found.drop), 30000 / 1001)
        assert f"<string>{said}</string><frame>{number}</frame><displayformat>DF</displayformat>" in text

    def test_a_damaged_timecode_track_is_no_timecode(self, clip):
        with_tmcd(clip, 5)
        data = clip.read_bytes()
        at = data.rindex(b"stco") + 12
        clip.write_bytes(data[:at] + struct.pack(">I", 1 << 31) + data[at + 4:])
        assert media.probe(clip).timecode == 0.0

    def test_no_timecode_is_none(self, clip):
        assert media.probe(clip).timecode == 0.0


def test_a_film_is_described_in_its_own_frames(tmp_path):
    """In a 25 frame timeline, a 50 frame clip is still a 50 frame clip."""
    text = _Doc(25).file_xml(Source(tmp_path / "a.MP4", 10.0, 3600.5, (1920, 1080), fps=50.0))
    assert "<rate><timebase>50</timebase><ntsc>FALSE</ntsc></rate><duration>500</duration>" in text
    assert "<string>01:00:00:25</string><frame>180025</frame>" in text


class TestInStep:
    """A second camera is never more than half a frame from the mic, wherever between two frames it began."""

    @pytest.mark.parametrize("first, later", [(0.0, 0.0), (0.0, 0.021), (0.015, 0.03), (0.015, 0.047), (0.022, 0.013), (0.03, 0.005)])
    def test_the_second_camera(self, session, first, later):
        folder, rolled, takes = session
        data = (folder / "C0001.MP4").read_bytes()
        pcm = np.frombuffer(data[data.index(b"mdat") + 4:data.rindex(b"moov") - 4], dtype=">i2").reshape(-1, 2)[:, 0]
        make_mp4(folder / "DJI_0001.MP4", pcm[round(later * RATE):].astype(float))
        make_mp4(folder / "C0001.MP4", pcm[round(first * RATE):].astype(float))
        # The mic as one long recording, begun between two frames of the first camera
        mic = pcm[round(1.2345 * RATE):round(36.0 * RATE)]
        test_conform.write_wav(folder / "run_01_01-00-00.wav", mic, RATE)
        for take, at in zip(takes, (3.0, 9.52, 15.2, 30.04), strict=True):
            take.update(master="audio_x/run_01_01-00-00.wav", masterAt=at - take["audioLead"] - 1.2345)
        (folder / "lines_2026-12-04_01-00-00.jsonl").write_text("\n".join(map(json.dumps, takes)), encoding="utf-8")
        live = [{"t": rolled + t, "ts": round((rolled + t) * 1000), "camera": c, "event": "switch"} for t, c in ((1, "B"), (5, "A"), (11, "B"))]
        (folder / "session_2026-12-04_01-00-00.json").write_text(json.dumps({"version": 1, "name": "Show", "events": live}), encoding="utf-8")
        out = folder / "made"
        shutil.copytree(folder, out)
        cli.make(out, cameras=[f"A={out / 'C0001.MP4'}", f"B={out / 'DJI_0001.MP4'}"], say=lambda line: None)
        began = {"C0001.MP4": round(first * RATE) / RATE, "DJI_0001.MP4": round(later * RATE) / RATE}
        tree = ET.fromstring((out / "Show - Premiere.xml").read_text(encoding="utf-8").split("<!DOCTYPE xmeml>")[1])
        for file in tree.iter("file"):
            if file.findtext("name", "").endswith(".wav"):
                with wave.open(str(out / "Audio" / file.findtext("name"))) as run:      # with a little silence put before it
                    began[file.findtext("name")] = 1.2345 - (run.getnframes() - len(mic)) / RATE
        names = {f.get("id"): f.findtext("name") for f in tree.iter("file") if f.findtext("name")}
        films = {c.get("id"): c.find("media/video/track/clipitem") for c in tree.iter("clip") if "angle" in c.get("id", "") and c.find("media") is not None}
        synced, cut = (next(s for s in tree.iter("sequence") if s.findtext("name") == f"Show - {k}") for k in ("Everything in sync", "Auto cut (live switches)"))

        def frames(sequence, kinds=("video", "audio")):
            shown: dict[int, list] = {}
            for item in (c for k in kinds for c in sequence.findall(f"media/{k}/track/clipitem")):
                start, end, inside = (int(item.findtext(k)) for k in ("start", "end", "in"))
                for n in range(start, end):
                    if item.find("sequence") is not None:
                        shown.setdefault(n, []).extend(frames_of_synced.get(inside + n - start, []))
                    elif item.find("multiclip") is not None:
                        live, = (a.find("clip").get("id") for a in item.iter("angle") if a.findtext("activevideoangle") == "TRUE")
                        name = names[films[live].find("file").get("id")]
                        shown.setdefault(n, []).append((name, began[name] + (inside + n - start - int(films[live].findtext("mediadelay"))) / 25))
                    else:
                        name = names[item.find("file").get("id")]
                        shown.setdefault(n, []).append((name, began[name] + (inside + n - start) / 25))
            return shown
        frames_of_synced = {}
        frames_of_synced = frames(synced, ("audio",))
        for sequence in (synced, cut):
            met = 0
            for there in frames(sequence).values():
                mics = [t for name, t in there if name.startswith("Show - Sound 1 Original")]
                if mics:
                    assert all(abs(t - mics[0]) <= 0.0205 for _name, t in there), there
                    met += any(name.startswith("DJI") for name, _t in there)
            assert met
