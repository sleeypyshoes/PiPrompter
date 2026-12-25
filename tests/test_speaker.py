"""
Playing sound on Windows and Mac, which have no aplay (speaker.py). Suhail, 2026-12-25, on Windows, pressing Play on
The Read: "Couldn't play: [WinError 2] The system cannot find the file specified".
"""

import asyncio
import io
import sys
import time
import types

import numpy as np
import pytest

from autocue import soundpage, speaker
from autocue.monitor import Monitor
from autocue.review_player import ReviewPlayer, player_command
from tests.test_installed import start  # noqa: F401
from tests.test_sound_page import desk, do, server  # noqa: F401

# A stand-in for speaker.py: slow to start, says it is ready, and keeps what it is given
OURS = """
import sys, time
time.sleep({wait})
print({says!r}, flush=True)
with open({out!r}, "ab", buffering=0) as out:
    while data := sys.stdin.buffer.read(320):
        out.write(data)
"""


@pytest.fixture
def no_aplay(monkeypatch, tmp_path):
    """A computer without aplay; what is played goes to a file. Returns (the file, what it says when it starts)."""
    out, how = tmp_path / "heard.raw", {"says": "ready", "wait": 0.0}
    monkeypatch.setattr(speaker, "needed", lambda: True)
    monkeypatch.setattr(speaker, "command", lambda rate, channels=1, delay=0.2: [
        sys.executable, "-c", OURS.format(out=str(out), **how), speaker.MODULE])
    return out, how


def read_of(tmp_path, seconds=0.3):
    piece = {"path": tmp_path / "1.wav", "id": 1, "sentence": 0, "from": 0.0, "length": seconds, "at": 0.0}
    return [piece], lambda path, begin, length: (8000, np.full(int(8000 * length), 0.5, dtype=np.float32))


def until(what, seconds=8.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if what():
            return True
        time.sleep(0.02)
    return False


class TestWhichPlayer:
    def test_aplay_on_the_pi_and_ours_on_windows_and_mac(self, monkeypatch):
        """The Pi goes on as it was, headset and all."""
        monkeypatch.setattr(speaker.shutil, "which", lambda name: None)
        for system, ours in (("win32", True), ("darwin", True), ("linux", False)):
            monkeypatch.setattr(sys, "platform", system)
            assert speaker.needed() is ours
            command = player_command("default:CARD=Device", 44100)
            assert (command[:3] == [sys.executable, "-m", speaker.MODULE]) is ours and (command[0] == "aplay") is not ours
            assert "44100" in command


class TestTheRead:
    def test_it_plays(self, no_aplay, tmp_path):
        """Every sample reaches the player."""
        pieces, read = read_of(tmp_path)
        player = ReviewPlayer(read=read)
        assert player.play(pieces) and until(lambda: not player.playing)
        assert player.problem == "" and until(lambda: no_aplay[0].exists() and no_aplay[0].stat().st_size == 2400 * 2)

    def test_the_bar_waits_for_the_sound_to_start(self, no_aplay, tmp_path):
        """The time a program takes to start is not counted as sound heard."""
        no_aplay[1]["wait"] = 0.8
        pieces, read = read_of(tmp_path, seconds=3.0)
        player = ReviewPlayer(read=read)
        player.play(pieces)
        time.sleep(0.6)
        assert player.playing and player.state()["at"] == 0.0
        player.stop()
        assert not player.playing

    def test_no_speakers_is_said(self, no_aplay, tmp_path):
        """In plain words, not a system error."""
        no_aplay[1]["says"] = speaker.NONE_HERE
        pieces, read = read_of(tmp_path)
        player = ReviewPlayer(read=read)
        player.play(pieces)
        assert until(lambda: not player.playing)
        assert player.problem == f"Couldn't play: {speaker.NONE_HERE}"


class TestHearingTheMic:
    async def test_it_plays_and_drops_what_was_heard_while_starting(self, no_aplay):
        """Or it would stay that far behind."""
        no_aplay[1]["wait"] = 0.4
        listeners: set = set()
        live = Monitor(listeners, lambda: 16000, lambda: None)
        live.start("")
        early = b"\x01\x00" * 800
        live._queue.put_nowait(early)
        await asyncio.sleep(0.1)                # it is starting now
        for _ in range(4):
            live._queue.put_nowait(early)
        for _ in range(200):
            if no_aplay[0].exists():
                break
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.1)
        for _ in range(3):
            live._queue.put_nowait(b"\x02\x00" * 800)
            await asyncio.sleep(0.05)
        for _ in range(100):
            if no_aplay[0].stat().st_size >= 1600:
                break
            await asyncio.sleep(0.05)
        live.stop()
        assert live.problem == "" and no_aplay[0].read_bytes()[-2:] == b"\x02\x00"
        assert no_aplay[0].read_bytes().count(b"\x01\x00") <= 800       # at most the piece it started for

    async def test_turning_it_off_while_it_starts_leaves_nothing_running(self, no_aplay, monkeypatch):
        """The player started is closed again."""
        no_aplay[1]["wait"] = 5
        closed = []
        live = Monitor(set(), lambda: 16000, lambda: None)
        close = live._close

        async def closing(child):
            await close(child)
            closed.append(child.returncode)
        monkeypatch.setattr(live, "_close", closing)
        live.start("")
        live._queue.put_nowait(b"\0\0" * 800)
        await asyncio.sleep(0.4)
        live.stop()
        assert [True for _ in range(40) if closed or await asyncio.sleep(0.05)] and closed[0] is not None

    async def test_no_speakers_is_said(self, no_aplay):
        """As for a read."""
        no_aplay[1]["says"] = speaker.NONE_HERE
        live = Monitor(set(), lambda: 16000, lambda: None)
        live.start("")
        live._queue.put_nowait(b"\0\0" * 800)
        for _ in range(100):
            if live.problem:
                break
            await asyncio.sleep(0.05)
        live.stop()
        assert live.problem == f"Couldn't play: {speaker.NONE_HERE}"


