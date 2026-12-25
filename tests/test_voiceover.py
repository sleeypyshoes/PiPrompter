"""
The edit of a recording made in audio mode (no footage to sync): a session
folder with the raw and clean runs, an Audition XML (the Cutdown, clean over
raw), a Takes XML with a marker on each take, the finished voiceover as a WAV
(clean and raw), the subtitles and the cut list. Before this, audio mode's
edit stage skipped ("No footage to sync yet") and the upload then failed
("Make the edit first").
"""

import re
from pathlib import Path

import numpy as np
import pytest

from autocue import voiceover
from autocue.wavs import read_wav, wav_header, wav_info

RATE = 48000


def write_wav(path: Path, sound: np.ndarray, bits: int = 32, rate: int = RATE) -> Path:
    """A WAV of float (32) or 24-bit whole numbers, as the masters and the clean files are."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as f:
        f.write(wav_header(rate, len(sound), 1, bits))
        if bits == 32:
            f.write(sound.astype("<f4").tobytes())
        else:
            whole = np.round(np.clip(sound, -1, 1 - 1 / 8388608) * 8388607).astype("<i4")
            f.write(whole.view(np.uint8).reshape(-1, 4)[:, :3].tobytes())
    return path


def ramp(seconds: float, rate: int = RATE, scale: float = 0.5) -> np.ndarray:
    """A run whose every sample says where it is: easy to check a cut landed where it should."""
    n = round(seconds * rate)
    return (np.arange(n, dtype=np.float64) / n * scale).astype(np.float32)


def run(tmp: Path, name: str, seconds: float, cleaned: bool = True, rate: int = RATE) -> dict:
    raw = write_wav(tmp / "takes" / "audio_x" / f"{name}.wav", ramp(seconds, rate), 32, rate)
    clean = write_wav(raw.with_name("clean_" + raw.name), ramp(seconds, rate, 0.25), 24, rate) if cleaned else None
    return {"path": raw, "clean": clean, "seconds": seconds, "rate": rate, "bits": 32, "tc": 20 * 3600,
            "takes": [{"label": "L1 T1", "at": 0.5}, {"label": "L1 T2 good", "at": 2.0}]}


@pytest.fixture
def made(tmp_path):
    runs = {"run_01.wav": run(tmp_path, "run_01", 4.0), "run_02.wav": run(tmp_path, "run_02", 3.0)}
    cuts = [{"run": "run_01.wav", "name": "Line 1 take 2", "start": 2.0, "seconds": 1.0},
            {"run": "run_02.wav", "name": "Line 2 take 1", "start": 0.4, "seconds": 0.8}]
    root = tmp_path / "sessions" / "2026-12-13 2016 My VO"
    said = []
    out = voiceover.make(root, "My VO", 25, cuts, runs, {"My VO.srt": "1\n", "My VO - cut list.csv": "a,b\n"},
                         [], say=said.append)
    return root, out, runs, cuts


class TestTheSessionFolder:
    def test_it_has_the_raw_and_clean_runs_the_xml_the_voiceovers_and_the_texts(self, made):
        root, out, *_ = made
        names = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}
        assert {"Audio/My VO - Sound 1 Original, part 1.wav", "Audio/My VO - Sound 1 Original, part 2.wav",
                "Audio/My VO - Sound 2 Cleaned, part 1.wav", "Audio/My VO - Sound 2 Cleaned, part 2.wav", "XML/My VO - Audition.xml", "XML/My VO - Takes.xml",
                "My VO - Voiceover 1 Original.wav", "My VO - Voiceover 2 Cleaned.wav", "My VO.srt", "My VO - cut list.csv",
                "READ ME FIRST.txt"} <= names
        assert out == {"seconds": 1.8, "pieces": 2, "runs": 2, "unclean": 0, "enhanced": 0, "versions": ["raw", "clean"]}
        assert not any(n.endswith(".part") for n in names)

    def test_the_raw_is_copied_untouched(self, made):
        root, _out, runs, _cuts = made
        assert (root / "Audio" / "My VO - Sound 1 Original, part 1.wav").read_bytes() == runs["run_01.wav"]["path"].read_bytes()

    def test_the_read_me_says_how_to_open_it_in_audition(self, made):
        text = (made[0] / "READ ME FIRST.txt").read_text(encoding="utf-8")
        assert '"My VO - Audition.xml"' in text and "Sound 2 Cleaned: " in text and "—" not in text
        assert "Not cleaned" not in text


class TestTheVoiceover:
    def test_it_is_the_cuts_end_to_end_at_24_bits(self, made):
        root, *_ = made
        rate, seconds = wav_info(root / "My VO - Voiceover 2 Cleaned.wav")
        assert rate == RATE and seconds == pytest.approx(1.8, abs=1e-6)
        head = (root / "My VO - Voiceover 2 Cleaned.wav").read_bytes()[:44]
        assert head[34:36] == (24).to_bytes(2, "little")

    def test_each_piece_is_its_own_stretch_of_the_clean_run(self, made):
        root, *_ = made
        _rate, sound = read_wav(root / "My VO - Voiceover 2 Cleaned.wav")
        # The middle of the first piece: 2.5 s into the 4 s clean run (a ramp to 0.25)
        assert sound[RATE // 2] == pytest.approx(2.5 / 4 * 0.25, abs=1e-4)
        # The middle of the second: 0.8 s into the 3 s clean run
        assert sound[RATE + int(0.4 * RATE)] == pytest.approx(0.8 / 3 * 0.25, abs=1e-4)

    def test_the_raw_one_is_from_the_raw_runs(self, made):
        root, *_ = made
        _rate, sound = read_wav(root / "My VO - Voiceover 1 Original.wav")
        assert sound[RATE // 2] == pytest.approx(2.5 / 4 * 0.5, abs=1e-4)

    def test_each_cut_fades_so_it_does_not_click(self, made):
        root, *_ = made
        _rate, sound = read_wav(root / "My VO - Voiceover 2 Cleaned.wav")
        assert sound[0] == 0.0 and abs(sound[RATE - 1]) < 1e-3 and abs(sound[RATE]) < 1e-3
        assert abs(sound[480]) > 0.1        # 10 ms in, at full level

    def test_a_run_at_another_rate_is_brought_to_the_first_ones(self, tmp_path):
        runs = {"a.wav": run(tmp_path, "a", 2.0), "b.wav": run(tmp_path, "b", 2.0, rate=44100)}
        cuts = [{"run": "a.wav", "name": "1", "start": 0, "seconds": 0.5},
                {"run": "b.wav", "name": "2", "start": 1.0, "seconds": 0.5}]
        target = tmp_path / "out.wav"
        assert voiceover.render(cuts, runs, target, "clean") == pytest.approx(1.0)
        rate, sound = read_wav(target)
        assert rate == RATE and len(sound) == RATE
        assert sound[RATE // 2 + RATE // 4] == pytest.approx(1.25 / 2 * 0.25, abs=1e-3)


class TestAudition:
    def test_the_cutdown_has_the_original_over_the_cleaned_and_the_cleaned_is_on(self, made):
        xml = (made[0] / "XML" / "My VO - Audition.xml").read_text(encoding="utf-8")
        tracks = re.findall(r"<track><enabled>(TRUE|FALSE)</enabled>.*?</track>", xml)
        assert tracks == ["FALSE", "TRUE"]
        raw, clean = re.findall(r"<track><enabled>.*?</track>", xml)[:2]
        assert "Sound 2 Cleaned, part 1.wav" in clean and "Cleaned" not in raw and "Sound 1 Original, part 1.wav" in raw and "Original" not in clean

    def test_both_tracks_cut_at_the_same_frames_into_the_whole_runs(self, made):
        xml = (made[0] / "XML" / "My VO - Audition.xml").read_text(encoding="utf-8")
        cuts = re.findall(r"<start>(\d+)</start><end>(\d+)</end><in>(\d+)</in><out>(\d+)</out>", xml)
        # Raw then clean, each: line 1 is 2 s to 3 s into run 1, line 2 0.4 s to 1.2 s into run 2
        assert cuts == [("0", "25", "50", "75"), ("25", "45", "10", "30")] * 2
        assert "<duration>100</duration>" in xml        # the whole run is there to pull an end out

    def test_the_takes_timeline_has_every_run_whole_with_a_marker_on_each_take(self, made):
        xml = (made[0] / "XML" / "My VO - Takes.xml").read_text(encoding="utf-8")
        marks = re.findall(r"<marker><name>([^<]+)</name><comment></comment><in>(\d+)</in>", xml)
        # Run 2 starts after run 1 (100 frames) and a second's gap (25)
        assert marks == [("L1 T1", "12"), ("L1 T2 good", "50"), ("L1 T1", "137"), ("L1 T2 good", "175")]

    def test_files_are_named_bare_with_their_time_of_day(self, made):
        xml = (made[0] / "XML" / "My VO - Audition.xml").read_text(encoding="utf-8")
        assert "<pathurl>My VO - Sound 2 Cleaned, part 1.wav</pathurl>" in xml and "<string>20:00:00:00</string>" in xml


class TestARunNotCleaned:
    def test_the_raw_stands_in_and_the_read_me_says_so(self, tmp_path):
        runs = {"run_01.wav": run(tmp_path, "run_01", 2.0, cleaned=False)}
        cuts = [{"run": "run_01.wav", "name": "Line 1 take 1", "start": 0.0, "seconds": 1.0}]
        root = tmp_path / "s"
        out = voiceover.make(root, "VO", 25, cuts, runs, {}, [], say=lambda line: None)
        assert out["unclean"] == 1
        assert [p.name for p in (root / "Audio").rglob("*")] == ["VO - Sound 1 Original.wav"]
        xml = (root / "XML" / "VO - Audition.xml").read_text(encoding="utf-8")
        assert "Cleaned" not in xml and xml.count("<name>Sound 1 Original - Line 1 take 1</name>") == 2
        _rate, sound = read_wav(root / "VO - Voiceover 2 Cleaned.wav")
        assert sound[RATE // 2] == pytest.approx(0.5 / 2 * 0.5, abs=1e-4)      # the raw level
        assert "Not cleaned" in (root / "READ ME FIRST.txt").read_text(encoding="utf-8")


class TestThePlan:
    """What the recording gives voiceover.make: each piece as a cut into its run, on a frame."""

    def test_cuts_and_runs_and_take_markers(self, tmp_path, monkeypatch):
        from autocue.linecheck import LineCheck
        async def notify(message):
            pass
        check = LineCheck(tmp_path, notify)
        master = write_wav(tmp_path / "audio_x" / "run_01_2016.wav", ramp(10.0))
        write_wav(master.with_name("clean_" + master.name), ramp(10.0, scale=0.25), 24)
        take = {"id": 3, "sentence": 2, "take": 1, "masterAt": 4.0, "audioLead": 0.3}
        other = {"id": 2, "sentence": 2, "take": 0, "masterAt": 1.0, "audioLead": 0.2, "falseStart": True}
        lost = {"id": 4, "sentence": 3, "take": 1}
        check.results = [take, other, lost]
        info = {"path": master, "seconds": 10.0, "rate": RATE, "bits": 32, "started": 1765656960.0}
        monkeypatch.setattr(check, "_master_of", lambda t: info if "masterAt" in t else None)
        monkeypatch.setattr(check, "_edit_pieces", lambda: [(take, 0.12, 1.52, [0]), (lost, 0.0, 1.0, [0])])
        cuts, runs, missing = check.voiceover_plan()
        assert missing == 1
        assert cuts == [{"run": master.name, "name": "Line 2 take 1", "start": 4.12, "seconds": pytest.approx(1.4)}]
        got = runs[master.name]
        assert got["clean"] == master.with_name("clean_" + master.name) and got["rate"] == RATE
        assert got["takes"] == [{"label": "L2 T0 false start", "at": pytest.approx(1.2)},
                                {"label": "L2 T1", "at": pytest.approx(4.3)}]


class TestTheEditStageInAudioMode:
    @pytest.fixture
    def server(self, tmp_path, monkeypatch):
        import autocue.server as srv
        monkeypatch.setattr(srv, "load_config", lambda: {})
        monkeypatch.setattr(srv, "save_config", lambda c: True)
        server = srv.WebServer(takes_dir=str(tmp_path / "takes"), media_dir=str(tmp_path / "ssd"))

        async def quiet(message):
            pass
        server.broadcast = quiet
        return server

    async def test_it_makes_the_voiceover_folder_and_tells_the_upload_where(self, server, tmp_path, monkeypatch):
        A = "2026-12-13_20-16-11"
        runs = {"run_01.wav": run(tmp_path, "run_01", 4.0)}
        cuts = [{"run": "run_01.wav", "name": "Line 1 take 1", "start": 1.0, "seconds": 2.0}]
        monkeypatch.setattr(server, "sound_only", lambda stamp: True)
        monkeypatch.setattr(type(server.line_check), "stamp", property(lambda self: A))
        server.line_check.results = [{"id": 1}]
        monkeypatch.setattr(server.line_check, "voiceover_plan", lambda: (cuts, runs, 0))
        monkeypatch.setattr(server.line_check, "cutlist_rows", lambda: [["Line", "Take"], [1, 1]])
        monkeypatch.setattr(server.line_check, "edit_subtitles", lambda: "1\n00:00:00,000 --> 00:00:01,000\nHello\n")
        job = {"stamp": A, "name": "My VO", "facts": {},
               "stages": {"conform": {"state": "running", "asked": True, "progress": None, "message": ""}}}
        said = await server._conform_work(job, server.pipeline)
        root = Path(job["facts"]["session"])
        assert said == "1 lines, 0.0 min"
        assert root == tmp_path / "ssd" / "sessions" / "2026-12-13 2016 My VO"
        assert (root / "My VO - Voiceover 2 Cleaned.wav").is_file() and (root / "XML" / "My VO - Audition.xml").is_file()

    async def test_the_upload_then_finds_the_edit(self, server, tmp_path, monkeypatch):
        """It stopped at "Make the edit first" before: with the folder made, it gets past that."""
        job = {"stamp": "x", "name": "My VO", "stages": {}, "facts": {"session": str(tmp_path)}}
        d = server.delivery
        monkeypatch.setattr(d, "_command", lambda: ["rclone"])
        monkeypatch.setattr(d, "signed_in", lambda: True)
        d.settings["destination"] = "drive"

        async def offline():
            raise RuntimeError("got past the edit")
        monkeypatch.setattr(d, "online", offline)
        with pytest.raises(RuntimeError, match="got past the edit"):
            await d.work(job, server.pipeline)

    async def test_video_mode_still_wants_footage(self, server, monkeypatch):
        from autocue.pipeline import Skip
        monkeypatch.setattr(server, "sound_only", lambda stamp: False)
        with pytest.raises(Skip, match="No footage"):
            await server._conform_work({"stamp": "2026-12-13_20-16-11", "stages": {}, "facts": {}}, server.pipeline)


class TestTheAuditionLauncher:
    """Like Premiere's: double-clicked, it points the session at the sound where it now lies and opens it in Audition."""

    def test_it_is_in_the_folder_as_a_windows_batch_file(self, made):
        raw = (made[0] / "Open in Audition (Windows).bat").read_bytes()
        assert raw.startswith(b"@echo off\r\n") and b"#POWERSHELL#" in raw and raw.count(b"\n") == raw.count(b"\r\n")
        text = raw.decode("ascii")
        assert "setting up this folder for Audition" in text and "'* - Audition.xml'" in text
        assert "Open in Audition (Windows).bat" in (made[0] / "READ ME FIRST.txt").read_text(encoding="utf-8")

    def test_premieres_is_as_it_was(self):
        from autocue.conform.launcher import PREMIERE_BAT
        assert "setting up this folder for Premiere Pro" in PREMIERE_BAT and "@APP@" not in PREMIERE_BAT
        assert "Audition" not in PREMIERE_BAT and "'* - Premiere.xml'" in PREMIERE_BAT

    @pytest.mark.skipif(not __import__("sys").platform.startswith("win"), reason="the launcher is for Windows")
    def test_run_for_real_it_points_both_timelines_and_opens_the_newest_audition(self, made, tmp_path_factory, monkeypatch):
        import shutil
        import subprocess
        from urllib.parse import unquote
        root = made[0]
        moved = tmp_path_factory.mktemp("down loads & more") / "My VO (1)"
        shutil.copytree(root, moved)
        programs = tmp_path_factory.mktemp("programs")
        for year in ("2026", "2027"):
            exe = programs / "Adobe" / f"Adobe Audition {year}" / "Adobe Audition.exe"
            exe.parent.mkdir(parents=True)
            exe.write_bytes(b"")
        script = (moved / "Open in Audition (Windows).bat").read_text(encoding="ascii").split("#POWERSHELL#")[-1]
        # Nothing opened on the desktop of whoever runs the tests: what would be opened is said instead
        script = ("function Start-Process { param($FilePath, $ArgumentList) Write-Host ('START ' + $FilePath + ' ' + $ArgumentList) }"
                  + chr(10) + script)
        (moved / "run.ps1").write_text(script, encoding="utf-8")
        monkeypatch.setenv("AUTOCUE_SELF", str(moved / "Open in Audition (Windows).bat"))
        monkeypatch.setenv("AUTOCUE_PROGRAMS", str(programs))
        done = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(moved / "run.ps1")],
                              capture_output=True, text=True, timeout=120)
        assert done.returncode == 0, done.stderr
        assert "Timelines pointed at them: 2." in done.stdout and "NOT FOUND" not in done.stdout
        assert f"START {programs / 'Adobe' / 'Adobe Audition 2027' / 'Adobe Audition.exe'}" in done.stdout
        assert '"' + str(moved / "XML" / "My VO - Audition.xml") + '"' in done.stdout
        for name in ("My VO - Audition.xml", "My VO - Takes.xml"):
            urls = re.findall(r"<pathurl>([^<]+)</pathurl>", (moved / "XML" / name).read_text(encoding="utf-8"))
            there = [Path(unquote(u.replace("&amp;", "&")[len("file://localhost/"):])) for u in urls]
            assert there and all(p.is_file() and moved in p.parents for p in there)
            assert {p.name for p in there} == {f"My VO - Sound {n}, part {i}.wav" for n in ("1 Original", "2 Cleaned") for i in (1, 2)}


