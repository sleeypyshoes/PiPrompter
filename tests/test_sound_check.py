"""
Room tone and the sound check (HANDOVER-sound.md, Part C): five seconds
of the room, then a line read; measured, cleaned, heard raw and clean
(and enhanced when asked); warnings in plain words; the room tone kept
and copied into the next recordings; a read takes over from a check.
"""

import asyncio
import json
import re
import time
from pathlib import Path

import numpy as np
import pytest

from autocue import soundcheck
from autocue.soundcheck import SoundCheck, copy_room, levels, room_note, warnings
from autocue.wavs import read_wav, wav_header

RATE = 48000
STATIC = Path(__file__).parents[1] / "src" / "autocue" / "static"


def write(path: Path, x: np.ndarray, rate: int = RATE) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(wav_header(rate, len(x)) + x.astype("<f4").tobytes())
    return path


def room(seconds=5.3, level=0.001):
    return (np.random.default_rng(1).normal(0, level, int(seconds * RATE))).astype(np.float32)


def speech(seconds=3.0, level=0.2):
    t = np.arange(int(seconds * RATE)) / RATE
    on = (np.sin(2 * np.pi * 2 * t) > 0).astype(np.float32)       # words and gaps
    return (level * np.sin(2 * np.pi * 220 * t) * on + room(seconds)).astype(np.float32)


class FakeTape:
    def __init__(self, path):
        self.path = path


class FakeMic:
    """Stands in for the main loop: writes what the check asks for the moment it asks."""

    def __init__(self, check: SoundCheck, sounds: dict[str, np.ndarray]):
        self.check, self.sounds, self.tape = check, sounds, None

    async def run(self):
        while True:
            want = self.check.want_path()
            if self.tape is not None and (want is None or self.tape.path != want):
                self.check.ended(self.tape)
                self.tape = None
            if want is not None and self.tape is None:
                write(want, self.sounds[want.name])
                self.tape = FakeTape(want)
                self.check.started(self.tape)
            await asyncio.sleep(0.01)


async def fake_clean(src, dst, settings):
    _, x = read_wav(src)
    write(dst, x * 0.5)
    return {"engine": "deepfilter"}


def made(tmp_path, changed=None):
    told = []

    async def tell():
        told.append(check.state())
    check = SoundCheck(tmp_path / "soundcheck", tmp_path / "roomtone.wav", changed or tell)
    check.clean_fn = fake_clean
    check.settings_fn = lambda: {"preset": "voiceover"}
    return check, told


async def until(test, seconds=5.0):
    end = time.monotonic() + seconds
    while not test():
        assert time.monotonic() < end, "timed out"
        await asyncio.sleep(0.02)


class TestLevels:
    def test_speech_room_and_peaks_are_measured(self, tmp_path):
        """The loud tenths are the speech, the quiet ones the noise, and the peak is the highest sample."""
        found = levels(write(tmp_path / "a.wav", speech()))
        assert -20 < found["speech"] < -15 and found["floor"] < -50 and -15 < found["peak"] < -13

    def test_silence_and_nothing(self, tmp_path):
        """A silent file says so; an empty one has no numbers."""
        assert levels(write(tmp_path / "z.wav", np.zeros(RATE, np.float32)))["speech"] is None
        assert levels(write(tmp_path / "e.wav", np.zeros(0, np.float32)))["seconds"] == 0.0


class TestWarnings:
    def test_all_well_says_nothing(self):
        """Good level, quiet room, no tones: no warnings."""
        assert warnings({"average": -70}, {"speech": -16, "peak": -8}, []) == []

    def test_too_quiet_says_how_much_to_turn_up(self):
        """Speech under -24 dB: turn it up to about -18."""
        assert warnings({"average": -80}, {"speech": -30, "peak": -20}, []) == ["Turn the mic up about 12 dB"]

    def test_too_loud(self):
        """Peaks over -3 dB."""
        assert "Too loud: turn the mic down" in warnings({"average": -70}, {"speech": -10, "peak": -1}, [])

    def test_noisy_room_and_tones(self):
        """Less than 30 dB between speech and the room, and any steady tone found."""
        said = warnings({"average": -40}, {"speech": -16, "peak": -8}, [428.6, 50.0])
        assert "The room is noisy. Is something running near the mic?" in said
        assert "A hum or fan at 429 Hz" in said and "A hum or fan at 50 Hz" in said

    def test_without_a_room_tone_the_lines_own_quiet_is_used(self):
        """No room tone: the quiet tenths of the line stand for the room."""
        assert warnings(None, {"speech": -16, "peak": -8, "floor": -30}, []) == ["The room is noisy. Is something running near the mic?"]

    def test_nobody_spoke(self):
        """The line no louder than the room (seen on the Pi at 4 am): one plain warning, not turn up 54 dB."""
        said = warnings({"average": -72.2}, {"speech": -72.0, "peak": -60, "floor": -72.9}, [60.7, 424.8])
        assert said == ["No speech was heard. Is the mic on, and was the line read?"]
        assert warnings({"average": -70}, {"speech": None, "peak": None}, []) == said

    def test_no_em_dashes(self):
        """House style: no em dashes in what the reader is told."""
        assert "\u2014" not in " ".join(warnings({"average": -40}, {"speech": -40, "peak": 0}, [100.0]))