class TestTheSoundPage:
    @pytest.fixture(autouse=True)
    def _no_cards(self, monkeypatch, desk):  # noqa: F811
        monkeypatch.setattr(soundpage, "sound_outputs", lambda paired: [])

    async def test_the_computers_own_sound_is_there_to_listen_through(self, no_aplay, desk):  # noqa: F811
        """It said "Not chosen", with nothing to choose."""
        state = await desk.sound_page.state()
        assert state["out"]["ok"] and state["out"]["id"] == "computer" and [o["id"] for o in state["outs"]] == ["computer"]
        status, said = await do(desk, "volume", 40)
        assert status == 409 and "on the computer" in said["error"]

    async def test_the_test_sound_plays(self, no_aplay, desk):  # noqa: F811
        """A second and a half, in stereo."""
        assert (await do(desk, "chime"))[0] == 200
        rate = soundpage.raw(soundpage.Path(soundpage.tempfile.gettempdir()) / "piprompter-test-sound.wav")[0]
        assert no_aplay[0].stat().st_size == int(rate * 1.5) * 4


class TestTheProgram:
    """speaker.py itself, with a stand-in for PortAudio."""

    def run(self, monkeypatch, capsys, sound, outputs=2):
        heard, asked = [], {}

        class Stream:
            def __init__(self, **how):
                asked.update(how)

            def start(self):
                pass

            stop = close = start

            def write(self, data):
                heard.append(data)
        monkeypatch.setitem(sys.modules, "sounddevice", types.SimpleNamespace(
            RawOutputStream=Stream, PortAudioError=OSError, query_devices=lambda: [{"max_output_channels": outputs}]))
        monkeypatch.setattr(sys, "stdin", types.SimpleNamespace(buffer=io.BytesIO(sound)))
        code = speaker.main(["48000", "2", "0.15"])
        return code, capsys.readouterr().out.strip(), b"".join(heard), asked

    def test_it_plays_all_it_is_given(self, monkeypatch, capsys):
        """Down to the last whole sample, on the computer's own choice of output."""
        code, said, heard, asked = self.run(monkeypatch, capsys, b"\x01\x02\x03\x04" * 3000 + b"\x05")
        assert (code, said) == (0, speaker.READY) and heard == b"\x01\x02\x03\x04" * 3000
        assert asked == {"samplerate": 48000, "channels": 2, "dtype": "int16", "latency": 0.15}

    def test_no_speakers(self, monkeypatch, capsys):
        """Said, not raised."""
        assert self.run(monkeypatch, capsys, b"", outputs=0)[:2] == (1, speaker.NONE_HERE)

    def test_the_installed_app_knows_it(self, start, monkeypatch):  # noqa: F811
        """There python is the app itself: asked for the player, it must not open a second prompter."""
        monkeypatch.setattr(sys, "argv", ["PiPrompter.exe", *speaker.command(16000)[1:]])
        monkeypatch.setattr(speaker, "main", lambda args: args)
        assert start.main() == ["16000", "1", "0.2"]