class TestNewTakesAfterTheEdit:
    """A line added to a voiceover already edited and uploaded: the edit and the upload are done again."""

    A = "2026-12-13_20-16-11"

    @pytest.fixture
    def server(self, tmp_path, monkeypatch):
        import autocue.server as srv
        monkeypatch.setattr(srv, "load_config", lambda: {})
        monkeypatch.setattr(srv, "save_config", lambda c: True)
        server = srv.WebServer(takes_dir=str(tmp_path / "takes"), media_dir=str(tmp_path / "ssd"))

        async def quiet(message=None):
            pass
        server.broadcast = quiet
        monkeypatch.setattr(server, "_jobs_changed", quiet)
        monkeypatch.setattr(server.pipeline, "sync", lambda recordings: None)
        monkeypatch.setattr(type(server.line_check), "stamp", property(lambda s: self.A))
        monkeypatch.setattr(server, "sound_only", lambda stamp: True)
        for stage in ("clean", "conform", "deliver"):
            server.pipeline.workers.setdefault(stage, lambda job, q: None)
        done = {"state": "done", "asked": False, "progress": 1.0, "message": ""}
        server.pipeline.jobs[self.A] = {"stamp": self.A, "name": "VO", "facts": {}, "stages": {
            "clean": dict(done), "ingest": {"state": "skipped", "asked": False, "progress": None, "message": ""},
            "conform": dict(done), "deliver": dict(done)}}
        return server

    def stages(self, server):
        return {n: (s["state"], s["asked"]) for n, s in server.pipeline.jobs[self.A]["stages"].items()}

    async def test_with_upload_by_itself_the_run_is_cleaned_edited_and_sent_again(self, server):
        server.pipeline.auto.discard("conform")         # "Make the edit by itself" off, as on the user's screen
        server.pipeline.auto.add("deliver")
        server.delivery.settings["destination"] = "drive"
        server.cleaning.settings["auto"] = True
        server._master_kept()
        assert self.stages(server) == {"clean": ("waiting", True), "enhance": ("waiting", False), "ingest": ("skipped", False),
                                       "conform": ("waiting", True), "sync": ("waiting", True), "deliver": ("waiting", True)}
        # The queue takes them in that order: the new run is cleaned before the edit is made
        assert server.pipeline._next()[1] == "clean"

    async def test_with_only_the_edit_by_itself_it_is_edited_and_not_sent(self, server):
        server.pipeline.auto.add("conform")
        server.pipeline.auto.discard("deliver")
        server._master_kept()
        got = self.stages(server)
        assert got["conform"] == ("waiting", True) and got["deliver"] == ("waiting", False)
        assert server.pipeline.jobs[self.A]["stages"]["deliver"]["message"] == "New reads since the upload"

    async def test_with_neither_it_says_so_and_continue_does_both(self, server):
        server.pipeline.auto.discard("conform")
        server.pipeline.auto.discard("deliver")
        server.cleaning.settings["auto"] = False
        server._master_kept()
        job = server.pipeline.jobs[self.A]["stages"]
        assert job["conform"]["message"] == "New reads since the edit" and not job["conform"]["asked"]
        # Continue asks for the upload: the edit is no longer "done", so it is made again first
        assert server.pipeline.ask(self.A, "deliver") == ""
        assert self.stages(server)["conform"] == ("waiting", True)

    async def test_before_any_edit_nothing_changes(self, server):
        server.pipeline.jobs[self.A]["stages"]["conform"].update(state="waiting", asked=False)
        server.pipeline.jobs[self.A]["stages"]["deliver"].update(state="waiting", asked=False)
        server.pipeline.auto.add("deliver")
        assert server._edit_out_of_date(self.A) is False
        assert self.stages(server)["deliver"] == ("waiting", False)

    async def test_video_mode_is_left_alone(self, server, monkeypatch):
        monkeypatch.setattr(server, "sound_only", lambda stamp: False)
        assert server._edit_out_of_date(self.A) is False
        assert self.stages(server)["conform"] == ("done", False)


