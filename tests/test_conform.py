"""Conform: the takes of a session found in a camera clip's sound, and the edit written from that."""

import json
import sys
import re
import struct
import wave
import zipfile
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from autocue.conform import cli, media, sync
from autocue.edl import xmeml

RATE = 48000


def box(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I4s", len(body) + 8, kind) + body


def make_mp4(path, sound: np.ndarray, fps=25, chunk=4800, quicktime=False):
    """A small MP4 as a Sony camera writes it: big-endian PCM stereo ('twos') and a picture track."""
    stereo = np.repeat(sound.astype(">i2")[:, None], 2, axis=1)
    data = stereo.tobytes()
    frames = len(sound)
    seconds = frames / RATE
    ftyp = box(b"ftyp", b"XAVC" + bytes(8))
    first = len(ftyp) + 8
    offsets = list(range(first, first + len(data), chunk * 4))
    mvhd = box(b"mvhd", bytes(12) + struct.pack(">II", 1000, int(seconds * 1000)) + bytes(80))

    def trak(kind, scale, stsd, tables):
        mdhd = box(b"mdhd", bytes(12) + struct.pack(">II", scale, int(seconds * scale)) + bytes(4))
        hdlr = box(b"hdlr", bytes(8) + kind + bytes(13))
        data = box(b"hdlr", bytes(4) + b"dhlralis" + bytes(13)) if quicktime else b""
        return box(b"trak", box(b"mdia", mdhd + hdlr + box(b"minf", data + box(b"stbl", box(b"stsd", stsd) + tables))))
    picture = bytes(8) + struct.pack(">I4s", 86, b"avc1") + bytes(24) + struct.pack(">HH", 3840, 2160) + bytes(50)
    video = trak(b"vide", 25000, picture,
                 box(b"stts", struct.pack(">IIII", 0, 1, int(seconds * fps), 25000 // fps)))
    entry = bytes(8) + struct.pack(">I4s", 36, b"twos") + bytes(16) + struct.pack(">HHHHI", 2, 16, 0, 0, RATE << 16)
    last = frames - chunk * (len(offsets) - 1)
    stsc = struct.pack(">II", 0, 2 if last != chunk and len(offsets) > 1 else 1) + struct.pack(">III", 1, chunk, 1)
    if last != chunk and len(offsets) > 1:
        stsc += struct.pack(">III", len(offsets), last, 1)
    audio = trak(b"soun", RATE, entry,
                 box(b"stts", struct.pack(">IIII", 0, 1, frames, 1)) + box(b"stsc", stsc) +
                 box(b"stsz", struct.pack(">III", 0, 4, frames)) +
                 box(b"stco", struct.pack(">II", 0, len(offsets)) + b"".join(struct.pack(">I", o) for o in offsets)))
    path.write_bytes(ftyp + box(b"mdat", data) + box(b"moov", mvhd + video + audio))


def write_wav(path, sound: np.ndarray, rate=16000):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(sound.astype("<i2").tobytes())


@pytest.fixture
def session(tmp_path):
    """Forty seconds of a camera's sound, rolled at a known time, with four takes of speech-like noise in it."""
    rng = np.random.default_rng(7)
    rolled = 1_796_000_000.0
    voice = np.zeros(40 * RATE)
    # Something like speech: noise in bursts, different all the way along
    envelope = np.repeat(rng.random(40 * 20) ** 3, RATE // 20)
    voice = rng.normal(0, 6000, 40 * RATE) * envelope
    camera = voice + rng.normal(0, 300, len(voice))                 # the camera's own mic: the same sound, its own noise
    make_mp4(tmp_path / "C0001.MP4", camera)
    (tmp_path / "C0001M01.XML").write_text(
        '<NonRealTimeMeta><LtcChangeTable tcFps="25"><LtcChange frameCount="0" value="05300110" status="increment"/>'
        '</LtcChangeTable><VideoFormat><VideoFrame captureFps="25p" formatFps="25p"/></VideoFormat></NonRealTimeMeta>',
        encoding="utf-8")
    takes, pieces = [], []
    for n, (start, length) in enumerate([(3.0, 4.0), (9.52, 3.0), (15.2, 5.0), (30.04, 2.5)], start=1):
        lead = 0.2
        cut = voice[int((start - lead) * RATE):int((start + length) * RATE)]
        mic = cut[::3] * 0.5 + rng.normal(0, 200, len(cut[::3]))    # the Pi's mic: 16 kHz, quieter, its own noise
        write_wav(tmp_path / f"take_{n:04d}.wav", mic)
        takes.append({"id": n, "sentence": n - 1, "take": 1, "at": rolled + start + length, "duration": length,
                      "audioLead": lead, "audioLength": length + lead, "audioRate": 16000,
                      "audio": f"audio_x/take_{n:04d}.wav", "heard": f"Line number {n}.", "text": f"Line number {n}.",
                      "falseStart": False, "rating": "good" if n == 1 else ""})
        pieces.append({"name": f"Line {n} take 1", "file": f"take_{n:04d}.wav", "file_seconds": length + lead,
                       "file_tc": 0.0, "sample_rate": 16000, "start": lead, "end": lead + length})
    (tmp_path / "lines_2026-12-04_01-00-00.jsonl").write_text(
        "\n".join(json.dumps(t) for t in takes), encoding="utf-8")
    (tmp_path / "session_2026-12-04_01-00-00.json").write_text(json.dumps({
        "version": 1, "name": "Show", "cameras": [{"name": "A", "address": "x"}],
        "events": [{"t": rolled + 0.6, "camera": "A", "event": "recording"}]}), encoding="utf-8")
    (tmp_path / "autocue_2026-12-04_01-00-00.xml").write_text(xmeml("Show", 25, pieces), encoding="utf-8")
    return tmp_path, rolled, takes


class TestMedia:
    def test_a_camera_clip_is_read_without_ffmpeg(self, session):
        """Length, frame rate, picture size, the sidecar's timecode and the PCM sound come from the file."""
        folder, _, _ = session
        clip = media.probe(folder / "C0001.MP4")
        assert abs(clip.seconds - 40) < 0.01 and clip.fps == 25 and (clip.width, clip.height) == (3840, 2160)
        assert clip.codec == b"twos" and clip.channels == 2 and clip.sample_rate == RATE
        assert clip.timecode == 10 * 3600 + 1 * 60 + 30 + 5 / 25
        sound = media.clip_audio(clip)
        assert abs(len(sound) - 40 * media.RATE) <= 1 and float(np.abs(sound).max()) > 1000

    def test_sound_that_is_not_pcm_wants_ffmpeg(self, tmp_path, monkeypatch):
        monkeypatch.setattr(media.shutil, "which", lambda _name: None)
        clip = media.Clip(tmp_path / "x.mp4", codec=b"mp4a")
        with pytest.raises(RuntimeError, match="ffmpeg"):
            media.clip_audio(clip)


class TestSync:
    def test_a_take_is_found_to_the_frame(self, session):
        folder, _, takes = session
        sound = media.clip_audio(media.probe(folder / "C0001.MP4"))
        for take, start in zip(takes, (3.0, 9.52, 15.2, 30.04)):
            match = sync.find(media.wav_audio(folder / f"take_{take['id']:04d}.wav"), sound)
            assert abs(match.seconds - (start - 0.2)) < 0.02 and match.strength > sync.SURE

    def test_sound_that_is_not_in_the_clip_is_not_believed(self, session):
        folder, _, _ = session
        sound = media.clip_audio(media.probe(folder / "C0001.MP4"))
        other = np.random.default_rng(1).normal(0, 3000, 3 * media.RATE).astype(np.float32)
        assert sync.find(other, sound).strength < sync.SURE
        assert sync.find(other[:100], sound) is None                 # too short to go by

    def test_a_take_that_disagrees_goes_by_the_others(self):
        found = {1: (100.0, sync.Match(10.0, 5.0)), 2: (120.0, sync.Match(30.01, 4.0)),
                 3: (130.0, sync.Match(7.0, 3.0)), 4: (140.0, sync.Match(50.0, 1.3))}
        started, own = sync.settle(found)
        assert abs(started - 90.0) < 0.02 and own == {1: True, 2: True, 3: False, 4: True}     # faint, but it agrees
        assert sync.settle({1: (100.0, sync.Match(10.0, 1.0))}) == (None, {1: False})
        # One strong false match does not outweigh two that agree, and a hint of when it rolled rules matches out
        found = {1: (100.0, sync.Match(10.0, 3.0)), 2: (120.0, sync.Match(30.0, 3.0)), 3: (130.0, sync.Match(7.0, 5.5))}
        assert abs(sync.settle(found)[0] - 90.0) < 0.01
        started, own = sync.settle(found, about=124.0)
        assert started == 123.0 and own == {1: False, 2: False, 3: True}
        assert sync.settle(found, about=500.0)[0] is None


class TestConform:
    def test_the_folder_becomes_a_synced_edit(self, session, capsys):
        folder, rolled, takes = session
        assert cli.main([str(folder)]) == 0
        said = capsys.readouterr().out
        assert "Camera A, C0001.MP4: 4 takes, 4 takes found by sound." in said
        synced = (folder / "Show - Synced.xml").read_text(encoding="utf-8")
        # The clip on V1 with both its channels, the Pi's four takes under it, a marker each
        assert synced.count("<clipitem ") == 3 + 1 and synced.count("<marker>") == 4
        # The prompter mic is one file the length of the clip, each take at the sample it was found at,
        # so it cannot sit a fraction of a frame out as the takes' own files would
        with wave.open(str(folder / "Audio" / "C0001 prompter mic.wav")) as w:
            assert w.getframerate() == 16000 and abs(w.getnframes() - 40 * 16000) <= 1
            laid = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2")
        with wave.open(str(folder / "take_0002.wav")) as w:
            own = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2")
        at = round((9.52 - 0.2) * 16000)
        assert max(abs(int(np.argmax(np.correlate(laid[at - 40:at + 4000 + 40].astype(float), own[:4000].astype(float), "valid"))) - 40), 0) <= 2
        assert not laid[:round(2.7 * 16000)].any()
        assert "C0001.MP4</name><pathurl>file://localhost/" in synced and "<width>3840</width>" in synced
        assert "<name>L1 T1 (good)</name><comment>Line number 1.</comment><in>75</in>" in synced   # 3.0 s at 25 fps
        assert "<string>10:01:30:05</string>" in synced
        # The cutdown: each piece of the Pi's edit, with the picture from where the take was found
        cutdown = (folder / "Show - Cutdown.xml").read_text(encoding="utf-8")
        video = cutdown[cutdown.index("</format>"):cutdown.index("<audio><numOutputChannels>")]
        spans = [tuple(int(x) for x in m) for m in __import__("re").findall(
            r"<start>(\d+)</start><end>(\d+)</end><in>(\d+)</in><out>(\d+)</out>", video)]
        assert spans == [(0, 100, 75, 175), (100, 175, 238, 313), (175, 300, 380, 505), (300, 363, 751, 814)]
        sound = cutdown[cutdown.index("<audio><numOutputChannels>"):]
        assert sound.count("<start>100</start><end>175</end><in>238</in><out>313</out>") == 3    # two channels and the mic, as one
        import xml.etree.ElementTree as ET
        for text in (synced, cutdown):
            ET.fromstring(text.split("<!DOCTYPE xmeml>")[1])           # well formed
        assert cutdown.count("<link>") == 4 * 9                       # picture and two channels, linked
        # Subtitles on the clip's own time
        srt = (folder / "Subtitles" / "C0001.srt").read_text(encoding="utf-8")
        assert "1\n00:00:03,000 --> 00:00:07,000\nLine number 1.\n" in srt.replace(",001", ",000").replace(",999", ",000") or \
            "00:00:03,0" in srt
        assert (folder / "Report.txt").read_text(encoding="utf-8").startswith("Session Show")

    def zipped(self, folder, tmp_path_factory):
        """The session as the Edit zip from the remote, and its clips as on a camera card."""
        card = tmp_path_factory.mktemp("card")
        for name in ("C0001.MP4", "C0001M01.XML"):
            (folder / name).rename(card / name)
        (folder / "autocue_2026-12-04_01-00-00.srt").write_text("1\n00:00:00,000 --> 00:00:04,000\nLine number 1.\n", encoding="utf-8")
        bundle = tmp_path_factory.mktemp("dl") / "autocue.zip"
        with zipfile.ZipFile(bundle, "w") as z:
            for path in folder.iterdir():
                z.write(path, path.name)
        return bundle, card

    def test_a_zip_becomes_a_laid_out_session_folder(self, session, tmp_path_factory, monkeypatch):
        """Session/, Footage/ (from the card), Audio/, Subtitles/ and the two XMLs."""
        folder, rolled, _ = session
        bundle, card = self.zipped(folder, tmp_path_factory)
        edits = tmp_path_factory.mktemp("edits")
        # The card: one clip from the session and one from another day
        other = card / "C0009.MP4"
        other.write_bytes(b"x")
        import os
        os.utime(card / "C0001.MP4", (rolled + 40, rolled + 40))
        os.utime(other, (rolled - 86400, rolled - 86400))
        monkeypatch.setattr(cli, "card_clips", lambda window, slack=1200: [
            p for p in sorted(card.glob("*.MP4")) if window[0] - slack <= p.stat().st_mtime <= window[1] + slack + 3600])
        assert cli.main([str(bundle), "--edits", str(edits)]) == 0
        root = edits / "2026-12-04 0100 Show"
        assert sorted(p.name for p in root.iterdir()) == [
            "Audio", "Footage", "Misc", "Open in Premiere (Windows).bat", "XML", "shoot.json", "shoot.json.lock"]
        assert sorted(p.name for p in (root / "Misc").iterdir()) == ["Report.txt", "Session", "Subtitles"]
        assert sorted(p.name for p in (root / "XML").iterdir()) == ["Show - Cutdown.srt", "Show - Cutdown.xml", "Show - Premiere.xml", "Show - Synced.xml"]
        assert sorted(p.name for p in (root / "Footage").iterdir()) == ["C0001.MP4", "C0001M01.XML"]
        assert (root / "Misc" / "Session" / "take_0001.wav").is_file() and (root / "Misc" / "Subtitles" / "C0001.srt").is_file()
        assert "Footage/C0001.MP4" in (root / "XML" / "Show - Synced.xml").read_text(encoding="utf-8")
        # Run again on the folder: it is done again in place
        (root / "XML" / "Show - Synced.xml").unlink()
        assert cli.main([str(root)]) == 0 and (root / "XML" / "Show - Synced.xml").is_file()

    def test_a_session_folder_is_made_from_the_template_folder(self, session, tmp_path_factory, monkeypatch):
        """The template's own folders are used, whatever their case, and its project is named for the script."""
        folder, _, _ = session
        bundle, card = self.zipped(folder, tmp_path_factory)
        template = tmp_path_factory.mktemp("tpl") / "PROJECT TEMPLATE FOLDER"
        for name in ("Audio", "MIsc", "Premiere/Adobe Premiere Pro Auto-Save", "VIdeo", "XML"):
            (template / name).mkdir(parents=True)
        (template / "Premiere" / "AutoCue Template.prproj").write_bytes(b"project")
        (template / "Premiere" / "Adobe Premiere Pro Auto-Save" / "old.prproj").write_bytes(b"x")
        monkeypatch.setattr(cli, "card_clips", lambda window, slack=1200: sorted(card.glob("*.MP4")))
        edits = tmp_path_factory.mktemp("edits")
        assert cli.main([str(bundle), "--edits", str(edits), "--template", str(template)]) == 0
        root = edits / "2026-12-04 0100 Show"
        files = sorted(str(p.relative_to(root)).replace(chr(92), "/") for p in root.rglob("*")
                       if p.is_file() and "Session" not in p.parts)
        assert files == ["Audio/C0001 prompter mic.wav", "MIsc/Report.txt", "MIsc/Subtitles/C0001.srt",
                         "Open in Premiere (Windows).bat", "Premiere/Show.prproj", "VIdeo/C0001.MP4", "VIdeo/C0001M01.XML",
                         "XML/Show - Cutdown.srt", "XML/Show - Cutdown.xml", "XML/Show - Premiere.xml",
                         "XML/Show - Synced.xml", "shoot.json", "shoot.json.lock"]
        assert (root / "MIsc" / "Session" / "take_0001.wav").is_file()
        assert "VIdeo/C0001.MP4" in (root / "XML" / "Show - Synced.xml").read_text(encoding="utf-8")
        # Done again, the edit in the project is not touched and nothing is copied over it
        (root / "Premiere" / "Show.prproj").write_bytes(b"my edit")
        assert cli.main([str(bundle), "--edits", str(edits), "--template", str(template)]) == 0
        assert (root / "Premiere" / "Show.prproj").read_bytes() == b"my edit"
        assert cli.main([str(root)]) == 0

    def test_without_clips_it_says_where_to_put_them(self, session, tmp_path_factory, monkeypatch, capsys):
        folder, _, _ = session
        bundle, _card = self.zipped(folder, tmp_path_factory)
        monkeypatch.setattr(cli, "card_clips", lambda window, slack=1200: [])
        edits = tmp_path_factory.mktemp("edits")
        assert cli.main([str(bundle), "--edits", str(edits)]) == 2
        assert "Put the camera's card in this PC" in capsys.readouterr().err
        assert (edits / "2026-12-04 0100 Show" / "Footage").is_dir()

    def test_the_session_is_fetched_from_the_prompter(self, session, tmp_path_factory, monkeypatch):
        folder, _, _ = session
        bundle, card = self.zipped(folder, tmp_path_factory)
        asked = []

        def urlopen(url, timeout=0):
            asked.append(url.full_url)
            return open(bundle, "rb")
        monkeypatch.setattr(cli.fetching.urllib.request, "urlopen", urlopen)
        monkeypatch.setattr(cli, "card_clips", lambda window, slack=1200: sorted(card.glob("*.MP4")))
        edits = tmp_path_factory.mktemp("edits")
        assert cli.main(["--pi", "http://pi.test:8000/", "--edits", str(edits)]) == 0
        assert asked == ["http://pi.test:8000/line-check/edit.zip"]
        assert (edits / "2026-12-04 0100 Show" / "XML" / "Show - Synced.xml").is_file()

    def test_with_no_folder_named_the_edit_goes_under_the_home_folder_as_it_is_now(self, session, tmp_path_factory, monkeypatch):
        """The default was worked out once, when the file was loaded, so a home folder set after that was missed."""
        folder, _, _ = session
        bundle, card = self.zipped(folder, tmp_path_factory)
        home = tmp_path_factory.mktemp("home")
        monkeypatch.setattr(cli.Path, "home", classmethod(lambda cls: home))
        monkeypatch.setattr(cli, "card_clips", lambda window, slack=1200: sorted(card.glob("*.MP4")))
        root = cli.make(bundle, say=lambda line: None)
        assert root == home / "Videos" / "Autocue" / "2026-12-04 0100 Show"

    def test_a_take_shot_while_the_camera_was_off_is_reported(self, session, capsys):
        folder, rolled, takes = session
        late = dict(takes[0], id=9, at=rolled + 500.0, audio="audio_x/take_0009.wav")
        write_wav(folder / "take_0009.wav", np.random.default_rng(3).normal(0, 3000, 16000 * 3))
        with open(folder / "lines_2026-12-04_01-00-00.jsonl", "a", encoding="utf-8") as f:
            f.write("\n" + json.dumps(late))
        assert cli.main([str(folder)]) == 0
        assert "In no clip: take 9" in capsys.readouterr().out

    def test_no_clips_and_old_zips_are_explained(self, tmp_path, capsys):
        assert cli.main([str(tmp_path / "nothing"), "--no-open"]) == 2
        (tmp_path / "x.txt").write_text("x")
        with pytest.raises(SystemExit, match="Download the Edit zip again"):
            cli.main([str(tmp_path)])


class TestForTheEditor:
    """One file to import with everything in bins, and a launcher that points it at the media where it now lies."""

    def test_the_project_file_has_bins_and_both_timelines(self, session):
        import xml.etree.ElementTree as ET
        folder, rolled, takes = session
        assert cli.main([str(folder)]) == 0
        tree = ET.fromstring((folder / "Show - Premiere.xml").read_text(encoding="utf-8").split("<!DOCTYPE xmeml>")[1])
        bins = {b.findtext("name"): b for b in tree.findall("project/children/bin")}
        assert list(bins) == ["Footage", "Audio", "Sequences"]
        assert [c.findtext("name") for c in bins["Footage"].findall("children/clip")] == ["C0001.MP4"]
        assert [c.findtext("name") for c in bins["Audio"].findall("children/clip")] == ["C0001 prompter mic.wav"]
        take, = bins["Sequences"].findall("children/bin")       # one bin for each take, with its number and name
        assert take.findtext("name") == "01 Show" and not bins["Sequences"].findall("children/sequence")
        assert [s.findtext("name") for s in take.findall("children/sequence")] == ["Show - Everything in sync", "Show - Auto cut"]
        # Each file is described once (in its bin) and referred to after; every piece of a timeline belongs to its clip
        described = [f.get("id") for f in tree.iter("file") if f.find("pathurl") is not None]
        assert sorted(described) == sorted(set(described)) and len(described) == 2
        masters = {c.get("id") for c in tree.iter("clip")}
        pieces = [i for s in tree.iter("sequence") for i in s.iter("clipitem") if i.find("file") is not None]
        assert pieces and all(i.findtext("masterclipid") in masters for i in pieces)
        ids = [i.get("id") for i in tree.iter("clipitem")]
        assert len(ids) == len(set(ids))
        # The timelines by themselves are still written, as they were
        assert "<project>" not in (folder / "Show - Synced.xml").read_text(encoding="utf-8")

    def test_the_launcher_is_a_windows_batch_file(self, session):
        folder, rolled, takes = session
        assert cli.main([str(folder)]) == 0
        raw = (folder / "Open in Premiere (Windows).bat").read_bytes()
        assert raw.startswith(b"@echo off" + bytes([13, 10])) and b"#POWERSHELL#" in raw and raw.count(bytes([10])) == raw.count(bytes([13, 10]))
        raw.decode("ascii")                 # nothing a Windows code page would garble

    @pytest.mark.skipif(not sys.platform.startswith("win"), reason="the launcher is for Windows")
    def test_the_launcher_points_the_timelines_at_the_media_where_it_now_lies(self, session, tmp_path_factory, monkeypatch):
        """Run for real, with opening the project and the folder window stood in for."""
        import shutil
        import subprocess
        import xml.etree.ElementTree as ET
        from pathlib import Path
        from urllib.parse import unquote
        folder, rolled, takes = session
        assert cli.main([str(folder)]) == 0
        moved = tmp_path_factory.mktemp("down loads & more") / "Show (1)"
        (moved / "Footage").mkdir(parents=True)
        (moved / "Audio").mkdir()
        (moved / "XML").mkdir()
        shutil.copy(folder / "C0001.MP4", moved / "Footage" / "C0001.MP4")
        shutil.copy(folder / "Audio" / "C0001 prompter mic.wav", moved / "Audio" / "C0001 prompter mic.wav")
        for name in ("Show - Premiere.xml", "Show - Synced.xml"):
            text = (folder / name).read_text(encoding="utf-8")
            (moved / "XML" / name).write_text(text.replace("C0001%20prompter%20mic.wav", "gone%20astray.wav")
                                              if name.endswith("Synced.xml") else text, encoding="utf-8")
        script = (folder / "Open in Premiere (Windows).bat").read_text(encoding="ascii").split("#POWERSHELL#")[-1]
        # The same script, with nothing opened on the desktop of whoever runs the tests
        script = "function Start-Process { }" + chr(10) + script
        (moved / "run.ps1").write_text(script, encoding="utf-8")
        monkeypatch.setenv("AUTOCUE_SELF", str(moved / "Open in Premiere (Windows).bat"))
        done = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(moved / "run.ps1")],
                              capture_output=True, text=True, timeout=120)
        assert done.returncode == 0, done.stderr
        assert "Media found here: 2 files. Timelines pointed at them: 2." in done.stdout
        assert "gone astray.wav" in done.stdout and "Show - Premiere.xml" in done.stdout
        tree = ET.fromstring((moved / "XML" / "Show - Premiere.xml").read_text(encoding="utf-8").split("<!DOCTYPE xmeml>")[1])
        urls = sorted(u.text for u in tree.iter("pathurl"))
        assert all(u.startswith("file://localhost/") for u in urls)
        there = [Path(unquote(u[len("file://localhost/"):])) for u in urls]
        assert [p.name for p in there] == ["C0001 prompter mic.wav", "C0001.MP4"] and all(p.is_file() for p in there)
        assert all(moved in p.parents for p in there)
        # The clip was found; the sound that is not here is left as it was, and said
        synced = (moved / "XML" / "Show - Synced.xml").read_text(encoding="utf-8")
        assert "gone%20astray.wav" in synced and "down%20loads%20%26amp%3B%20more" not in synced


class TestTwoCameras:
    """Two cameras' clips lie in one footage folder on the prompter: each clip says which model shot it."""

    def clip(self, path, model="", size=1000, embedded=True):
        note = f'<NonRealTimeMeta><Device manufacturer="Sony" modelName="{model}" serialNo="1"/></NonRealTimeMeta>'.encode() if model else b""
        path.write_bytes(bytes(size) + (note if embedded else b"") + bytes(200))
        if model and not embedded:
            path.with_name(path.stem + "M01.XML").write_bytes(note)
        return path

    def test_a_clip_says_which_camera_it_came_from(self, tmp_path):
        from autocue.conform import media
        assert media.device(self.clip(tmp_path / "C20261205_0013.MP4", "ILCE-7M4")) == "ILCE-7M4"      # written in the clip
        assert media.device(self.clip(tmp_path / "C0051.MP4", "ILCE-7M3", embedded=False)) == "ILCE-7M3"   # in its sidecar
        assert media.device(self.clip(tmp_path / "plain.MP4")) == "" and media.device(tmp_path / "gone.MP4") == ""

    def test_each_model_is_a_camera_and_the_one_with_most_footage_is_a(self, tmp_path):
        big = self.clip(tmp_path / "C20261205_0013.MP4", "ILCE-7M4", size=9000)
        small = self.clip(tmp_path / "C0051.MP4", "ILCE-7M3", size=3000)
        also = self.clip(tmp_path / "C0052.MP4", "ILCE-7M3", size=3000)
        (tmp_path / "Proxy").mkdir()
        cameras, models = cli.by_camera(tmp_path)
        assert cameras == [f"A={big}", f"B={small}", f"B={also}"]
        assert models == {"A": "ILCE-7M4", "B": "ILCE-7M3"}
        assert list(cli.clips_for(tmp_path, cameras)) == ["A", "B"]

    def test_each_camera_has_its_own_bin_inside_footage(self):
        import xml.etree.ElementTree as ET
        from pathlib import Path
        from autocue.conform.xml import Piece, Source, Timeline, project
        a = Source(Path("/f/C20261205_0013.MP4"), 30.0, 0.0, (3840, 2160), 2, 48000)
        b = Source(Path("/f/C0051.MP4"), 30.0, 0.0, (1920, 1080), 2, 48000)
        mic = Source(Path("/f/run_01.wav"), 30.0, 0.0, None, 1, 48000)
        pieces = [Piece(a, 0.0, 0.0, 30.0, "a", video=1, audio=(1, 2)), Piece(b, 0.0, 0.0, 30.0, "b", video=2, audio=(3, 4)),
                  Piece(mic, 0.0, 0.0, 30.0, "mic", audio=(5,))]
        cameras = {a.path: "Camera A (ILCE-7M4)", b.path: "Camera B (ILCE-7M3)"}
        tree = ET.fromstring(project("Show", 25, (3840, 2160), [Timeline("Show - Synced", pieces)], cameras).split("<!DOCTYPE xmeml>")[1])
        footage = next(x for x in tree.findall("project/children/bin") if x.findtext("name") == "Footage")
        inside = {x.findtext("name"): [c.findtext("name") for c in x.findall("children/clip")] for x in footage.findall("children/bin")}
        assert inside == {"Camera A (ILCE-7M4)": ["C20261205_0013.MP4"], "Camera B (ILCE-7M3)": ["C0051.MP4"]}
        assert footage.findall("children/clip") == []
        # One camera, or none named: the clips lie in Footage itself, as before
        tree = ET.fromstring(project("Show", 25, (3840, 2160), [Timeline("Show - Synced", pieces)]).split("<!DOCTYPE xmeml>")[1])
        footage = next(x for x in tree.findall("project/children/bin") if x.findtext("name") == "Footage")
        assert len(footage.findall("children/clip")) == 2 and footage.findall("children/bin") == []

    def test_one_model_or_none_said_is_all_camera_a_as_before(self, tmp_path):
        self.clip(tmp_path / "C0001.MP4", "ILCE-7M4")
        self.clip(tmp_path / "C0002.MP4", "ILCE-7M4")
        assert cli.by_camera(tmp_path) == ([f"A={tmp_path}"], {})
        plain = tmp_path / "plain"
        plain.mkdir()
        self.clip(plain / "C0001.MP4")
        assert cli.by_camera(plain) == ([f"A={plain}"], {})


class TestTheBlankProject:
    def test_a_folder_already_there_is_given_the_project_and_one_there_is_left_alone(self, tmp_path):
        template, root = tmp_path / "template", tmp_path / "2026-12-04 0100 Show"
        (template / "Premiere").mkdir(parents=True)
        (template / "Premiere" / "AutoCue Template.prproj").write_bytes(b"blank")
        (root / "Footage").mkdir(parents=True)                  # made before there was a template
        cli.from_template(template, root, "Show")
        assert (root / "Premiere" / "Show.prproj").read_bytes() == b"blank"
        assert sorted(p.name for p in root.iterdir()) == ["Footage", "Premiere"]       # its layout is not changed under it
        (root / "Premiere" / "Show.prproj").write_bytes(b"an edit, hours of it")
        cli.from_template(template, root, "Show")
        assert (root / "Premiere" / "Show.prproj").read_bytes() == b"an edit, hours of it"
        assert len(list(root.rglob("*.prproj"))) == 1


class TestAClipThatIsNotTheRecordings:
    def test_one_roll_a_clip_does_not_pair_them_off_when_a_clip_is_a_strangers(self, session, capsys):
        """
        Two rolls and two clips, but the first clip is from before the
        recording (it was filed by mistake) and the short second roll's
        own clip is missing. Paired off by their order, the real clip
        would be held to the second roll and its takes thrown out.
        """
        folder, rolled, takes = session
        rng = np.random.default_rng(3)
        make_mp4(folder / "C0000.MP4", rng.normal(0, 3000, RATE))          # a second of something else
        about = json.loads((folder / "session_2026-12-04_01-00-00.json").read_text(encoding="utf-8"))
        about["events"] = [{"t": rolled + 0.6, "camera": "A", "event": "recording"},
                           {"t": rolled + 40.5, "camera": "A", "event": "stopped"},
                           {"t": rolled + 60.0, "camera": "A", "event": "recording"},
                           {"t": rolled + 63.0, "camera": "A", "event": "stopped"}]
        (folder / "session_2026-12-04_01-00-00.json").write_text(json.dumps(about), encoding="utf-8")
        assert cli.main([str(folder)]) == 0
        said = capsys.readouterr().out
        assert "C0001.MP4: 4 takes, 4 takes found by sound." in said
        assert "C0000.MP4" not in (folder / "Show - Synced.xml").read_text(encoding="utf-8")


ORIGINAL, CLEANED, ENHANCED = (f"Show - Sound {n}.wav" for n in ("1 Original", "2 Cleaned", "3 Enhanced"))


class TestMasters:
    """Each run of the mic is one long recording: the edits cut into it, and no new sound files are made."""

    def with_master(self, folder, rolled, takes, early=1.0):
        """The session as it is now: one long 32-bit float recording that began `early` before the camera rolled."""
        from autocue.wavs import wav_header
        # The fixture's own draws again, to have the same voice
        envelope = np.repeat(np.random.default_rng(7).random(40 * 20) ** 3, RATE // 20)
        voice = np.random.default_rng(7)
        voice.random(40 * 20)
        voice = voice.normal(0, 6000, 40 * RATE) * envelope
        whole = np.concatenate([np.zeros(int(early * RATE)), voice * 0.5]) / 32768.0
        (folder / "run_01_01-00-00.wav").write_bytes(wav_header(RATE, len(whole)) + whole.astype("<f4").tobytes())
        pieces, at = [], 0.0
        for take in takes:
            (folder / f"take_{take['id']:04d}.wav").unlink()      # the takes' own small files are not sent any more
            start = take["at"] - take["duration"] - take["audioLead"] - rolled
            take.update(master="audio_x/run_01_01-00-00.wav", masterAt=round(start + early, 4))
            pieces.append({"take": take["id"], "name": f"Line {take['id']} take 1", "at": at,
                           "start": take["audioLead"], "seconds": take["duration"]})
            at += take["duration"]
        (folder / "lines_2026-12-04_01-00-00.jsonl").write_text("\n".join(json.dumps(t) for t in takes), encoding="utf-8")
        about = folder / "session_2026-12-04_01-00-00.json"
        session = json.loads(about.read_text(encoding="utf-8"))
        session["masters"] = [{"file": "audio_x/run_01_01-00-00.wav", "rate": RATE, "seconds": 41.0, "started": rolled - early}]
        about.write_text(json.dumps(session), encoding="utf-8")
        (folder / "edit_2026-12-04_01-00-00.json").write_text(json.dumps({"fps": 25, "pieces": pieces}), encoding="utf-8")
        (folder / "autocue_2026-12-04_01-00-00.xml").unlink()
        return pieces

    def test_the_edits_cut_into_the_long_recording(self, session):
        folder, rolled, takes = session
        self.with_master(folder, rolled, takes)
        assert cli.main([str(folder)]) == 0
        report = (folder / "Report.txt").read_text(encoding="utf-8")
        assert "4 takes, 4 takes found by sound" in report and "each run whole" in report
        # Nothing is cut up: the one file made is the run itself, whole, begun on one of the clip's frames
        assert [p.name for p in (folder / "Audio").iterdir()] == [ORIGINAL]

        def items(name):
            text = (folder / name).read_text(encoding="utf-8")
            out = []
            for item in re.findall(r"<clipitem .*?</clipitem>", text, re.S):
                number = {k: int(re.search(rf"<{k}>(-?\d+)</{k}>", item).group(1)) for k in ("start", "end", "in", "out")}
                out.append((re.search(r"<name>([^<]*)</name>", item).group(1), number))
            return text, out
        text, synced = items("Show - Synced.xml")
        assert ORIGINAL in text
        mic = [n for name, n in synced if name == "Sound 1 Original"]
        clip = [n for name, n in synced if name == "C0001.MP4"]
        # The run began a second before the camera: it sits first, whole, and the clip a second (25 frames) in
        assert mic == [{"start": 0, "end": 1025, "in": 0, "out": 1025}] and clip[0]["start"] == 25
        # The same sound at the same frame of both: a take's first sample in the clip is its first in the run
        from autocue.wavs import read_wav
        run = read_wav(folder / "Audio" / ORIGINAL, 4.0, 0.5)[1]
        cam = media.clip_audio(media.probe(folder / "C0001.MP4"))[int(3.0 * media.RATE):int(3.5 * media.RATE)]
        mono = run[:len(run) - len(run) % 6].reshape(-1, 6).mean(axis=1)
        assert np.corrcoef(mono[:len(cam)], cam[:len(mono)])[0, 1] > 0.95
        text, cutdown = items("Show - Cutdown.xml")
        first = [n for name, n in cutdown if name in ("Line 1 take 1", "Sound 1 Original - Line 1 take 1")]
        # Take 1 is said from 3.0 s into the clip, 4.0 s into the run: picture and sound cut at the same moment
        assert {(n["in"], n["out"] - n["in"]) for n in first} == {(75, 100), (100, 100)}
        assert text.count("take_0001.wav") == 0 and ORIGINAL in text

    def with_versions(self, folder, rolled, takes, versions=None):
        """The run's clean and enhanced files beside it (quieter copies), its breaths in the session file."""
        from autocue.wavs import read_wav, wav_header
        self.with_master(folder, rolled, takes)
        _, raw = read_wav(folder / "run_01_01-00-00.wav")
        for kind, scale in (("clean", 0.5), ("enhanced", 0.25)):
            (folder / f"{kind}_run_01_01-00-00.wav").write_bytes(wav_header(RATE, len(raw)) + (raw * scale).astype("<f4").tobytes())
        about = folder / "session_2026-12-04_01-00-00.json"
        session = json.loads(about.read_text(encoding="utf-8"))
        session["masters"][0].update(breaths=[[2.0, 2.3]], breathsHow="reduced 10 dB")
        about.write_text(json.dumps(session), encoding="utf-8")
        if versions:
            edit = folder / "edit_2026-12-04_01-00-00.json"
            edit.write_text(json.dumps({**json.loads(edit.read_text(encoding="utf-8")), "versions": versions}), encoding="utf-8")

    @staticmethod
    def mic_tracks(text):
        """The audio tracks holding the prompter mic: (switched on, the files on it)."""
        out = []
        for body in re.findall(r"<track>(.*?)</track>", text.split("<audio>", 1)[-1], re.S):
            files = set(re.findall(r"<name>(Show - Sound \d [^<]*\.wav)</name>", body))
            if files:
                heard = set(re.findall(r"<enabled>(\w+)</enabled>", body))
                assert len(heard) == 1 and not body.startswith("<enabled>")      # said of each clip: Premiere ignores it on a track
                out.append((heard == {"TRUE"}, files))
        return out

    def test_the_original_cleaned_and_enhanced_are_there_by_name_with_the_cleaned_on(self, session):
        folder, rolled, takes = session
        self.with_versions(folder, rolled, takes)
        assert cli.main([str(folder)]) == 0
        audio = folder / "Audio"
        assert sorted(p.relative_to(audio).as_posix() for p in audio.rglob("*")) == [ORIGINAL, CLEANED, ENHANCED]
        from autocue.wavs import read_wav
        _, raw = read_wav(audio / ORIGINAL)
        _, enh = read_wav(audio / ENHANCED)
        _, cleaned = read_wav(audio / CLEANED)
        assert len(enh) == len(raw) == len(cleaned) and np.allclose(cleaned, raw * 0.5, atol=1e-6)
        assert np.allclose(enh, raw * 0.25, atol=1e-6)      # padded the same: in step with the picture
        for name in ("Show - Synced.xml", "Show - Cutdown.xml"):
            text = (folder / name).read_text(encoding="utf-8")
            tracks = self.mic_tracks(text)
            assert [on for on, _ in tracks] == [False, True, False], name
            assert [f for _, f in tracks] == [{ORIGINAL}, {CLEANED}, {ENHANCED}]
            spans = [re.findall(r"<start>(\d+)</start><end>(\d+)</end><in>(\d+)</in>", body)
                     for body in re.findall(r"<track>(.*?)</track>", text.split("<audio>", 1)[-1], re.S) if "Show - Sound" in body]
            assert len(spans) == 3 and spans[0]
            assert spans[0] == spans[1] == spans[2]        # all cut at the same points
        report = (folder / "Report.txt").read_text(encoding="utf-8")
        assert "from the top: 1 Original, 2 Cleaned, 3 Enhanced" in report and "Only 2 Cleaned is switched on" in report

    def test_each_breath_is_marked_on_the_synced_timeline(self, session):
        folder, rolled, takes = session
        self.with_versions(folder, rolled, takes)
        assert cli.main([str(folder)]) == 0
        text = (folder / "Show - Synced.xml").read_text(encoding="utf-8")
        marks = re.findall(r"<marker><name>(breath[^<]*)</name><comment>[^<]*</comment><in>(\d+)</in>", text)
        assert marks == [("breath, reduced 10 dB", "50")]        # 2 s into the run, which sits at the timeline's start

    def test_clean_and_enhanced_only_leaves_the_raw_out(self, session):
        folder, rolled, takes = session
        self.with_versions(folder, rolled, takes, versions="processed")
        assert cli.main([str(folder)]) == 0
        assert sorted(p.name for p in (folder / "Audio").rglob("*.wav")) == [CLEANED, ENHANCED]
        tracks = self.mic_tracks((folder / "Show - Cutdown.xml").read_text(encoding="utf-8"))
        assert tracks == [(True, {CLEANED}), (False, {ENHANCED})]

    @pytest.mark.parametrize("kept", ["raw", "clean", "enhanced"])
    def test_the_one_the_user_kept_is_the_one_switched_on(self, session, kept):
        folder, rolled, takes = session
        self.with_versions(folder, rolled, takes)
        edit = folder / "edit_2026-12-04_01-00-00.json"
        edit.write_text(json.dumps({**json.loads(edit.read_text(encoding="utf-8")), "versions": "all", "sound": kept}), encoding="utf-8")
        assert cli.main([str(folder)]) == 0
        order = {"raw": ORIGINAL, "clean": CLEANED, "enhanced": ENHANCED}
        for xml in ("Show - Synced.xml", "Show - Cutdown.xml"):
            tracks = self.mic_tracks((folder / xml).read_text(encoding="utf-8"))
            assert tracks == [(kind == kept, {file}) for kind, file in order.items()]        # the others stay, off

    def test_with_no_other_versions_it_is_as_before(self, session):
        folder, rolled, takes = session
        self.with_master(folder, rolled, takes)
        assert cli.main([str(folder)]) == 0
        text = (folder / "Show - Synced.xml").read_text(encoding="utf-8")
        assert self.mic_tracks(text) == [(True, {ORIGINAL})]
        assert [p.name for p in (folder / "Audio").rglob("*")] == [ORIGINAL]

    def test_made_again_on_a_folder_that_was_sent(self, session):
        """What is sent has no Session/run_...wav and the like: the sounds come from Audio, by the names there, and nothing is left double."""
        folder, rolled, takes = session
        self.with_versions(folder, rolled, takes)
        assert cli.main([str(folder)]) == 0
        before = {p.name: p.read_bytes() for p in (folder / "Audio").rglob("*.wav")}
        tracks = self.mic_tracks((folder / "Show - Cutdown.xml").read_text(encoding="utf-8"))
        for own in folder.glob("*run_01_01-00-00.wav"):
            own.unlink()
        assert cli.main([str(folder)]) == 0
        assert self.mic_tracks((folder / "Show - Cutdown.xml").read_text(encoding="utf-8")) == tracks and len(tracks) == 3
        assert {p.name for p in (folder / "Audio").rglob("*.wav")} == set(before)

    def test_an_edit_from_before_the_names_is_made_again_with_them(self, session):
        folder, rolled, takes = session
        self.with_versions(folder, rolled, takes)
        audio = folder / "Audio"
        for kind, own in (("", audio), ("clean_", audio / "Clean"), ("enhanced_", audio / "Enhanced")):
            own.mkdir(exist_ok=True)
            (folder / f"{kind}run_01_01-00-00.wav").rename(own / f"{kind}run_01_01-00-00.wav")
        assert cli.main([str(folder)]) == 0
        assert sorted(p.relative_to(audio).as_posix() for p in audio.rglob("*")) == [ORIGINAL, CLEANED, ENHANCED]

    def test_a_zip_puts_the_runs_with_the_sound(self, session, tmp_path_factory, monkeypatch):
        folder, rolled, takes = session
        self.with_master(folder, rolled, takes)
        card = tmp_path_factory.mktemp("card")
        for name in ("C0001.MP4", "C0001M01.XML"):
            (folder / name).rename(card / name)
        bundle = tmp_path_factory.mktemp("dl") / "autocue.zip"
        with zipfile.ZipFile(bundle, "w") as z:
            for path in folder.iterdir():
                z.write(path, path.name)
        monkeypatch.setattr(cli, "card_clips", lambda window, slack=1200: sorted(card.glob("*.MP4")))
        edits = tmp_path_factory.mktemp("edits")
        assert cli.main([str(bundle), "--edits", str(edits)]) == 0
        root = edits / "2026-12-04 0100 Show"
        assert [p.name for p in (root / "Audio").iterdir()] == [ORIGINAL]
        assert (root / "Misc" / "Session" / "run_01_01-00-00.wav").is_file()      # as the Pi made it, untouched
        assert f"Audio/{ORIGINAL}".replace(" ", "%20") in (root / "XML" / "Show - Cutdown.xml").read_text(encoding="utf-8")
        assert cli.main([str(root)]) == 0                           # and again on the folder, the runs where they now are


class TestPiClips:
    """Clips the Pi recorded itself from a camera on USB."""

    def test_a_quicktime_file_is_read_like_a_cameras(self, tmp_path):
        """The Pi's clips are QuickTime: each track has a second handler box, which is not the track's kind."""
        sound = np.random.default_rng(1).normal(0, 3000, 2 * RATE)
        make_mp4(tmp_path / "usb.mov", sound, quicktime=True)
        clip = cli.media.probe(tmp_path / "usb.mov")
        assert clip.codec == b"twos" and clip.fps == 25 and len(cli.media.clip_audio(clip)) == 2 * cli.media.RATE

    def stamped(self, folder, rolled, at=0.6):
        (folder / "C0001.MP4").rename(folder / "usb_2026-12-04_01-00-00.mov")
        (folder / "C0001M01.XML").unlink()
        about = folder / "session_2026-12-04_01-00-00.json"
        session = json.loads(about.read_text(encoding="utf-8"))
        session["events"] = [{"t": rolled + at, "camera": "USB", "event": "clip", "file": "usb_2026-12-04_01-00-00.mov"}]
        about.write_text(json.dumps(session), encoding="utf-8")

    def test_the_clip_is_its_own_camera_and_its_sound_still_settles_it(self, session):
        folder, rolled, _ = session
        self.stamped(folder, rolled)
        assert cli.main([str(folder)]) == 0
        report = (folder / "Report.txt").read_text(encoding="utf-8")
        assert "Camera USB, usb_2026-12-04_01-00-00.mov: 4 takes, 4 takes found by sound" in report

    def test_without_sound_to_go_by_the_pis_stamp_places_it(self, session, monkeypatch):
        folder, rolled, _ = session
        self.stamped(folder, rolled, at=0.0)

        def silent(clip):
            raise RuntimeError("no sound in it")
        monkeypatch.setattr(cli.media, "clip_audio", silent)
        assert cli.main([str(folder)]) == 0
        report = (folder / "Report.txt").read_text(encoding="utf-8")
        assert "4 takes, by the Pi's own clock." in report and "ROUGH" not in report
        synced = (folder / "Show - Synced.xml").read_text(encoding="utf-8")
        assert "usb_2026-12-04_01-00-00.mov" in synced

    def test_the_clips_are_fetched_from_the_prompter(self, session, tmp_path_factory, monkeypatch):
        import io
        folder, rolled, _ = session
        self.stamped(folder, rolled)
        clip = (folder / "usb_2026-12-04_01-00-00.mov").read_bytes()
        (folder / "usb_2026-12-04_01-00-00.mov").unlink()
        asked: list[str] = []

        class Reply(io.BytesIO):
            headers = {"Content-Length": str(len(clip))}

        def urlopen(url, timeout=0):
            asked.append(url.full_url)
            return Reply(clip)
        monkeypatch.setattr(cli.fetching.urllib.request, "urlopen", urlopen)
        footage = tmp_path_factory.mktemp("footage")
        said: list[str] = []
        session_data = json.loads((folder / "session_2026-12-04_01-00-00.json").read_text(encoding="utf-8"))
        cli.pull(session_data, footage, "http://pi.test:8000/", said.append)
        assert asked == ["http://pi.test:8000/clips/usb_2026-12-04_01-00-00.mov"]
        assert (footage / "usb_2026-12-04_01-00-00.mov").read_bytes() == clip and "fetching" in said[0]
        cli.pull(session_data, footage, "http://pi.test:8000/", said.append)      # there already: not fetched again
        assert len(said) == 1

        def gone(url, timeout=0):
            raise OSError("no route")
        monkeypatch.setattr(cli.fetching.urllib.request, "urlopen", gone)
        (footage / "usb_2026-12-04_01-00-00.mov").unlink()
        cli.pull(session_data, footage, "http://pi.test:8000/", said.append)
        assert "couldn't fetch it" in said[-1]


class TestApp:
    """The window over the same job."""

    def test_settings_are_kept_between_runs(self, tmp_path):
        from autocue.conform import app
        path = tmp_path / "x" / "edit.json"
        assert app.load_settings(path) == app.DEFAULTS
        app.save_settings({**app.DEFAULTS, "edits": "D:/Edits", "open_project": True}, path)
        path.write_text(path.read_text(encoding="utf-8").replace("{", '{"junk": 1, "open_folder": "yes",', 1), encoding="utf-8")
        kept = app.load_settings(path)
        assert kept["edits"] == "D:/Edits" and kept["open_project"] is True
        assert kept["open_folder"] is True and "junk" not in kept          # nonsense in the file is passed over

    def test_what_is_on_the_prompter(self, monkeypatch):
        import io
        from autocue.conform import app
        monkeypatch.setattr(app.urllib.request, "urlopen", lambda url, timeout=0: io.BytesIO(json.dumps({"recordings": [
            {"name": "Old", "takes": 3, "updated": 1}, {"name": "Show", "takes": 12, "updated": 1_796_000_000, "current": True}]}).encode()))
        assert app.on_prompter("http://pi.test").startswith("Show  ·  12 takes")

        def down(url, timeout=0):
            raise OSError("no route")
        monkeypatch.setattr(app.urllib.request, "urlopen", down)
        assert "Can't reach the prompter" in app.on_prompter("http://pi.test")

    def test_the_window_makes_the_edit(self, session, tmp_path_factory, monkeypatch):
        """The window opens, runs the job on a session folder and says it is done."""
        tk = pytest.importorskip("tkinter")
        from autocue.conform import app
        folder, _, _ = session
        monkeypatch.setattr(app, "on_prompter", lambda pi: "Show  ·  4 takes")
        monkeypatch.setattr(app.pull, "find", lambda known=(), look=True: None)     # no prompter, and no looking round the network
        monkeypatch.setattr(app.os, "startfile", lambda path: opened.append(path), raising=False)
        opened: list = []
        try:
            root = tk.Tk()
        except tk.TclError:
            pytest.skip("no display")
        root.withdraw()
        window = app.App(root, tmp_path_factory.mktemp("cfg") / "edit.json")
        window.source.set("file")
        window.zip.set(str(folder))
        window.start()
        for _ in range(200):
            root.update()
            window.tick() if False else None
            if not window.busy:
                break
            import time
            time.sleep(0.05)
        text = window.log.get("1.0", "end")
        assert "Done." in text and "4 takes found by sound" in text and window.made == folder
        assert opened == [folder] and (folder / "Show - Synced.xml").is_file()
        window.close()


class TestFilmedUpright:
    """A phone held upright films on its side, with a note to show it turned."""

    @pytest.mark.parametrize("version", [0, 1])
    def test_the_picture_is_taller_than_it_is_wide(self, tmp_path, version):
        make_mp4(tmp_path / "a.mov", np.zeros(RATE))
        whole = (tmp_path / "a.mov").read_bytes()
        assert (media.probe(tmp_path / "a.mov").width, media.probe(tmp_path / "a.mov").height) == (3840, 2160)
        one = 1 << 16
        for turn, shape in (((0, one, 0, -one, 0, 0), (2160, 3840)), ((0, -one, 0, one, 0, 0), (2160, 3840)),
                            ((-one, 0, 0, 0, -one, 0), (3840, 2160)), ((one, 0, 0, 0, one, 0), (3840, 2160))):
            tkhd = box(b"tkhd", bytes([version]) + bytes(51 if version else 39) + struct.pack(">6i", *turn) + bytes(20))
            at = whole.index(b"trak") + 4       # the picture's track is the first
            grown = bytearray(whole[:at] + tkhd + whole[at:])
            for name in (b"moov", b"trak"):
                where = grown.index(name) - 4
                grown[where:where + 4] = struct.pack(">I", struct.unpack(">I", grown[where:where + 4])[0] + len(tkhd))
            (tmp_path / "b.mov").write_bytes(grown)
            clip = media.probe(tmp_path / "b.mov")
            assert (clip.width, clip.height) == shape


class TestMadeApart:
    """On the prompter the edit is made in a process of its own, so the prompter is never held up by it."""

    async def test_the_edit_is_made_in_another_process_and_what_it_says_comes_back(self, session, tmp_path):
        from autocue.conform import apart
        folder, _, _ = session
        said: list[str] = []
        root = await apart.make(folder, edits=tmp_path / "edits", say=said.append)
        assert root == folder and (folder / "Show - Synced.xml").is_file()
        assert any("takes found by sound" in line for line in said)

    async def test_what_went_wrong_is_said_plainly(self, tmp_path):
        from autocue.conform import apart
        with pytest.raises(RuntimeError, match="not found"):
            await apart.make(tmp_path / "nothing.zip", edits=tmp_path / "edits", say=lambda line: None)

    async def test_on_an_ipad_it_is_made_inside_the_app(self, session, tmp_path, monkeypatch):
        """No other program can be started there: nothing is, and the edit is the same."""
        from autocue.conform import apart

        async def refused(*_a, **_k):
            raise FileNotFoundError(2, "No such file or directory", "Studio")
        monkeypatch.setenv("GORILLAGEAR_ONE_PROGRAM", "1")
        monkeypatch.setattr(apart.asyncio, "create_subprocess_exec", refused)
        folder, _, _ = session
        said: list[str] = []
        assert await apart.make(folder, edits=tmp_path / "edits", say=said.append) == folder
        assert (folder / "Show - Synced.xml").is_file() and any("takes found by sound" in line for line in said)
        with pytest.raises(RuntimeError, match="not found"):
            await apart.make(tmp_path / "nothing.zip", edits=tmp_path / "edits", say=said.append)

    async def test_inside_the_app_a_job_over_at_once_still_says_what_went_wrong(self, tmp_path, monkeypatch):
        """Its thread may have ended before anyone waits for it."""
        import threading

        from autocue.conform import apart

        async def at_once(work):
            thread = threading.Thread(target=work)
            thread.start()
            thread.join()
        monkeypatch.setenv("GORILLAGEAR_ONE_PROGRAM", "1")
        monkeypatch.setattr(apart.asyncio, "to_thread", at_once)
        with pytest.raises(RuntimeError, match="not found"):
            await apart.make(tmp_path / "nothing.zip", edits=tmp_path / "edits", say=lambda _line: None)

    async def test_inside_the_app_it_rests_while_recording_and_stops_when_told(self, session, tmp_path, monkeypatch):
        """A thread can't be held still from outside: it waits where it next says something."""
        import asyncio

        from autocue.conform import apart
        monkeypatch.setenv("GORILLAGEAR_ONE_PROGRAM", "1")
        folder, _, _ = session
        said: list[str] = []
        making = asyncio.ensure_future(apart.make(folder, edits=tmp_path / "edits", say=said.append, busy=lambda: True))
        await asyncio.sleep(1)
        assert not making.done() and not said
        making.cancel()
        with pytest.raises(asyncio.CancelledError):
            await making
        await asyncio.sleep(0.5)
        assert not (folder / "Show - Synced.xml").exists()

    def test_the_prompter_makes_its_edits_this_way(self):
        from pathlib import Path
        source = (Path(__file__).parent.parent / "src" / "autocue" / "server.py").read_text(encoding="utf-8")
        assert "await apart.make(bundle" in source and "in_background(work)" not in source


class TestTwoCamerasOnOneTrack:
    """With two cameras the cut has one picture track of multicam clips (more in test_three_timelines.py)."""

    def tree(self, folder):
        import xml.etree.ElementTree as ET
        text = (folder / "Show - Premiere.xml").read_text(encoding="utf-8")
        found = {s.findtext("name"): s for s in ET.fromstring(text.split("<!DOCTYPE xmeml>")[1]).iter("sequence") if s.find("media") is not None}
        return found["Show - Everything in sync"], found["Show - Auto cut"], found

    def test_each_cut_is_a_multicam_with_its_sound_linked(self, session):
        folder, _, takes = session
        import shutil
        shutil.copyfile(folder / "C0001.MP4", folder / "C0051.MP4")      # the second camera heard the same room
        cli.make(folder, cameras=[f"A={folder / 'C0001.MP4'}", f"B={folder / 'C0051.MP4'}"], say=lambda line: None)
        synced, cutdown, every = self.tree(folder)
        assert len(every) == 2
        # The synced timeline is as before: an angle on each of two video tracks
        assert [len(t.findall("clipitem")) for t in synced.findall("media/video/track")] == [1, 1]
        # The cut: one video track, every clip on it the one multicam, no file of its own
        tracks = cutdown.findall("media/video/track")
        assert len(tracks) == 1
        cuts = tracks[0].findall("clipitem")
        assert len(cuts) == 4 and all(c.find("file") is None and c.find("multiclip").get("id") == "multiclip-1" for c in cuts)
        assert [c.findtext("name") for c in cuts] == [f"Line {n} take 1" for n in (1, 2, 3, 4)]
        # Each begins in the synced timeline where its take lies there (its marker is at the same frame, give or take one)
        marks = sorted(int(m.findtext("in")) for m in synced.findall("marker"))
        assert all(abs(int(c.findtext("in")) - mark) <= 1 for c, mark in zip(cuts, marks))
        assert all(int(c.findtext("out")) - int(c.findtext("in")) == int(c.findtext("end")) - int(c.findtext("start")) for c in cuts)
        # Its sound is Everything in sync, a stereo pair, cut at the same places
        sound = cutdown.findall("media/audio/track")
        assert len(sound) == 2 and all(len(t.findall("clipitem")) == 4 for t in sound)
        assert all(c.find("sequence").get("id") == synced.get("id") for t in sound for c in t.findall("clipitem"))
        assert [c.findtext("start") for c in sound[0].findall("clipitem")] == [c.findtext("start") for c in cuts]
        # The cutdown as a file of its own cannot name another timeline: it stays as it was, the angles one above the other
        flat = (folder / "Show - Cutdown.xml").read_text(encoding="utf-8")
        assert "<sequence id=" in flat and flat.count("<sequence") == 1 and "C0051.MP4" in flat

    def test_one_camera_is_cut_as_it_always_was(self, session):
        folder, _, _ = session
        cli.make(folder, say=lambda line: None)
        _, cutdown, _ = self.tree(folder)
        cuts = cutdown.findall("media/video/track")[0].findall("clipitem")
        assert len(cuts) == 4 and all(c.find("file") is not None and c.find("sequence") is None for c in cuts)

    def test_a_nested_timeline_is_named_by_its_id_and_is_no_clip_in_a_bin(self):
        from pathlib import Path
        from autocue.conform.xml import Nest, Piece, Source, Timeline, project
        a = Source(Path("/f/C0001.MP4"), 30.0, 0.0, (3840, 2160), 2, 48000)
        whole = [Piece(a, 0.0, 0.0, 30.0, "a", video=1, audio=(1, 2))]
        cut = [Piece(Nest(1, "Show - Synced", 30.0), 0.0, 12.0, 4.0, "Line 1 take 1", video=1)]
        text = project("Show", 25, (3840, 2160), [Timeline("Show - Synced", whole), Timeline("Show - Cutdown", cut)])
        assert text.count('<sequence id="sequence-1">') == 1 and text.count('<sequence id="sequence-1"/>') == 1
        assert "<in>300</in><out>400</out><sequence id=\"sequence-1\"/>" in text and text.count("<clip id=") == 1


class TestARecordingCutIntoFiles:
    """Cameras cut a long recording into several files, wherever that falls: in the middle of a take too."""

    def cut_up(self, folder, *at):
        whole = media.probe(folder / "C0001.MP4")
        raw = (folder / "C0001.MP4").read_bytes()
        start = raw.index(b"mdat") + 4
        sound = np.frombuffer(raw[start:start + int(whole.seconds * RATE) * 4], dtype=">i2")[::2]
        (folder / "C0001.MP4").unlink()
        (folder / "C0001M01.XML").unlink()
        edges = [0, *at, whole.seconds]
        for n, (a, b) in enumerate(zip(edges, edges[1:], strict=False), start=1):
            make_mp4(folder / f"GX{n:02d}0001.MP4", sound[round(a * RATE):round(b * RATE)])

    @staticmethod
    def items(folder, name):
        text = (folder / name).read_text(encoding="utf-8")
        files, out = {}, []
        for item in re.findall(r"<clipitem .*?</clipitem>", text, re.S):
            ident = re.search(r'<file id="([^"]+)"', item).group(1)
            named = re.search(r"<file id=[^>]*>\s*<name>([^<]+)</name>", item)
            if named:
                files[ident] = named.group(1)
            n = {k: int(re.search(rf"<{k}>(-?\d+)</{k}>", item).group(1)) for k in ("start", "end", "in", "out")}
            out.append((files[ident], re.search(r"<name>([^<]*)</name>", item).group(1), n))
        return out

    @pytest.mark.parametrize("master", [True, False])
    def test_a_take_across_two_files_keeps_its_picture(self, session, master):
        folder, rolled, takes = session
        if master:
            TestMasters().with_master(folder, rolled, takes)
        self.cut_up(folder, 17.36)                      # take 3 is said from 15.2 to 20.2
        assert cli.main([str(folder)]) == 0
        report = (folder / "Report.txt").read_text(encoding="utf-8")
        assert "without a picture" not in report and "In no clip" not in report and "NOT PLACED" not in report
        synced = {name: n for file, name, n in self.items(folder, "Show - Synced.xml") if file.startswith("GX")}
        assert synced["GX020001.MP4"]["start"] == synced["GX010001.MP4"]["end"]       # end to end: no gap, no overlap
        third = [(file, n) for file, name, n in self.items(folder, "Show - Cutdown.xml") if name in ("Line 3 take 1", "Sound 1 Original - Line 3 take 1")]
        one = next(n for file, n in third if file == "GX010001.MP4")
        two = next(n for file, n in third if file == "GX020001.MP4")
        assert one["out"] == round(17.36 * 25) and two["in"] == 0 and two["start"] == one["end"]
        assert abs(one["in"] - 15.2 * 25) <= 1 and two["end"] - one["start"] == 125
        # The mic runs on under both, the same moments of it
        mic = sorted((n for file, n in third if not file.endswith(".MP4")), key=lambda n: n["start"])
        assert mic[0]["start"] == one["start"] and mic[-1]["end"] == two["end"]
        for a, b in zip(mic, mic[1:], strict=False):
            assert b["start"] == a["end"]

    def test_the_mic_and_the_picture_are_the_same_moment_in_both_files(self, session):
        folder, rolled, takes = session
        TestMasters().with_master(folder, rolled, takes)
        self.cut_up(folder, 17.36)
        assert cli.main([str(folder)]) == 0
        looked = 0
        for file, name, n in self.items(folder, "Show - Cutdown.xml"):
            if file == ORIGINAL:
                looked += 1
                clip = next(m for f, _n, m in self.items(folder, "Show - Cutdown.xml") if f.startswith("GX") and m["start"] == n["start"])
                part = next(f for f, _n, m in self.items(folder, "Show - Cutdown.xml") if f.startswith("GX") and m["start"] == n["start"])
                # The run began a second (25 frames) before the camera
                assert abs(n["in"] - (clip["in"] + (434 if part.startswith("GX02") else 0) + 25)) <= 1, name
        assert looked >= 4

    def test_a_file_with_no_whole_take_in_it_is_placed_by_the_one_before(self, session):
        folder, rolled, takes = session
        TestMasters().with_master(folder, rolled, takes)
        self.cut_up(folder, 31.0)                       # take 4 is said from 30.04 to 32.54: nothing whole after the cut
        assert cli.main([str(folder)]) == 0
        report = (folder / "Report.txt").read_text(encoding="utf-8")
        assert "NOT PLACED" not in report and "without a picture" not in report
        assert {f for f, name, _n in self.items(folder, "Show - Cutdown.xml") if name == "Line 4 take 1" and f.startswith("GX")} == {
            "GX010001.MP4", "GX020001.MP4"}

    def test_two_recordings_are_not_joined(self, session):
        """GX010001 and GX010002: two recordings, each where its own sound puts it."""
        folder, rolled, takes = session
        TestMasters().with_master(folder, rolled, takes)
        self.cut_up(folder, 14.0)
        (folder / "GX020001.MP4").rename(folder / "GX010002.MP4")
        assert cli.main([str(folder)]) == 0
        synced = {name: n for file, name, n in self.items(folder, "Show - Synced.xml") if file.startswith("GX")}
        assert abs(synced["GX010002.MP4"]["start"] - synced["GX010001.MP4"]["end"]) <= 1


class TestAClipNotInYet:
    def test_it_is_told_apart_from_clips_that_do_not_line_up(self, monkeypatch):
        clip = SimpleNamespace(path=Path("A.MP4"))
        placed = [SimpleNamespace(camera="A", started=1.0, clip=clip)]
        rolled = {"events": [{"event": "recording", "camera": name} for name in ("A7III", "A7IV")]}
        monkeypatch.setattr(cli.media, "device", lambda path: "ILCE-7M4")
        monkeypatch.setattr(cli.bodies, "about", lambda path: {})
        monkeypatch.setattr(cli.live, "who", lambda *a: {"A7IV": "A"})
        with pytest.raises(cli.Missing) as told:
            cli.all_there(rolled, placed, [])
        assert told.value.coming and told.value.cameras == ["A7III"]
        cli.all_there(rolled, placed, ["A7III"])            # asked for without it: made
        placed[0].started = None
        with pytest.raises(cli.Missing) as told:
            cli.all_there(rolled, placed, [])
        assert not told.value.coming                        # its clip is here, and is not this recording's


def test_the_read_me_names_each_sound_the_one_on_and_why_one_is_not_there(tmp_path):
    from autocue.server import WebServer
    server = WebServer(takes_dir=str(tmp_path / "takes"), media_dir=str(tmp_path / "takes"))
    root = tmp_path / "2026-12-22 2021 Freestyle"
    note = cli.places(root)["session"] / cli.SOUNDS
    note.parent.mkdir(parents=True)
    note.write_text(json.dumps({"run_01.wav": {"raw": "F - Sound 1 Original.wav", "clean": "F - Sound 2 Cleaned.wav"}}), encoding="utf-8")
    job = {"stamp": "2026-12-22_20-21-00", "facts": {"edit_sound": "clean"},
           "stages": {"enhance": {"state": "failed", "message": "Not used. Auphonic put 6 s in front of it"}}}
    said = server._sounds_said(job, root)
    assert [line for line in said.splitlines() if "SWITCHED ON" in line] == [line for line in said.splitlines() if "Sound 2 Cleaned: " in line]
    assert "F - Sound 1 Original.wav" in said and "Sound 3 Enhanced: NOT HERE. Not used. Auphonic put 6 s in front of it." in said
    job["stages"] = {}
    assert "Sound 3 Enhanced: NOT HERE. it is only made when you press Enhance." in server._sounds_said(job, root)