class TestTheCheck:
    def test_room_then_line_then_cleaned(self, tmp_path):
        """Start records the room, then the line until Done, then measures and cleans it."""
        async def go():
            check, told = made(tmp_path)
            mic = asyncio.create_task(FakeMic(check, {"room.wav": room(), "line.wav": speech()}).run())
            await check.begin("Hello there")
            assert check.phase == "room" and check.want_path().name == "room.wav"
            await until(lambda: check._tape is not None)
            await check.next()
            assert check.phase == "line" and check.want_path().name == "line.wav"
            await until(lambda: check._tape is not None)
            await check.next()
            await until(lambda: check.phase in ("done", "failed"))
            mic.cancel()
            return check, told
        check, told = asyncio.run(go())
        state = check.state()
        assert state["phase"] == "done", state["problem"]
        assert state["have"] == {"raw": True, "clean": True, "enhanced": False}
        assert state["line"] == "Hello there"
        assert state["result"]["warnings"] == [] and state["result"]["clean"]["engine"] == "deepfilter"
        assert {"room", "line", "cleaning", "done"} <= {t["phase"] for t in told}
        # The room tone is kept, less its first moment
        assert (tmp_path / "roomtone.wav").is_file() and 4.9 < levels(tmp_path / "roomtone.wav")["seconds"] < 5.1
        assert room_note(tmp_path / "roomtone.wav")["fresh"]

    def test_room_tone_only(self, tmp_path):
        """Room tone only: five seconds kept, no line asked for."""
        async def go():
            check, _ = made(tmp_path)
            mic = asyncio.create_task(FakeMic(check, {"room.wav": room()}).run())
            await check.begin(only_room=True)
            await until(lambda: check._tape is not None)
            await check.next()
            mic.cancel()
            return check
        check = asyncio.run(go())
        assert check.phase == "done" and check.want_path() is None
        assert (tmp_path / "roomtone.wav").is_file() and not check.file("raw").exists()

    def test_the_room_ends_by_itself(self, tmp_path, monkeypatch):
        """Nobody presses anything during the room tone: it moves on to the line when its time is up."""
        monkeypatch.setattr(soundcheck, "ROOM_S", 0.1)
        monkeypatch.setattr(soundcheck, "SETTLE_S", 0.0)

        async def go():
            check, _ = made(tmp_path)
            mic = asyncio.create_task(FakeMic(check, {"room.wav": room(1.5), "line.wav": speech()}).run())
            await check.begin("Line")
            await until(lambda: check.phase == "line")
            await check.cancel()
            mic.cancel()
            return check
        check = asyncio.run(go())
        assert check.phase == "idle" and check.want_path() is None

    def test_a_stock_line_when_the_script_has_none(self, tmp_path):
        """No script line given: a stock one is read."""
        async def go():
            check, _ = made(tmp_path)
            await check.begin("")
            line = check.line_text
            await check.cancel()
            return line
        assert asyncio.run(go()) == soundcheck.STOCK_LINE

    def test_no_sound_is_a_plain_failure(self, tmp_path):
        """The mic gave nothing: it says so, rather than cleaning nothing."""
        async def go():
            check, _ = made(tmp_path)
            await check.begin("Line")
            check._recording = None
            check.phase = "line"
            await check.next()
            await until(lambda: check.phase in ("done", "failed"))
            return check
        check = asyncio.run(go())
        assert check.phase == "failed" and "No sound came from the mic" in check.problem

    def test_a_read_takes_over(self, tmp_path):
        """A read begun in the middle of a check stops it, and says why."""
        async def go():
            check, _ = made(tmp_path)
            await check.begin("Line")
            check.abandon()
            return check
        check = asyncio.run(go())
        assert check.phase == "failed" and check.want_path() is None and "read began" in check.problem

    def test_enhanced_only_when_asked(self, tmp_path):
        """The enhanced version is made by hand, by the service given, and played like the others."""
        class Service:
            asked = 0

            async def check(self):
                return ""

            async def enhance(self, src, dst, settings, progress):
                Service.asked += 1
                _, x = read_wav(src)
                write(dst, x * 0.25)
                return {}

        async def go():
            check, _ = made(tmp_path)
            check.enhancer = Service()
            mic = asyncio.create_task(FakeMic(check, {"room.wav": room(), "line.wav": speech()}).run())
            await check.begin("Line")
            await until(lambda: check._tape is not None)
            await check.next()
            await until(lambda: check._tape is not None)
            await check.next()
            await until(lambda: check.phase in ("done", "failed"))
            assert Service.asked == 0
            await check.enhance()
            mic.cancel()
            return check
        check = asyncio.run(go())
        assert Service.asked == 1 and check.state()["have"]["enhanced"]

    def test_a_service_problem_is_said(self, tmp_path):
        """No credit, no key: the check says what the service said."""
        class Broke:
            async def check(self):
                return "No Auphonic credit left this month"

        async def go():
            check, _ = made(tmp_path)
            check.enhancer = Broke()
            write(check.file("raw"), speech())
            await check.enhance()
            return check
        check = asyncio.run(go())
        assert "No Auphonic credit left this month" in check.problem and not check.enhancing


