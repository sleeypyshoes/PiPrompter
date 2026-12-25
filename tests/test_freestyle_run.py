"""
A freestyle shoot from start to lines (freestyle_run.py): the recording, the
marks, multicam's REC ALL, the online transcript of the whole mic track,
the script it makes, its takes and Claude's tidy.
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import numpy as np

from autocue.director import _Injected
from autocue.judge import Heard
from autocue.online import save_key
from autocue.wavs import wav_header
from tests.test_recorder import server as server  # noqa: F401 - the fixture

RATE = 16000


class Tape:
    """Stands in for the mic track the audio side records (audio.MasterTape)."""

    def __init__(self, path, began, seconds=14.0):
        self.path, self.began, self.rate, self.bits = path, began, RATE, 32
        self.seconds, self.failed = seconds, False
        path.parent.mkdir(parents=True, exist_ok=True)
        sound = (np.random.default_rng(1).standard_normal(int(seconds * RATE)) * 0.05).astype("<f4")
        path.write_bytes(wav_header(RATE, len(sound), 1, 32) + sound.tobytes())

    def position(self, moment):
        return moment - self.began


def heard(text: str, at: float, origin: float) -> list[Heard]:
    out, t = [], at
    for w in text.split():
        out.append(Heard(w, origin + t, origin + t + 0.25, 1.0))
        t += 0.4
    return out


async def shoot(server, said, marks=()):
    """Start, speak (as the recogniser heard it), mark, stop, and wait for the lines."""
    free, check = server.free, server.line_check
    check.master_kept = None        # no cleaning in the tests
    assert await free.start()
    tape = Tape(check.audio_dir / "run_01_10-00-00.wav", free.mono)
    check.master = tape             # as the main loop does when the mic track begins
    for at in marks:
        await free.mark(at=at)
    await free.stop()
    assert free.wants_heard
    free.wants_heard = False
    words = [w for text, at in said for w in heard(text, at, free.mono)]
    free.heard(words, tape)
    check.end_master()              # the audio side closes the track
    await asyncio.wait_for(free._task, 10)
    return free, check


class TestTheShoot:
    async def test_start_records_with_no_script_and_rolls_the_cameras(self, server):
        rolled = []
        server._roll_soon = lambda on: rolled.append(on)
        assert await server.free.start()
        assert server.is_prompting and server.free.on and server.free.phase == "recording"
        assert server.line_check.keep_master and server.line_check.script_ref is None
        assert rolled == [True]
        assert any(m.get("type") == "prompting_state" and m.get("freestyle") for m in server.sent)

    async def test_it_will_not_start_over_a_read(self, server):
        await server._on_script_message(None, {"text": "One two three."})
        await server._on_start_prompting_message(None, {})
        assert not await server.free.start()

    async def test_start_and_stop_from_the_page(self, server):
        await server._on_start_freestyle_message(None, {})
        assert server.free.on
        await server._on_stop_prompting_message(None, {})       # the usual Stop ends it too
        assert not server.free.on and server.free.phase == "transcribing"

    async def test_rec_all_in_multicam_starts_and_ends_it_without_rolling_again(self, server):
        rolled = []
        server._roll_soon = lambda on: rolled.append(on)
        await server.free.cameras_recording(True)
        assert server.free.on and server.free.by == "multicam"
        await server.free.cameras_recording(False)
        assert not server.free.on and rolled == []

    async def test_the_take_it_follows_keeps_its_start_and_cuts(self, server):
        """multicam says the take began, and with which camera live, before it says the cameras record."""
        server._roll_soon = lambda on: None
        server._recorder_log("Close", "switch", take="t0")
        server._recorder_log("multicam", "take_ended", id="t0")
        server._recorder_log("multicam", "take_started", id="t1", live="Wide")
        server._recorder_log("Close", "switch", take="t1")
        await server.free.cameras_recording(True)
        assert [(e["event"], e.get("id") or e.get("take")) for e in server.line_check.events] == [("take_started", "t1"), ("switch", "t1")]

    async def test_nothing_is_kept_from_another_take_or_for_a_shoot_begun_here(self, server):
        server._roll_soon = lambda on: None
        server._recorder_log("multicam", "take_started", id="t1", live="Wide")
        assert await server.free.start()                                    # begun here: its cameras roll after this
        assert server.line_check.events == []
        await server.free.stop()
        server.free.phase = ""
        server._recorder_log("multicam", "take_started", t=server.free.wall() - 600, id="t1", live="Wide")   # never ended
        assert await server.free.start("multicam")
        assert server.line_check.events == []
        server.free.on = server.is_prompting = False
        server._recorder_log("multicam", "take_started", id="t2", live="Wide")
        server._recorder_log("multicam", "take_ended", id="t2")
        assert await server.free.start("multicam")
        assert server.line_check.events == []

    async def test_marks_are_counted(self, server):
        await server.free.start()
        await server._on_freestyle_mark_message(None, {})
        await server._on_freestyle_mark_message(None, {"at": 3.5})
        assert len(server.free.marks) == 2 and server.free.state()["marks"] == 2


class TestTheLines:
    async def test_what_was_said_becomes_a_script_with_a_take_a_line(self, server):
        free, check = await shoot(server, [("this is going badly wrong", 1.0),
                                           ("This is how it goes. And this is the second line.", 5.0)],
                                  marks=[3.4])
        assert free.phase == "done" and free.lines == 3
        script = server.script_text
        assert script.startswith("# Freestyle ")
        files = list((server.saved_dir / "Freestyle").glob("*.md"))
        assert len(files) == 1 and files[0].read_text(encoding="utf-8") == script
        assert check.script_ref == {"filename": "Freestyle/" + files[0].name, "source": "saved"}
        takes = check.results
        assert [t["heard"] for t in takes] == ["this is going badly wrong", "This is how it goes.",
                                              "And this is the second line."]
        assert takes[0]["rating"] == "bad" and takes[0]["marked"]       # the mark: that go went wrong
        assert takes[1]["rating"] == "" and takes[1]["freestyle"]
        for take in takes:
            assert take["master"].endswith("run_01_10-00-00.wav") and take["masterAt"] >= 0
            assert (check.out_dir / take["audio"]).is_file()
            assert take["words"][0][1] == 0                             # times from the take's in-point
        assert [line["best"]["id"] if line["best"] else None for line in check.lines()
                if not line.get("header")][-2:] == [takes[1]["id"], takes[2]["id"]]
        about = json.loads((check.out_dir / f"session_{check.stamp}.json").read_text(encoding="utf-8"))
        assert about["masters"][0]["file"].endswith("run_01_10-00-00.wav")
        assert not check.keep_master

    async def test_nothing_heard_says_so_and_keeps_the_sound(self, server):
        free, check = await shoot(server, [])
        assert free.phase == "failed" and "Nothing was heard" in free.detail
        assert (check.audio_dir / "run_01_10-00-00.wav").is_file()

    async def test_the_online_transcript_of_the_whole_track_is_used_when_on(self, server, tmp_path):
        sent = []

        class Service:
            async def transcribe(self, wav, terms):
                sent.append(len(wav))
                return "Hello there everyone. Second line here.", [
                    ("Hello", 1000, 1300), ("there", 1400, 1700), ("everyone.", 1750, 1900),
                    ("Second", 3000, 3300), ("line", 3400, 3600), ("here.", 3700, 4000)]
        server.online.key_file = tmp_path / "speech-key"
        save_key("k" * 32, server.online.key_file)
        server.online.make_client = lambda key, host: Service()
        server.online.configure({"enabled": True})
        free, check = await shoot(server, [("hallo they", 1.0)])
        assert sent and sent[0] > 14 * RATE * 2         # the whole track, as 16-bit at 16 kHz
        assert [t["heard"] for t in check.results] == ["Hello there everyone.", "Second line here."]
        assert all(t["online"] == "done" for t in check.results)
        assert free.detail == ""

    async def test_rough_words_when_the_service_is_off(self, server):
        free, check = await shoot(server, [("so this is the rough version", 1.0)])
        assert check.results[0]["online"] == ""
        assert "Rough words" in free.detail


class FakeClaude:
    """messages.stream as the anthropic package gives it, answering once."""

    def __init__(self, answer):
        self.answer, self.asked = answer, []
        self.messages = self

    def stream(self, **kwargs):
        self.asked.append(kwargs)
        answer = self.answer

        class Stream:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def get_final_message(self):
                return SimpleNamespace(stop_reason="end_turn",
                                       content=[SimpleNamespace(type="text", text=json.dumps(answer))])
        return Stream()


class TestTidy:
    async def test_claude_drops_a_line_and_cuts_inside_another(self, server, tmp_path):
        class Service:
            async def transcribe(self, wav, terms):
                return "", [("So", 1000, 1200), ("today", 1300, 1500), ("then.", 1550, 1700),
                            ("Um", 3000, 3100), ("so", 3200, 3300), ("today", 3400, 3600), ("we", 3700, 3800),
                            ("build", 3900, 4000), ("it.", 4100, 4300)]
        server.online.key_file = tmp_path / "speech-key"
        save_key("k" * 32, server.online.key_file)
        server.online.make_client = lambda key, host: Service()
        server.online.configure({"enabled": True})
        claude = FakeClaude({"drop": [0], "cut": [{"line": 1, "words": [0]}], "reason": "false start"})
        server.line_check.director._client = _Injected(claude)
        free, check = await shoot(server, [("anything", 1.0)])
        assert free.phase == "done" and claude.asked
        first, second = check.results
        assert first["rating"] == "bad" and first["tidied"]
        assert second["cut"] == [0] and second["cutByHand"]
        question = json.loads(claude.asked[0]["messages"][0]["content"])
        assert [w["word"] for w in question["lines"][1]["words"]][:2] == ["Um", "so"]

    async def test_no_tidy_on_rough_words(self, server):
        claude = FakeClaude({"drop": [0], "cut": [], "reason": ""})
        server.line_check.director._client = _Injected(claude)
        free, check = await shoot(server, [("rough words here only", 1.0)])
        assert free.phase == "done" and not claude.asked