# ------------------------------------------- three versions (HANDOVER-sound.md, Part H)

def enhanced_run(tmp: Path, name: str, seconds: float, enhanced: bool = True) -> dict:
    r = run(tmp, name, seconds)
    if enhanced:
        r["enhanced"] = write_wav(r["path"].with_name("enhanced_" + r["path"].name), ramp(seconds, RATE, 0.125), 24)
    r["breaths"], r["breaths_how"] = [[1.0, 1.3]], "reduced 10 dB"
    return r


def three(tmp_path, versions="all", second_enhanced=True):
    runs = {"run_01.wav": enhanced_run(tmp_path, "run_01", 4.0), "run_02.wav": enhanced_run(tmp_path, "run_02", 3.0, second_enhanced)}
    cuts = [{"run": "run_01.wav", "name": "Line 1 take 2", "start": 2.0, "seconds": 1.0},
            {"run": "run_02.wav", "name": "Line 2 take 1", "start": 0.4, "seconds": 0.8}]
    root = tmp_path / "s"
    out = voiceover.make(root, "VO", 25, cuts, runs, {}, [], say=lambda line: None, versions=versions)
    return root, out


def names_in(root):
    return {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}


def tracks(xml: str) -> list[tuple[bool, list[str]]]:
    """Each audio track: whether it is on, and the files its items use."""
    out = []
    for body in re.findall(r"<track><enabled>(TRUE|FALSE)</enabled><locked>FALSE</locked>(.*?)</track>", xml, re.S):
        out.append((body[0] == "TRUE", re.findall(r"<pathurl>([^<]+)</pathurl>|<file id=\"(file-\d+)\"/>", body[1])))
    return out