class TestRoomToneGoesWithRecordings:
    def test_copied_into_a_recording_once(self, tmp_path):
        """A fresh room tone is copied into a recording's sound folder, and not over one already there."""
        kept = write(tmp_path / "roomtone.wav", room())
        kept.with_suffix(".json").write_text(json.dumps({"made": time.time(), "average": -60}))
        folder = tmp_path / "audio_x"
        assert copy_room(kept, folder) == folder / "roomtone.wav"
        assert copy_room(kept, folder) is None

    def test_an_old_one_is_not(self, tmp_path):
        """A room tone over twelve hours old is from another day: not copied."""
        kept = write(tmp_path / "roomtone.wav", room())
        kept.with_suffix(".json").write_text(json.dumps({"made": time.time() - 13 * 3600}))
        assert copy_room(kept, tmp_path / "audio_x") is None and room_note(kept)["fresh"] is False

    def test_none_kept(self, tmp_path):
        assert copy_room(tmp_path / "roomtone.wav", tmp_path / "audio_x") is None and room_note(tmp_path / "roomtone.wav") is None

    def test_in_the_voiceover_edit(self, tmp_path):
        """The audio-mode edit carries it as Audio/Room tone.wav, and the READ ME says what it is for."""
        from autocue import voiceover
        raw = write(tmp_path / "audio_x" / "run_01.wav", speech(2.0))
        runs = {"run_01.wav": {"path": raw, "clean": None, "seconds": 2.0, "rate": RATE, "bits": 32, "tc": 0, "takes": []}}
        root = tmp_path / "s"
        voiceover.make(root, "VO", 25, [{"run": "run_01.wav", "name": "1", "start": 0, "seconds": 1}], runs, {}, [],
                       say=lambda line: None, room=write(tmp_path / "audio_x" / "roomtone.wav", room()))
        assert (root / "Audio" / "Room tone.wav").is_file()
        assert "Room tone.wav" in (root / "READ ME FIRST.txt").read_text()


class TestOnTheScreens:
    def test_the_server_has_the_routes(self):
        """GET /soundcheck, POST /soundcheck/<step>, the sound files, and the state in init."""
        text = (Path(__file__).parents[1] / "src" / "autocue" / "server.py").read_text(encoding="utf-8")
        for route in ("'/soundcheck'", "'/soundcheck/{what}'", "'/soundcheck/audio/{kind}'"):
            assert route in text
        assert '"soundcheck": self.sound_check.state()' in text

    def test_the_main_loop_records_it_and_copies_the_room_tone(self):
        text = (Path(__file__).parents[1] / "src" / "autocue" / "main.py").read_text(encoding="utf-8")
        assert "sound_check.want_path()" in text and "copy_room(checked.room_file, path.parent)" in text and "checked = sound_check = getattr(" in text
        assert "sound_check.abandon()" in text

    def test_the_phone_has_a_section(self):
        page = (STATIC / "remote.html").read_text(encoding="utf-8")
        for el in ("sc-start", "sc-room", "sc-done", "sc-cancel", "sc-play-raw", "sc-play-clean", "sc-play-enhanced",
                   "sc-reclean", "sc-enhance"):
            assert f'id="{el}"' in page
        assert "'Audio', 'Sound check'," in page and "case 'soundcheck':" in page

    def test_the_prompter_has_a_pane(self):
        page = (STATIC / "index.html").read_text(encoding="utf-8")
        assert "sound: () => standbyCheck(true)" in page and 'id="sb-check"' in page and "case 'soundcheck':" in page
        assert re.search(r"\['main', 'glass', 'review', 'footage', 'scripts', 'check', 'cams'\]", page)
        assert "standbyCheck(false)" in page        # B goes back from it


@pytest.mark.skipif(__import__("shutil").which("ffmpeg") is None, reason="needs ffmpeg")
class TestARealClean:
    def test_a_few_seconds_clean_with_the_real_chain(self, tmp_path):
        """The sound check's line is only a few seconds long: the real cleaning copes with that."""
        import shutil

        from autocue import deepfilter
        from autocue.cleaning import DEFAULTS, clean
        line = write(tmp_path / "line.wav", speech(6.0))
        report = asyncio.run(clean(line, tmp_path / "line_clean.wav", dict(DEFAULTS), ffmpeg=shutil.which("ffmpeg"),
                                   deepfilter=deepfilter.find()))
        rate, x = read_wav(tmp_path / "line_clean.wav")
        assert rate == RATE and len(x) == 6 * RATE and report.get("engine")