class TestThreeVersions:
    def test_raw_clean_and_enhanced_all_go_in_out_of_the_box(self, tmp_path):
        root, out = three(tmp_path)
        names = names_in(root)
        assert {n for n in names if n.endswith(".wav")} == {
            *(f"Audio/VO - Sound {n}, part {i}.wav" for n in ("1 Original", "2 Cleaned", "3 Enhanced") for i in (1, 2)),
            *(f"VO - Voiceover {n}.wav" for n in ("1 Original", "2 Cleaned", "3 Enhanced"))}
        assert out["versions"] == ["raw", "clean", "enhanced"] and out["enhanced"] == 2

    def test_the_three_are_in_their_numbers_order_with_the_cleaned_on(self, tmp_path):
        root, _ = three(tmp_path)
        xml = (root / "XML" / "VO - Audition.xml").read_text()
        on = re.findall(r"<track><enabled>(TRUE|FALSE)</enabled>", xml)
        assert on == ["FALSE", "TRUE", "FALSE"]
        first = tuple(xml.index(f"Sound {n}, part 1.wav") for n in ("1 Original", "2 Cleaned", "3 Enhanced"))
        assert first == tuple(sorted(first))
        # All cut at the same frames
        ins = re.findall(r"<start>(\d+)</start><end>(\d+)</end><in>(\d+)</in><out>(\d+)</out>", xml)
        assert ins[:2] == ins[2:4] == ins[4:6]

    def test_there_is_a_voiceover_from_each(self, tmp_path):
        root, _ = three(tmp_path)
        _, best = read_wav(root / "VO - Voiceover 3 Enhanced.wav")
        _, clean = read_wav(root / "VO - Voiceover 2 Cleaned.wav")
        _, raw = read_wav(root / "VO - Voiceover 1 Original.wav")
        mid = len(best) // 4         # inside the first piece, away from its fades
        assert best[mid] == pytest.approx(clean[mid] / 2, abs=1e-4) == pytest.approx(raw[mid] / 4, abs=1e-4)

    def test_a_run_not_enhanced_has_its_clean_sound_standing_in(self, tmp_path):
        root, out = three(tmp_path, second_enhanced=False)
        assert out["enhanced"] == 1
        assert len([p for p in (root / "Audio").rglob("*.wav")]) == 5 and not (root / "Audio" / "VO - Sound 3 Enhanced, part 2.wav").exists()       # pointed at, not copied again
        assert (root / "XML" / "VO - Audition.xml").read_text().count("<name>Sound 2 Cleaned - Line 2 take 1</name>") == 2      # and the clip says so
        assert "Not enhanced" in (root / "READ ME FIRST.txt").read_text()

    def test_clean_and_enhanced_only(self, tmp_path):
        root, out = three(tmp_path, versions="processed")
        names = names_in(root)
        assert not any("Original" in n for n in names)
        assert out["versions"] == ["clean", "enhanced"]
        assert "Original" not in (root / "XML" / "VO - Audition.xml").read_text()

    def test_raw_only(self, tmp_path):
        root, out = three(tmp_path, versions="raw")
        names = names_in(root)
        assert out["versions"] == ["raw"]
        assert not any("Cleaned" in n or "Enhanced" in n for n in names)
        _, best = read_wav(root / "VO - Voiceover 1 Original.wav")
        assert best[len(best) // 4] > 0.2          # the raw ramp (0.5 at the end), not the clean one

    def test_without_any_enhanced_it_is_as_before(self, tmp_path):
        runs = {"run_01.wav": run(tmp_path, "run_01", 4.0)}
        root = tmp_path / "s"
        out = voiceover.make(root, "VO", 25, [{"run": "run_01.wav", "name": "1", "start": 0, "seconds": 1}], runs, {}, [],
                             say=lambda line: None)
        assert out["versions"] == ["raw", "clean"] and not any("Enhanced" in n for n in names_in(root))

    def test_made_again_the_old_names_and_the_versions_left_out_now_are_gone(self, tmp_path):
        root = tmp_path / "s"
        old = ["Audio/Raw/run_01.wav", "Audio/Clean/clean_run_01.wav", "Audio/Enhanced/enhanced_run_02.wav", "Audio/Enhanced/clean_run_02.wav",
               "VO - Voiceover.wav", "VO - Voiceover clean.wav", "VO - Voiceover raw.wav", "VO - Sound 9 mine.wav", "Audio/my music.wav"]
        for name in old:
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_bytes(b"x")
        three(tmp_path)
        sounds = {n for n in names_in(root) if n.endswith(".wav")}
        assert sounds & set(old) == {"VO - Sound 9 mine.wav", "Audio/my music.wav"} and len(sounds) == 2 + 6 + 3      # the user's own stay
        assert not any((root / "Audio" / folder).exists() for folder in ("Raw", "Clean", "Enhanced"))
        three(tmp_path, versions="raw")
        assert not any("Cleaned" in n or "Enhanced" in n for n in names_in(root))

    def test_the_read_me_names_the_tracks(self, tmp_path):
        root, _ = three(tmp_path)
        text = (root / "READ ME FIRST.txt").read_text()
        assert "Track 1  Sound 1 Original (switched off)" in text and "Track 2  Sound 2 Cleaned\n" in text
        assert "Track 3  Sound 3 Enhanced (switched off)" in text and "Sound 3 Enhanced: the same, cleaned online" in text and "—" not in text


class TestBreathMarkers:
    def test_each_breath_is_marked_on_the_takes_timeline(self, tmp_path):
        root, _ = three(tmp_path)
        xml = (root / "XML" / "VO - Takes.xml").read_text()
        marks = re.findall(r"<marker><name>([^<]+)</name><comment></comment><in>(\d+)</in>", xml)
        breaths = [(n, int(at)) for n, at in marks if n.startswith("breath")]
        assert breaths[0] == ("breath, reduced 10 dB", 25)        # 1.0 s into the first run
        assert len(breaths) == 2
        assert [int(at) for _, at in marks] == sorted(int(at) for _, at in marks)

    def test_where_the_breaths_are_comes_from_the_clean_files_note(self, tmp_path):
        import json

        from autocue.cleaning import breaths_of, note_path
        master = write_wav(tmp_path / "run_01.wav", ramp(2.0))
        assert breaths_of(master) == ([], "")
        note_path(master).write_text(json.dumps({"report": {"breaths": {"at": [[1.0, 1.25]], "how": "reduce", "db": 10, "treated": 1}}}))
        assert breaths_of(master) == ([[1.0, 1.25]], "reduced 10 dB")
        note_path(master).write_text(json.dumps({"report": {"breaths": {"at": [[1.0, 1.25]], "how": "replace", "treated": 1}}}))
        assert breaths_of(master)[1] == "replaced with the room"
        note_path(master).write_text(json.dumps({"report": {"breaths": {"at": [[1.0, 1.25]], "how": "leave", "treated": 0}}}))
        assert breaths_of(master)[1] == "left as it is"


class TestVersionsToSend:
    def test_a_delivery_setting_all_out_of_the_box(self, tmp_path):
        from autocue.deliver import Delivery
        from autocue.pipeline import Pipeline
        d = Delivery(Pipeline(tmp_path), lambda stamp: tmp_path, None, tmp_path / "rc.conf", tmp_path / "client", rclone=["rclone"])
        assert d.settings["versions"] == "all"
        d.configure({"versions": "raw"})
        assert d.settings["versions"] == "raw" and d.state()["versions"] == "raw"
        d.configure({"versions": "everything"})
        assert d.settings["versions"] == "all"

    def test_on_both_screens(self):
        root = Path(__file__).parents[1] / "src" / "autocue" / "static"
        remote, prompter = (root / "remote.html").read_text(encoding="utf-8"), (root / "index.html").read_text(encoding="utf-8")
        assert 'id="dl-versions"' in remote and "deliveryPost('/delivery', { versions: e.target.value })" in remote
        assert "mxPick('dl-versions'" in prompter and "'dl-versions': v => ['delivery', '/delivery', { versions: v }]" in prompter
        for page in (remote, prompter):
            assert "Clean and enhanced only" in page and "Raw only" in page
