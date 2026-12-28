"""
Tests for the online transcript (online.py), the subtitles made from it
(subtitles.py), and how the take log uses both.
"""

import asyncio
import csv
import io
import json
import os
import re
from pathlib import Path
import stat
import sys
import wave
from datetime import datetime

import pytest
from aiohttp import web

from autocue import subtitles
from autocue.judge import Heard
from autocue.linecheck import (LineCheck, fit_cut, kept_spans, key_terms, last_go, prune_audio,
                               public, trimmed)
from autocue.online import (
    AssemblyAI,
    Online,
    Refused,
    Tape,
    Unreachable,
    delete_key,
    key_saved,
    load_key,
    save_key,
    wav_bytes,
)
from autocue.server import render_script_with_word_indices

KEY = "a1b2c3d4e5f60718293a4b5c6d7e8f90"
SCRIPT = """# Intro

Welcome back to the channel. Today we are looking at the new camera from Sony, \
and whether it is worth the upgrade. Thanks to Fujifilm and Sony for the loan.
"""


def pcm(seconds: float, rate: int = 16000, value: int = 1) -> bytes:
    return int(seconds * rate) * value.to_bytes(2, "little", signed=True)


class TestKey:
    def test_saved_privately_and_checked(self, tmp_path):
        """The key is stored for this user only, and nonsense is refused."""
        path = tmp_path / "key"
        assert not key_saved(path) and load_key(path) is None
        for bad in ("", "short", "has a space in it, which keys never do", "é" * 30):
            with pytest.raises(ValueError):
                save_key(bad, path)
        save_key("  " + KEY + "\n", path)
        assert load_key(path) == KEY and key_saved(path)
        if not sys.platform.startswith("win"):
            assert stat.S_IMODE(path.stat().st_mode) == 0o600
        delete_key(path)
        delete_key(path)        # twice is fine
        assert not key_saved(path)


class TestTape:
    def test_cuts_between_two_moments(self):
        """Chunks are stamped with when they ended; a cut can start and end mid-chunk."""
        tape = Tape()
        for i in range(10):     # ten 0.1 s chunks, covering 100.0 to 101.0
            tape.add(pcm(0.1, value=i + 1), 100.1 + i * 0.1)
        audio, first = tape.cut(100.25, 100.55)
        assert len(audio) == pytest.approx(0.3 * 16000 * 2, abs=4)      # to the sample
        assert first == pytest.approx(100.25, abs=0.001)
        assert audio[:2] == (3).to_bytes(2, "little") and audio[-2:] == (6).to_bytes(2, "little")

    def test_before_the_tape_begins(self):
        """Asking for earlier than it has gives what there is, and says when that starts."""
        tape = Tape()
        tape.add(pcm(0.5), 50.5)
        audio, first = tape.cut(10.0, 60.0)
        assert len(audio) == 16000 and first == pytest.approx(50.0)
        assert tape.cut(60.0, 70.0) == (b"", 60.0)

    def test_old_audio_is_dropped(self):
        tape = Tape(keep=1.0)
        for i in range(30):
            tape.add(pcm(0.1), 0.1 * (i + 1))
        assert len(tape.cut(0.0, 99.0)[0]) <= round(1.2 * 16000) * 2

    def test_a_new_sample_rate_starts_afresh(self):
        tape = Tape()
        tape.add(pcm(0.5), 1.0)
        tape.add(pcm(0.5, rate=48000), 1.5, 48000)
        assert tape.sample_rate == 48000 and len(tape.cut(0, 9)[0]) == 48000

    def test_the_pause_between_two_lines_is_found(self):
        """The cut goes in the middle of the pause, not in the short gap inside a word."""
        tape = Tape()
        now = 10.0
        for seconds, loud in ((1.0, 3000), (0.06, 0), (0.3, 3000), (0.5, 4), (1.0, 3000)):
            now += seconds
            tape.add(pcm(seconds, value=loud), now)
        # Speech, a 60 ms gap, the end of the word, a half-second pause, speech
        assert tape.quiet(10.9, 12.2) == pytest.approx(11.61, abs=0.05)
        assert tape.quiet(50.0, 51.0) is None           # nothing on the tape there

    def test_wav(self):
        """What is uploaded is an ordinary 16-bit mono WAV."""
        with wave.open(io.BytesIO(wav_bytes(pcm(0.5), 16000))) as w:
            assert (w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()) == (1, 2, 16000, 8000)


class FakeService:
    """AssemblyAI's four calls, as documented, on a local port."""

    def __init__(self):
        self.calls: list[tuple[str, str]] = []
        self.uploaded = b""
        self.asked: dict = {}
        self.auth: list[str] = []
        self.statuses = ["queued", "processing", "completed"]
        self.fail: dict[str, tuple[int, object]] = {}     # call name -> (status, body)
        self.deleted: list[str] = []
        self.words = [{"text": "Welcome", "start": 250, "end": 600, "confidence": 0.99, "speaker": None},
                      {"text": "back.", "start": 640, "end": 900, "confidence": 0.98, "speaker": None}]

    def _answer(self, name, request, body):
        self.calls.append((request.method, request.path))
        self.auth.append(request.headers.get("authorization", ""))
        if name in self.fail:
            status, problem = self.fail[name]
            if isinstance(problem, str):
                return web.Response(status=status, text=problem)
            return web.json_response(problem, status=status)
        return web.json_response(body)

    async def upload(self, request):
        self.uploaded = await request.read()
        return self._answer("upload", request, {"upload_url": "https://cdn.example/upload/abc"})

    async def submit(self, request):
        self.asked = await request.json()
        return self._answer("submit", request, {"id": "t1", "status": self.statuses.pop(0)})

    async def get(self, request):
        status = self.statuses.pop(0) if self.statuses else "completed"
        body = {"id": "t1", "status": status}
        if status == "completed":
            body.update(text="Welcome back.", words=self.words)
        if status == "error":
            body["error"] = "Audio duration is too short."
        return self._answer("get", request, body)

    async def delete(self, request):
        self.deleted.append(request.match_info["id"])
        return self._answer("delete", request, {"id": "t1", "status": "completed"})

    async def start(self, port):
        app = web.Application(client_max_size=50_000_000)
        app.router.add_post("/v2/upload", self.upload)
        app.router.add_post("/v2/transcript", self.submit)
        app.router.add_get("/v2/transcript/{id}", self.get)
        app.router.add_delete("/v2/transcript/{id}", self.delete)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        await web.TCPSite(self.runner, "127.0.0.1", port).start()
        return f"http://127.0.0.1:{port}"


@pytest.fixture
async def service(unused_tcp_port):
    fake = FakeService()
    fake.host = await fake.start(unused_tcp_port)
    yield fake
    await fake.runner.cleanup()


class TestAssemblyAI:
    async def test_the_four_calls(self, service):
        """Upload, ask, poll until done, then delete: with the key in the header, British English."""
        client = AssemblyAI(KEY, service.host, poll=0.01)
        audio = wav_bytes(pcm(1.0), 16000)
        text, words = await client.transcribe(audio, ["Sony", "Fujifilm"])
        assert text == "Welcome back." and words == [("Welcome", 250, 600), ("back.", 640, 900)]
        assert service.calls == [("POST", "/v2/upload"), ("POST", "/v2/transcript"),
                                 ("GET", "/v2/transcript/t1"), ("GET", "/v2/transcript/t1"),
                                 ("DELETE", "/v2/transcript/t1")]
        assert service.uploaded == audio
        assert set(service.auth) == {KEY}           # as it is: no "Bearer"
        assert service.asked == {"audio_url": "https://cdn.example/upload/abc",
                                 "language_code": "en_uk",
                                 "speech_models": ["assemblyai-stt-3-7", "universal-2"],
                                 "keyterms_prompt": ["Sony", "Fujifilm"]}

    async def test_no_hints_no_field(self, service):
        await AssemblyAI(KEY, service.host, poll=0.01).transcribe(wav_bytes(pcm(1.0), 16000), [])
        assert "keyterms_prompt" not in service.asked

    async def test_a_bad_key_is_refused(self, service):
        service.fail["upload"] = (401, {"error": "Authentication error, API token missing/invalid"})
        with pytest.raises(Refused, match="key was refused"):
            await AssemblyAI(KEY, service.host).transcribe(b"x" * 100, [])

    async def test_no_credit_is_refused_with_their_words(self, service):
        service.fail["submit"] = (400, {"error": "Your current account balance is negative."})
        with pytest.raises(Refused, match="balance is negative"):
            await AssemblyAI(KEY, service.host).transcribe(b"x" * 100, [])

    async def test_a_failed_transcript_is_refused_and_still_deleted(self, service):
        service.statuses = ["queued", "error"]
        with pytest.raises(Refused, match="too short"):
            await AssemblyAI(KEY, service.host, poll=0.01).transcribe(b"x" * 100, [])
        assert service.deleted == ["t1"]

    @pytest.mark.parametrize("status,body", [(503, {"error": "busy"}), (429, {"error": "Too Many Requests"}),
                                             (500, "plain text, not JSON")])
    async def test_busy_is_worth_another_try(self, service, status, body):
        service.fail["upload"] = (status, body)
        with pytest.raises(Unreachable):
            await AssemblyAI(KEY, service.host).transcribe(b"x" * 100, [])

    async def test_no_internet(self, unused_tcp_port):
        with pytest.raises(Unreachable):
            await AssemblyAI(KEY, f"http://127.0.0.1:{unused_tcp_port}").transcribe(b"x" * 100, [])

    async def test_never_done_gives_up(self, service):
        service.statuses = ["queued"] * 50
        with pytest.raises(Unreachable, match="too long"):
            await AssemblyAI(KEY, service.host, poll=0.01, patience=0.05).transcribe(b"x" * 100, [])
        assert service.deleted == ["t1"]


class FakeClient:
    """Stands in for the service: a list of results or exceptions, one per try."""

    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.tries: list[tuple[int, list[str]]] = []
        self.made: list[tuple[str, str]] = []

    def make(self, key, host):
        self.made.append((key, host))
        return self

    async def transcribe(self, wav, terms):
        self.tries.append((len(wav), terms))
        outcome = self.outcomes.pop(0) if self.outcomes else ("", [])
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def make_online(tmp_path, client, key=True, **kwargs):
    sent: list[dict] = []

    async def notify(message):
        sent.append(message)
    if key:
        save_key(KEY, tmp_path / "speech-key")
    online = Online(notify, key_file=tmp_path / "speech-key", make_client=client.make,
                    retry=(0.0,), **kwargs)
    online.configure({"enabled": True})
    online.sent = sent
    return online


class TestOnline:
    async def test_off_or_keyless_takes_nothing(self, tmp_path):
        """Without the switch or the key nothing is queued and nothing is kept."""
        results = []

        async def done(result):
            results.append(result)
        online = make_online(tmp_path, FakeClient(), key=False)
        assert online.status == "no key" and not online.active
        assert online.submit(pcm(2), 16000, [], done) is False
        save_key(KEY, online.key_file)
        online.key_changed()
        assert online.active and online.status == "ready"
        online.tape.add(pcm(1), 5.0)
        online.configure({"enabled": False})
        assert online.status == "off" and online.tape.cut(0, 9)[0] == b""
        assert online.submit(pcm(2), 16000, [], done) is False and results == []

    async def test_a_take_goes_and_comes_back(self, tmp_path):
        client = FakeClient(("Welcome back.", [("Welcome", 250, 600), ("back.", 640, 900)]))
        online = make_online(tmp_path, client)
        results = []

        async def done(result):
            results.append(result)
        assert online.submit(pcm(2), 16000, ["Sony"], done) is True
        assert online.waiting == 1
        await online.drain()
        assert results == [("Welcome back.", [("Welcome", 250, 600), ("back.", 640, 900)])]
        assert online.waiting == 0 and online.status == "ready"
        assert client.made == [(KEY, "https://api.assemblyai.com")]
        assert client.tries[0][1] == ["Sony"] and client.tries[0][0] > 60000    # a WAV of the clip
        states = [m for m in online.sent if m["type"] == "online_state"]
        assert states[0]["waiting"] == 1 and states[-1]["waiting"] == 0

    async def test_too_short_is_not_sent(self, tmp_path):
        online = make_online(tmp_path, FakeClient())

        async def done(result):
            raise AssertionError
        assert online.submit(pcm(0.1), 16000, [], done) is False

    async def test_the_eu_setting_uses_the_eu_server(self, tmp_path):
        client = FakeClient()
        online = make_online(tmp_path, client)
        online.configure({"enabled": True, "region": "eu"})

        async def done(result):
            pass
        online.submit(pcm(1), 16000, [], done)
        await online.drain()
        assert client.made[0][1] == "https://api.eu.assemblyai.com"
        online.configure({"enabled": True, "region": "mars"})
        assert online.settings["region"] == "us"

    async def test_no_internet_is_tried_again(self, tmp_path):
        client = FakeClient(Unreachable("ClientConnectorError"), ("hello", [("hello", 0, 300)]))
        online = make_online(tmp_path, client)
        results = []

        async def done(result):
            results.append(result)
        online.submit(pcm(1), 16000, [], done)
        await online.drain()
        assert len(client.tries) == 2 and results == [("hello", [("hello", 0, 300)])]
        assert [m["status"] for m in online.sent if m["type"] == "online_state"][1] == "offline"
        assert online.status == "ready"

    async def test_gives_up_after_a_while(self, tmp_path):
        """With the internet gone for good the take keeps its rough words."""
        now = [0.0]

        def clock():
            # A minute passes every time it is looked at, so it does not depend on how fast the tries go
            now[0] += 60.0
            return now[0]
        client = FakeClient(*[Unreachable("down")] * 5)
        online = make_online(tmp_path, client, max_age=100.0, clock=clock)
        results = []

        async def done(result):
            results.append(result)
        online.submit(pcm(1), 16000, [], done)
        await online.drain()
        assert results == [None] and online.status == "offline" and online.waiting == 0
        assert 1 <= len(client.tries) < 5       # it stopped on the clock, not because the failures ran out

    async def test_a_refusal_is_not_retried(self, tmp_path):
        client = FakeClient(Refused("the key was refused"))
        online = make_online(tmp_path, client)
        results = []

        async def done(result):
            results.append(result)
        online.submit(pcm(1), 16000, [], done)
        await online.drain()
        assert results == [None] and len(client.tries) == 1
        state = online.state()
        assert state["status"] == "error" and state["detail"] == "the key was refused"
        assert KEY not in json.dumps(state) + json.dumps(online.sent)

    async def test_three_at_a_time(self, tmp_path):
        """A free account allows five at once: never more than three in flight."""
        flying = [0, 0]

        class Slow(FakeClient):
            async def transcribe(self, wav, terms):
                flying[0] += 1
                flying[1] = max(flying)
                await asyncio.sleep(0.02)
                flying[0] -= 1
                return "", []
        online = make_online(tmp_path, Slow())

        async def done(result):
            pass
        for _ in range(8):
            online.submit(pcm(1), 16000, [], done)
        assert online.waiting == 8
        await online.drain()
        assert flying[1] == 3 and online.waiting == 0


class TestSubtitles:
    def test_grouping(self):
        """A full stop or a pause ends a subtitle; fillers are left out."""
        words = [("Welcome", 0.2, 0.5), ("back", 0.5, 0.8), ("to", 0.8, 0.9), ("the", 0.9, 1.0),
                 ("channel.", 1.0, 1.5), ("Um,", 1.6, 1.8), ("today", 1.9, 2.2), ("we", 2.2, 2.3),
                 ("look", 3.5, 3.8)]
        assert subtitles.cues(words) == [
            (0.2, 1.75, "Welcome back to the channel."), (1.9, 2.55, "today we"), (3.5, 4.05, "look")]

    def test_long_speech_is_split_and_never_overlaps(self):
        words = [(f"word{i}", i * 0.3, i * 0.3 + 0.28) for i in range(40)]
        out = subtitles.cues(words)
        assert len(out) > 2 and all(len(text) <= 84 for _, _, text in out)
        assert all(out[i][1] <= out[i + 1][0] for i in range(len(out) - 1))

    def test_two_lines_and_stamp(self):
        text = "Today we are looking at the new camera from Sony and whether it is worth it"
        top, bottom = subtitles.two_lines(text).split("\n")
        assert len(top) <= 42 and len(bottom) <= 42 and top + " " + bottom == text
        assert subtitles.two_lines("Short one.") == "Short one."
        assert subtitles.stamp(3725.5) == "01:02:05,500" and subtitles.stamp(-1) == "00:00:00,000"

    def test_takes_are_laid_back_to_back(self):
        """The second take's words start where the first take's out-point is."""
        takes = [
            {"duration": 2.0, "words": [["Right,", -1500, -1200], ["Welcome", 100, 500], ["back.", 500, 900]]},
            {"duration": 3.0, "words": []},
            {"duration": 1.5, "words": [["Thanks.", 200, 700], ["Lovely", 1900, 2300]]},
        ]
        assert subtitles.srt(takes) == (
            "1\n00:00:00,100 --> 00:00:01,150\nWelcome back.\n\n"
            "2\n00:00:05,200 --> 00:00:05,950\nThanks.\n")
        assert subtitles.srt([]) == ""


class Rig:
    """A take log with the online transcript on, a hand-wound clock and a fake service."""

    def __init__(self, tmp_path, client, listening=True):
        self.now = 1000.0
        self.sent: list[dict] = []
        self.heard: list[Heard] = []

        async def notify(message):
            self.sent.append(message)
        self.online = make_online(tmp_path, client)
        self.online.notify = notify
        self.check = LineCheck(tmp_path / "takes", notify, clock=lambda: self.now,
                               wall=lambda: 1_800_000_000.0 + self.now)
        self.check.online = self.online
        self.check.configure({"enabled": listening})
        self.check.set_script(render_script_with_word_indices(SCRIPT)[2], SCRIPT)
        self.check.start_session()
        self.sentences = self.check.sentences

    def words(self, since, until):
        return [h for h in self.heard if h.start >= since and (until is None or h.start <= until)]

    def edit(self, script: str) -> bool:
        """The script is changed while takes are already logged."""
        moved = self.check.set_script(render_script_with_word_indices(script)[2], script)
        self.sentences = self.check.sentences
        return moved

    def say(self, text, each=0.3):
        """Speak: the Pi's recogniser hears the words, the tape gets the sound."""
        for word in text.split():
            self.heard.append(Heard(word, self.now, self.now + each, 1.0))
            self.now += each
            self.online.tape.add(pcm(each), self.now)

    async def read(self, index, text):
        self.check.on_position(self.sentences[index].first_raw)
        self.say(text)
        self.check.on_position(self.sentences[index].last_raw + 1)

    async def settle(self):
        self.online.tape.add(pcm(1.0), self.now + 1.0)
        self.now += 1.0
        await self.check.tick(self.words if self.check.enabled else None)


LINE_1 = "welcome back to the channel"


class TestTakesOnline:
    def test_names_from_the_script_are_the_hints(self, tmp_path):
        rig = Rig(tmp_path, FakeClient())
        assert rig.check.terms == ["Sony", "Fujifilm"] == key_terms(rig.sentences)

    async def test_the_accurate_words_replace_the_rough_ones(self, tmp_path):
        client = FakeClient(("Right. Welcome back to the channel.",
                             [("Right.", 100, 300), ("Welcome", 700, 1000), ("back", 1000, 1300),
                              ("to", 1300, 1400), ("the", 1400, 1500), ("channel.", 1500, 2100)]))
        rig = Rig(tmp_path, client)
        rig.say("right")
        rig.say("", 0)
        await rig.read(1, LINE_1)
        await rig.settle()
        take = rig.check.results[0]
        assert take["online"] == "waiting" and take["heard"] == "right " + LINE_1
        shown = [m for m in rig.sent if m["type"] == "line_verdict"][0]["line"]
        assert shown["online"] == "waiting" and "words" not in shown
        await rig.online.drain()
        assert take["online"] == "done" and take["heard"] == "Right. Welcome back to the channel."
        assert take["heardRough"] == "right " + LINE_1
        # The clip began with "right", 0.3 s before the line's in-point
        assert take["words"][0] == ["Right.", -200, 0] and take["words"][1] == ["Welcome", 400, 700]
        assert take["duration"] == pytest.approx(1.5)
        updated = [m for m in rig.sent if m["type"] == "line_updated"]
        assert len(updated) == 1 and updated[0]["line"]["heard"].startswith("Right.")
        # The clip that went: from the ad-lib to just past the last word
        assert client.tries[0][0] == pytest.approx(44 + (0.3 + 1.5 + 0.375) * 32000, abs=700)
        assert client.tries[0][1] == ["Sony", "Fujifilm"]
        saved = [json.loads(x) for x in rig.check.file.read_text(encoding="utf-8").splitlines()]
        assert saved[0]["heard"].startswith("Right.") and saved[0]["words"][1][0] == "Welcome"
        rows = list(csv.reader(rig.check.cutlist.open(encoding="utf-8-sig")))
        assert rows[1][7] == "Right. Welcome back to the channel."
        assert rig.check.subtitles() == "1\n00:00:00,000 --> 00:00:01,800\nRight. Welcome back to the channel.\n"

    async def test_clips_meet_and_never_overlap(self, tmp_path):
        """Each take's clip starts where the one before ended: no word goes twice."""
        client = FakeClient()
        rig = Rig(tmp_path, client)
        start = rig.now
        await rig.read(1, LINE_1)
        await rig.settle()
        rig.say("today we are looking at the new camera from sony and whether it is worth the upgrade")
        rig.check.on_position(rig.sentences[2].last_raw + 1)
        end_of_second = rig.now
        await rig.settle()
        await rig.online.drain()
        sizes = [size - 44 for size, _ in client.tries]
        assert len(sizes) == 2
        # Together they cover from the first word to the cut after the second line, once
        assert sum(sizes) / 32000 == pytest.approx(end_of_second - start + 0.375, abs=0.03)

    async def test_only_the_go_that_counted_is_sent(self, tmp_path):
        """A line begun again: the earlier goes are false starts and stay off the take's clip."""
        client = FakeClient()
        rig = Rig(tmp_path, client)
        rig.check.on_position(rig.sentences[1].first_raw)
        rig.say("welcome back to")
        rig.online.tape.add(pcm(0.8, value=0), rig.now + 0.8)       # a pause, then again from the top
        rig.now += 0.8
        rig.say(LINE_1)
        rig.check.on_position(rig.sentences[1].last_raw + 1)
        await rig.settle()
        await rig.online.drain()
        false_start, take = rig.check.results
        assert false_start["falseStart"] and false_start["heard"] == "welcome back to"
        assert false_start["audio"] == "" and false_start["online"] == ""
        assert take["heard"] == "" or take["online"] == "done"
        # One clip went: the last go, from the pause before it to just past its last word
        assert len(client.tries) == 1
        assert (client.tries[0][0] - 44) / 32000 == pytest.approx(0.4 + 1.5 + 0.375, abs=0.15)
        assert take["audioLength"] == pytest.approx((client.tries[0][0] - 44) / 32000, abs=0.01)

    def test_the_last_go_is_found_in_the_accurate_words(self):
        """From a real read (2026-12-03): three goes at one line came back as one take."""
        line = ("We're tracking developing stories on artificial intelligence breakthroughs, "
                "a major environmental milestone in our region.")
        said = ("We're tracking developing stories on AI. We're tracking developing stories on AI "
                "breaks. We're tracking developing stories on artificial intelligence breakthroughs "
                "and a major environment- and a major environmental milestone in our area.").split()
        assert last_go(line, said) == 13 and said[13:16] == ["We're", "tracking", "developing"]
        assert last_go(line, said[13:]) == 0                    # begun once: nothing to cut
        assert last_go("Welcome back to the channel.", "Right. Welcome back to the channel.".split()) == 0
        assert last_go("Hello.", "Hello. Hello.".split()) == 0  # too short to tell

    async def test_earlier_goes_the_pi_missed_are_cut_off_the_take(self, tmp_path):
        """The accurate words show the line was begun twice: the take starts at the second go."""
        client = FakeClient(("Welcome back to. Welcome back to the channel.",
                             [("Welcome", 0, 100), ("back", 100, 200), ("to.", 200, 300),
                              ("Welcome", 600, 800), ("back", 800, 1000), ("to", 1000, 1100),
                              ("the", 1100, 1200), ("channel.", 1200, 1500)]))
        rig = Rig(tmp_path, client)
        await rig.read(1, LINE_1)
        await rig.settle()
        take = rig.check.results[0]
        before = (take["startTimecode"], take["duration"], public(take)["audioFrom"])
        await rig.online.drain()
        assert take["heard"] == "Welcome back to the channel." and take["cutGoes"] == "Welcome back to."
        assert take["words"][0] == ["Welcome", 0, 200] and take["words"][-1] == ["channel.", 600, 900]
        assert take["duration"] == pytest.approx(before[1] - 0.6)
        assert take["startTimecode"] > before[0]                # the in-point moved to the last go
        assert public(take)["audioFrom"] == pytest.approx(0.6 - 0.25, abs=0.01)
        assert rig.check.timeline()["segments"][0]["from"] == public(take)["audioFrom"]
        shown = [m for m in rig.sent if m["type"] == "line_updated"][0]["line"]
        assert shown["heard"] == "Welcome back to the channel."

    async def test_it_works_without_the_pis_own_recogniser(self, tmp_path):
        """Online on, 'note what was said' off: the audio still goes."""
        client = FakeClient(("Welcome back to the channel.", [("Welcome", 50, 300)]))
        rig = Rig(tmp_path, client, listening=False)
        await rig.read(1, LINE_1)
        await rig.settle()
        take = rig.check.results[0]
        assert take["heard"] == "" and take["online"] == "waiting"
        await rig.online.drain()
        assert take["heard"] == "Welcome back to the channel." and take["heardRough"] == ""

    async def test_a_failure_keeps_the_rough_words(self, tmp_path):
        rig = Rig(tmp_path, FakeClient(Refused("no credit")))
        await rig.read(1, LINE_1)
        await rig.settle()
        await rig.online.drain()
        take = rig.check.results[0]
        assert take["online"] == "failed" and take["heard"] == LINE_1 and "heardRough" not in take
        assert rig.check.subtitles().endswith("welcome back to the channel\n")   # rough subtitles still

    async def test_false_starts_are_not_sent(self, tmp_path):
        client = FakeClient(("Welcome back to the channel.", []))
        rig = Rig(tmp_path, client)
        first = rig.sentences[1]
        rig.check.on_position(first.first_raw)
        rig.say("welcome back to the")
        rig.check.on_position(first.first_raw + 4)
        rig.say("welcome back")
        rig.check.on_position(first.first_raw + 2, is_jump=True)
        rig.say("to the channel")
        rig.check.on_position(rig.sentences[2].first_raw)
        await rig.settle()
        await rig.online.drain()
        stumble, fresh = rig.check.results
        assert stumble["falseStart"] and stumble["online"] == "" and fresh["online"] == "done"
        assert len(client.tries) == 1
        # Only the reread's audio went: about 1.5 s of it, not the stumble before
        assert client.tries[0][0] < (1.5 + 0.25 + 0.4) * 32000

    async def test_words_that_come_back_after_a_new_session_go_to_the_old_files(self, tmp_path):
        gate = asyncio.Event()

        class Late(FakeClient):
            async def transcribe(self, wav, terms):
                await gate.wait()
                return "Welcome back to the channel.", [("Welcome", 0, 300)]
        rig = Rig(tmp_path, Late())
        await rig.read(1, LINE_1)
        await rig.settle()
        old_file, old_results = rig.check.file, rig.check.results
        rig.now += 60
        rig.check.start_session(fresh=True)
        gate.set()
        await rig.online.drain()
        assert old_results[0]["online"] == "done" and rig.check.results == []
        assert json.loads(old_file.read_text(encoding="utf-8"))["heard"] == "Welcome back to the channel."
        assert not [m for m in rig.sent if m["type"] == "line_updated"]

    async def test_online_off_sends_nothing(self, tmp_path):
        client = FakeClient()
        rig = Rig(tmp_path, client)
        rig.online.configure({"enabled": False})
        await rig.read(1, LINE_1)
        await rig.settle()
        assert rig.check.results[0]["online"] == "" and client.tries == []


class FakeRequest:
    def __init__(self, body=None, method="POST"):
        self.body, self.method = body, method

    async def json(self):
        if self.body is None:
            raise ValueError("no body")
        return self.body


@pytest.fixture
def server(tmp_path, monkeypatch):
    from autocue.server import WebServer
    monkeypatch.chdir(tmp_path)
    srv = WebServer(samples_dir=str(tmp_path), takes_dir=str(tmp_path / "t"))
    srv.online.key_file = tmp_path / "speech-key"
    srv.online.key_changed()
    sent: list[dict] = []

    async def broadcast(message):
        sent.append(message)
    srv.broadcast = broadcast
    srv.sent = sent
    return srv


def body(response) -> dict:
    return json.loads(response.body)


class TestServerRoutes:
    async def test_off_by_default_and_wired_to_the_take_log(self, server):
        state = body(await server._handle_online(FakeRequest()))
        assert state["enabled"] is False and state["keySaved"] is False and state["status"] == "off"
        assert server.line_check.online is server.online

    async def test_settings_are_saved(self, server, tmp_path):
        from autocue.config import load_config
        state = body(await server._handle_online_save(FakeRequest({"enabled": True, "region": "eu", "junk": 1})))
        assert state["enabled"] is True and state["region"] == "eu" and state["status"] == "no key"
        assert load_config()["online"] == {"enabled": True, "region": "eu", "names": []}
        assert body(await server._handle_online_save(FakeRequest({"region": "mars"})))["region"] == "eu"
        assert server.sent[-1]["type"] == "online_state"
        assert (await server._handle_online_save(FakeRequest())).status == 400

    async def test_key_goes_in_and_never_comes_out(self, server, tmp_path):
        await server._handle_online_save(FakeRequest({"enabled": True}))
        assert (await server._handle_online_key(FakeRequest({"key": "nope"}))).status == 400
        good = await server._handle_online_key(FakeRequest({"key": KEY}))
        assert body(good)["keySaved"] is True and body(good)["status"] == "ready"
        assert (tmp_path / "speech-key").read_text() == KEY
        everything = good.body.decode() + json.dumps(server.sent) + (tmp_path / ".autocue.yaml").read_text()
        assert KEY not in everything
        gone = await server._handle_online_key(FakeRequest(method="DELETE"))
        assert body(gone)["keySaved"] is False and body(gone)["status"] == "no key"

    async def test_subtitles_download(self, server):
        assert (await server._handle_subtitles(FakeRequest())).status == 404
        check = server.line_check
        check.set_script(render_script_with_word_indices(SCRIPT)[2], SCRIPT)
        check.start_session()
        record = check._record(check.sentences[1], [Heard("welcome", check.clock(), check.clock() + 0.4)],
                               check.clock(), check.clock() + 1.0)
        response = await server._handle_subtitles(FakeRequest())
        assert response.status == 200 and "subtitles_" in response.headers["Content-Disposition"]
        assert response.body.decode().startswith("1\n00:00:00,000 --> ") and record["words"]
        state = body(await server._handle_line_check(FakeRequest()))
        assert "words" not in state["results"][0]       # times stay off the screens


class TestTakeAudio:
    """Each take's sound is kept beside the logs, to play back in the remote."""

    async def test_each_take_keeps_its_sound(self, tmp_path):
        rig = Rig(tmp_path, FakeClient())
        rig.say("right")
        await rig.read(1, LINE_1)
        await rig.settle()
        take = rig.check.results[0]
        path = rig.check.audio_file(take["id"])
        assert path is not None and path.parent.name.startswith("audio_") and path.name == "take_0001.wav"
        assert take["audio"] == f"{path.parent.name}/take_0001.wav"
        with wave.open(str(path)) as sound:
            assert sound.getframerate() == 16000 and sound.getnchannels() == 1
            # From the ad-lib to just past the last word: the same clip that went online
            assert sound.getnframes() / 16000 == pytest.approx(0.3 + 1.5 + 0.375, abs=0.03)
        # Playback starts just before the first word, here the ad-lib before the in-point
        shown = public(take)
        assert shown["audioFrom"] == 0.0 and "words" not in shown
        assert rig.check.audio_file(99) is None

    async def test_playback_skips_a_long_silence_before_the_line(self, tmp_path):
        rig = Rig(tmp_path, FakeClient())
        rig.online.tape.add(pcm(5.0), rig.now + 5.0)
        rig.now += 5.0
        await rig.read(1, LINE_1)
        await rig.settle()
        assert public(rig.check.results[0])["audioFrom"] == pytest.approx(5.0 - 0.25, abs=0.05)

    async def test_sound_is_kept_without_the_online_transcript(self, tmp_path):
        client = FakeClient()
        rig = Rig(tmp_path, client)
        rig.online.configure({"enabled": False})
        assert not rig.online.active and rig.check.wants_audio
        await rig.read(1, LINE_1)
        await rig.settle()
        await rig.online.drain()
        take = rig.check.results[0]
        assert take["audio"] and take["online"] == "" and client.tries == []

    async def test_it_can_be_switched_off(self, tmp_path):
        client = FakeClient()
        rig = Rig(tmp_path, client)
        rig.check.configure({"enabled": True, "keep_audio": False})
        assert rig.check.wants_audio                    # the online transcript still needs the tape
        await rig.read(1, LINE_1)
        await rig.settle()
        await rig.online.drain()
        take = rig.check.results[0]
        assert take["audio"] == "" and take["online"] == "done"
        assert not list((tmp_path / "takes").glob("audio_*"))
        rig.online.configure({"enabled": False})
        assert not rig.check.wants_audio

    async def test_the_takes_to_use_play_end_to_end(self, tmp_path):
        """The timeline: each line's take in script order, with its waveform and word times."""
        said = ("Welcome back to the channel.",
                [("Welcome", 100, 400), ("back", 400, 700), ("to", 700, 800),
                 ("the", 800, 900), ("channel.", 900, 1500)])
        client = FakeClient(("Today.", []), said, said)     # one answer for each take sent
        rig = Rig(tmp_path, client)
        assert rig.check.timeline() == {"rate": 25, "segments": []}
        await rig.read(2, "today we are looking at the new camera")
        await rig.settle()
        rig.check.on_manual_jump()
        rig.now += 2
        rig.online.tape.add(pcm(2.0), rig.now)
        for _ in range(2):                              # line 1 twice: the second is the one to use
            await rig.read(1, LINE_1)
            await rig.settle()
            rig.check.on_manual_jump()
            rig.now += 2
            rig.online.tape.add(pcm(2.0, value=900), rig.now)
        await rig.online.drain()
        timeline = rig.check.timeline()
        first, second = timeline["segments"]
        assert (first["sentence"], first["take"], second["sentence"]) == (1, 2, 2)     # script order
        take = rig.check.results[2]
        assert first["id"] == take["id"] and first["audio"] == take["audio"]
        assert first["from"] == public(take)["audioFrom"]
        assert first["length"] == pytest.approx(take["audioLength"] - first["from"], abs=0.01)
        # A reading for every 1/25 s of the piece, and the words as times into it
        assert len(first["peaks"]) == pytest.approx(first["length"] * 25, abs=2)
        assert max(first["peaks"]) <= 255 and len(first["words"]) == 5
        assert first["from"] == 0.0 and first["words"][0] == pytest.approx([0.1, 0.4], abs=0.02)
        assert first["words"][-1][1] <= first["length"]
        # A take ruled out leaves the timeline for the one before
        await rig.check.rate("ng", take["id"])
        assert rig.check.timeline()["segments"][0]["take"] == 1

    async def test_the_timeline_route(self, server):
        paths = {(r.method, r.resource.canonical) for r in server.app.router.routes()}
        assert ("GET", "/line-check/timeline") in paths
        response = await server._handle_timeline(FakeRequest())
        assert body(response) == {"rate": 25, "segments": []}

    def test_old_sessions_make_room(self, tmp_path):
        """Whole sessions go, oldest first, and never the one in hand."""
        for day in ("01", "02", "03"):
            folder = tmp_path / f"audio_2026-12-{day}_10-00-00"
            folder.mkdir()
            (folder / "take_0001.wav").write_bytes(bytes(600_000))
        (tmp_path / "cutlist_2026-12-01_10-00-00.csv").write_text("kept")
        current = tmp_path / "audio_2026-12-01_10-00-00"
        assert prune_audio(tmp_path, 0) == [] and prune_audio(tmp_path, 5) == []
        for folder in tmp_path.glob("audio_*"):
            when = datetime.strptime(folder.name[6:], "%Y-%m-%d_%H-%M-%S").timestamp()
            os.utime(folder / "take_0001.wav", (when, when))
        sent = {f"2026-12-{day}_10-00-00": when + 60 for day in ("01", "02", "03")}
        sent = {s: datetime.strptime(s, "%Y-%m-%d_%H-%M-%S").timestamp() + 60 for s in sent}
        gone = prune_audio(tmp_path, 1.3, keep=current, sent=sent, now=when + 30 * 86400)
        assert [p.name for p in gone] == ["audio_2026-12-02_10-00-00"]
        assert sorted(p.name for p in tmp_path.glob("audio_*")) == [
            "audio_2026-12-01_10-00-00", "audio_2026-12-03_10-00-00"]
        assert (tmp_path / "cutlist_2026-12-01_10-00-00.csv").exists()

    async def test_the_remote_can_fetch_a_takes_sound(self, server, tmp_path):
        class Asked:
            def __init__(self, take):
                self.match_info = {"id": take}
        paths = {(r.method, r.resource.canonical) for r in server.app.router.routes()}
        assert ("GET", "/line-check/audio/{id}") in paths
        check = server.line_check
        check.set_script(render_script_with_word_indices(SCRIPT)[2], SCRIPT)
        check.start_session()
        record = check._record(check.sentences[1], [], check.clock(), check.clock() + 1.0)
        assert (await server._handle_take_audio(Asked("1"))).status == 404      # none kept yet
        check._keep_audio(record, pcm(1.0), 16000, 0.2)
        response = await server._handle_take_audio(Asked("1"))
        assert isinstance(response, web.FileResponse) and response.headers["Cache-Control"] == "no-cache"
        for bad in ("2", "nonsense", "../../etc/passwd"):
            assert (await server._handle_take_audio(Asked(bad))).status == 404
        # A record can't point outside the takes folder
        record["audio"] = "../speech-key"
        (tmp_path / "speech-key").write_text("secret")
        assert check.audio_file(1) is None
        state = body(await server._handle_line_check_save(FakeRequest({"keep_audio": False})))
        assert state["keep_audio"] is False


class TestTrimming:
    """Words deleted from a take's transcript are cut from its sound, the subtitles and the edit."""

    SAID = ("So, um, welcome back to the channel.",
            [("So,", 100, 300), ("um,", 400, 700), ("welcome", 1000, 1300), ("back", 1300, 1500),
             ("to", 1500, 1600), ("the", 1600, 1700), ("channel.", 1700, 2200)])

    async def one_take(self, tmp_path) -> Rig:
        rig = Rig(tmp_path, FakeClient(self.SAID))
        rig.say("so um")
        await rig.read(1, LINE_1)
        await rig.settle()
        await rig.online.drain()
        return rig

    def test_the_pieces_that_stay(self):
        take = {"duration": 2.0, "words": [["a", 0, 300], ["b", 400, 700], ["c", 1000, 1300], ["d", 1400, 2000]]}
        assert kept_spans(take) == [(0.0, 2.0, [0, 1, 2, 3])]             # nothing cut: in to out
        take["cut"] = [1]
        # A little either side of the words kept, never past half way to a cut word
        assert kept_spans(take) == [(0.0, 0.35, [0]), (0.92, 2.08, [2, 3])]
        closed = trimmed(take)
        assert closed["duration"] == pytest.approx(0.35 + 1.16)
        assert closed["words"][1] == ["c", 430, 730]            # moved up to where the cut closed
        take["cut"] = [0, 1, 2, 3]
        assert kept_spans(take) == [] and trimmed(take)["duration"] == 0

    async def test_cutting_words_out_of_a_take(self, tmp_path):
        rig = await self.one_take(tmp_path)
        take = rig.check.results[0]
        assert public(take)["wordCount"] == 7 and rig.check.lines()[0]["retake"] is False
        whole = rig.check.timeline()["segments"]
        assert len(whole) == 1 and (whole[0]["skip"], whole[0]["total"]) == (0, 7)
        assert await rig.check.trim(take["id"], [1, 0, 99, "x"]) is take      # "So, um," goes
        assert take["cut"] == [0, 1] and rig.sent[-1]["type"] == "line_updated"
        assert rig.sent[-1]["line"]["cut"] == [0, 1]
        # It is still the take, and no retake is asked for
        line = rig.check.lines()[0]
        assert line["best"] is take and line["retake"] is False
        (piece,) = rig.check.timeline()["segments"]
        assert piece["from"] > whole[0]["from"] + 0.5 and len(piece["words"]) == 5
        assert (piece["skip"], piece["total"]) == (0, 5) and piece["words"][0][0] == pytest.approx(0.08, abs=0.02)
        srt = rig.check.subtitles()
        assert "welcome back to the channel." in srt and "um" not in srt and srt.startswith("1" + chr(10) + "00:00:00,0")
        assert "-" in rig.check.cutlist_rows()[1][9]                       # the piece to keep, as timecodes
        # A cut in the middle makes two pieces of the one take
        await rig.check.trim(take["id"], [0, 1, 4, 5])
        first, second = rig.check.timeline()["segments"]
        assert first["id"] == second["id"] and (first["skip"], second["skip"], second["total"]) == (0, 2, 3)
        assert second["from"] >= first["from"] + first["length"]
        assert rig.check.cutlist_rows()[1][9].count(";") == 1
        # An empty list puts everything back
        await rig.check.trim(take["id"], [])
        assert rig.check.timeline()["segments"] == whole and rig.check.cutlist_rows()[1][9] == ""
        assert await rig.check.trim(99, [0]) is None

    def test_a_subtitle_never_runs_into_the_next_takes_first(self):
        """The last subtitle of a take lingers; the next take's first word cuts it short."""
        from autocue import subtitles
        srt = subtitles.srt([
            {"duration": 1.0, "words": [["One", 0, 400], ["two.", 400, 1000]]},
            {"duration": 1.0, "words": [["Three", 0, 400], ["four.", 400, 900]]}])
        first, second = [block.split(chr(10))[1] for block in srt.split(chr(10) + chr(10))]
        assert first.endswith("--> 00:00:01,000") and second.startswith("00:00:01,000 -->")

    def test_a_long_silence_in_a_take_is_cut_short(self):
        """The reader stops to think mid-line: the middle of that silence goes, a natural pause stays."""
        take = {"duration": 6.0, "words": [["a", 0, 300], ["b", 400, 700], ["c", 1500, 1800],   # 0.8 s: cadence
                                           ["d", 4800, 5100], ["e", 5200, 6000]]}           # 3 s: thinking
        assert kept_spans(take) == [(0.0, 6.0, [0, 1, 2, 3, 4])]            # off unless asked for
        assert kept_spans(take, 1.5) == [(0.0, 2.15, [0, 1, 2]), (4.45, 6.08, [3, 4])]
        closed = trimmed(take, kept_spans(take, 1.5))
        assert closed["duration"] == pytest.approx(6.08 - 2.3) and closed["words"][3] == ["d", 2500, 2800]
        assert kept_spans(take, 5.0) == [(0.0, 6.0, [0, 1, 2, 3, 4])]       # not long enough to count
        # Sound in the gap (something the recogniser missed): left alone
        assert kept_spans(take, 1.5, lambda a, b: False) == [(0.0, 6.0, [0, 1, 2, 3, 4])]
        asked = []
        kept_spans(take, 1.5, lambda a, b: asked.append((a, b)) or True)
        assert asked == [(pytest.approx(2.15), pytest.approx(4.45))]
        # Next to a word that was cut, the cut decides
        take["cut"] = [3]
        assert [s[2] for s in kept_spans(take, 1.5)] == [[0, 1, 2], [4]]

    async def test_silences_are_judged_by_the_takes_own_sound(self, tmp_path):
        """A gap is only cut where the recording is quiet there, and the setting switches it off."""
        said = ("Welcome back to the channel.",
                [("Welcome", 0, 300), ("back", 300, 500), ("to", 3000, 3100), ("the", 3100, 3200),
                 ("channel.", 3200, 3700)])
        rig = Rig(tmp_path, FakeClient(said))
        await rig.read(1, LINE_1)
        await rig.settle()
        await rig.online.drain()
        take = rig.check.results[0]
        loud = list(rig.check._peaks[take["id"]])
        lead = take["audioLead"]
        quiet = [0 if lead + 0.6 < k / 25 < lead + 2.9 else 200 for k in range(len(loud) + 80)]
        rig.check._peaks[take["id"]] = quiet
        take["audioLength"] = 6.0           # as if the recording ran on that long
        assert len(rig.check.timeline()["segments"]) == 1                # off until it is asked for
        rig.check.configure({"enabled": True, "shorten_pauses": 1.5})
        first, second = rig.check.timeline()["segments"]
        assert first["id"] == second["id"] and (first["skip"], second["skip"]) == (0, 2)
        assert second["from"] - (first["from"] + first["length"]) == pytest.approx(2.5 - 0.7, abs=0.05)
        assert ";" in rig.check.cutlist_rows()[1][9]
        rig.check._peaks[take["id"]] = [200] * len(quiet)                # speech all through
        assert len(rig.check.timeline()["segments"]) == 1
        rig.check._peaks[take["id"]] = quiet
        rig.check.configure({"enabled": True, "shorten_pauses": 0})
        assert len(rig.check.timeline()["segments"]) == 1

    def test_the_cut_that_makes_a_take_say_a_line(self):
        take = {"words": [[w, 0, 0] for w in "and a major environment- and a major environmental milestone".split()]}
        # A word said twice is kept where it was said last
        assert fit_cut(take, "And a major environmental milestone.") == [0, 1, 2, 3]
        assert fit_cut(take, "a major milestone") == [0, 1, 2, 3, 4, 7]
        assert fit_cut(take, "and a minor milestone") is None       # a new word: cutting can't do it
        assert fit_cut(take, "") is None
        # With the second "and a major" cut already, the first is the one to keep
        assert fit_cut(take, "and a major environmental milestone", [4, 5, 6]) == [3, 4, 5, 6]
        assert fit_cut(take, "and a major environmental milestone", [7]) is None
        assert fit_cut(take, "and environmental milestone", [4, 5, 6]) == [1, 2, 3, 4, 5, 6]

    async def test_a_line_shortened_to_what_was_said_trims_the_take(self, tmp_path):
        """Words deleted from the script line itself: no retake, the take loses them too."""
        rig = await self.one_take(tmp_path)
        take = rig.check.results[0]
        rig.edit(SCRIPT.replace("Welcome back to the channel.", "Welcome back."))
        assert take["cut"] == [0, 1, 4, 5, 6] and "cutByHand" not in take
        line = rig.check.lines()[0]
        assert line["best"] is take and line["retake"] is False
        assert "Welcome back" not in rig.check.subtitles() and "welcome back" in rig.check.subtitles()
        assert rig.check.cutlist_rows()[1][7] == "welcome back"
        # Asking for the words back changes nothing while the script leaves them out
        await rig.check.trim(take["id"], [])
        assert take["cut"] == [0, 1, 4, 5, 6] and take["cutByHand"] == []
        # Reworded with a word that was never said: that does want a retake
        rig.edit(SCRIPT.replace("Welcome back to the channel.", "Welcome home."))
        assert rig.check.lines()[0]["retake"] is True
        # Put back as it was: the words come back
        rig.edit(SCRIPT)
        assert take["cut"] == [] and rig.check.lines()[0]["retake"] is False
        # Words cut by hand stay cut whatever the script does
        await rig.check.trim(take["id"], [0, 1])
        rig.edit(SCRIPT.replace("Welcome back to the channel.", "Welcome back to the channel!"))
        assert take["cut"] == [0, 1]
        rig.edit(SCRIPT.replace("Welcome back to the channel.", "Welcome to the channel!"))
        assert take["cut"] == [0, 1, 3] and take["cutByHand"] == [0, 1]
        assert rig.check.lines()[0]["retake"] is False

    async def test_the_edit_for_premiere_or_resolve(self, tmp_path):
        import xml.etree.ElementTree as ET
        rig = await self.one_take(tmp_path)
        take = rig.check.results[0]
        await rig.check.trim(take["id"], [0, 1, 4, 5])
        tree = ET.fromstring(rig.check.edit_xml().split("<!DOCTYPE xmeml>")[1])
        sequence = tree.find("sequence")
        assert tree.tag == "xmeml" and sequence.find("rate/timebase").text == "25"
        clips = sequence.findall("media/audio/track/clipitem")
        assert len(clips) == 2
        # End to end on the timeline, each pointing into the take's sound file
        assert clips[0].find("start").text == "0" and clips[1].find("start").text == clips[0].find("end").text
        assert int(clips[1].find("in").text) > int(clips[0].find("out").text)
        assert clips[0].find("file/pathurl").text == "take_0001.wav"
        assert clips[1].find("file").attrib["id"] == clips[0].find("file").attrib["id"]
        assert clips[0].find("file/timecode/string").text.count(":") == 3
        assert sequence.find("duration").text == clips[1].find("end").text
        assert [p.name for p in rig.check.edit_files()] == ["take_0001.wav"]
        # The subtitles that go with it are timed to the edit: each piece from where the last ended
        frames = [int(c.find(tag).text) for c in clips for tag in ("start", "end", "in")]
        srt = rig.check.edit_subtitles()
        assert "welcome back" in srt and "channel." in srt and "um" not in srt
        first_cue = srt.split(chr(10))[1]
        assert first_cue.startswith("00:00:00,") and frames[0] == 0
        second = [b for b in srt.split(chr(10) + chr(10)) if "channel." in b][0].split(chr(10))[1]
        seconds = int(second[6:8]) + int(second[9:12]) / 1000
        assert frames[1] / 25 <= seconds < frames[4] / 25       # inside the second clip

    async def test_the_edit_downloads_as_one_zip(self, server):
        import zipfile
        assert (await server._handle_edit_zip(FakeRequest())).status == 404
        check = server.line_check
        check.set_script(render_script_with_word_indices(SCRIPT)[2], SCRIPT)
        check.start_session()
        now = check.clock()
        record = check._record(check.sentences[1], [Heard("welcome", now, now + 0.4)], now, now + 1.0)
        check._keep_audio(record, pcm(1.0), 16000, 0.0)
        response = await server._handle_edit_zip(FakeRequest())
        assert response.status == 200 and response.headers["Content-Type"] == "application/zip"
        names = zipfile.ZipFile(response._path).namelist()
        # The edit, its sound, and what a sync with the cameras goes by: the session, the takes, the cuts as numbers
        assert sorted(n.rsplit(".", 1)[1] for n in names) == ["csv", "json", "json", "jsonl", "srt", "wav", "xml"]
        # The remote's message cuts the word
        await server._on_trim_take_message(None, {"id": record["id"], "cut": [0]})
        assert record["cut"] == [0]
        await server._on_trim_take_message(None, {"id": "1", "cut": "all"})     # nonsense is ignored
        assert record["cut"] == [0]


class TestMaster:
    """The mic is kept whole from Start to Stop; a take is a place in that recording."""

    def tape(self, check, seconds=6.0, before=1.0):
        """A run's master that began `before` the present moment, with a ramp in it to tell where one is."""
        import numpy as np
        from autocue.audio import MasterTape
        now = check.clock()
        tape = MasterTape(check.master_path(), 48000, 2, np.float32, 1)
        for n in range(round(seconds * 10)):
            block = np.zeros((4800, 2), dtype=np.float32)
            block[:, 0] = (n * 4800 + np.arange(4800)) / 480000        # channel 1: its own place, in tenths of a second / 10
            block[:, 1] = 9.0                                           # channel 2 is not the mic
            tape.add(now - before + (n + 1) * 0.1, block.tobytes())
        return tape, now

    @pytest.mark.parametrize("bits, size", [(32, 4), (24, 3), (16, 2)])
    def test_the_quality_is_a_choice(self, tmp_path, bits, size):
        import numpy as np
        from autocue.audio import MasterTape
        from autocue.wavs import pad_wav, read_wav, wav_header, wav_info
        tape = MasterTape(tmp_path / "run.wav", 48000, 1, np.float32, None, bits)
        wave_ = (np.sin(np.arange(48000) / 20.0) * 0.5).astype(np.float32)
        tape.add(1.0, wave_.tobytes())
        tape.add(1.1, np.array([2.0, -2.0], dtype=np.float32).tobytes())    # over full scale: kept in float, held at the top otherwise
        assert tape.close() == pytest.approx(1.0, abs=0.001) and tape.bits == bits
        raw = (tmp_path / "run.wav").read_bytes()
        assert len(raw) == len(wav_header(48000, 48002, 1, bits)) + 48002 * size
        rate, sound = read_wav(tmp_path / "run.wav")
        assert rate == 48000 and np.abs(sound[:48000] - wave_).max() < (1e-7 if bits != 16 else 2e-5)
        assert sound[-2] == pytest.approx(2.0 if bits == 32 else 1.0, abs=1e-4)
        # A copy with silence before it is of the same kind, and the sound the same
        pad_wav(tmp_path / "run.wav", tmp_path / "padded.wav", 0.01)
        assert wav_info(tmp_path / "padded.wav")[1] == pytest.approx(48482 / 48000)
        again = read_wav(tmp_path / "padded.wav")[1]
        assert not again[:480].any() and np.array_equal(again[480:], sound)
        assert len((tmp_path / "padded.wav").read_bytes()) == len(raw) + 480 * size

    async def test_the_quality_is_saved_and_shown(self, tmp_path, monkeypatch):
        import autocue.server as srv
        saved = {"line_check": {}}
        monkeypatch.setattr(srv, "load_config", lambda: {"line_check": dict(saved["line_check"])})
        monkeypatch.setattr(srv, "save_config", lambda c: saved.update(c) or True)
        server = srv.WebServer(takes_dir=str(tmp_path))

        class Asked:
            def __init__(self, body): self.body = body
            async def json(self): return self.body
        async def quiet(*a, **k): return srv.web.json_response({})
        monkeypatch.setattr(server, "_line_check_changed", quiet)
        await server._handle_line_check_save(Asked({"audio_bits": 24}))
        assert saved["line_check"]["audio_bits"] == 24 and server.line_check.state()["audio_bits"] == 24
        await server._handle_line_check_save(Asked({"audio_bits": 12}))
        assert server.line_check.settings["audio_bits"] == 24
        page = (Path(srv.__file__).parent / "static" / "remote.html").read_text(encoding="utf-8")
        assert 'id="lc-bits"' in page and "audio_bits" in page

    def test_a_master_is_a_float_wav_and_knows_where_a_moment_is(self, tmp_path):
        import numpy as np
        from autocue.audio import MasterTape
        from autocue.wavs import read_wav, wav_info
        tape = MasterTape(tmp_path / "a" / "run.wav", 48000, 1, np.int16, None)
        for n in range(20):
            tape.add(100.0 + (n + 1) * 0.1, (np.full(4800, n * 1000, dtype=np.int16)).tobytes())
        assert tape.close() == 2.0 and tape.began == pytest.approx(100.0)
        assert tape.position(100.75) == pytest.approx(0.75) and tape.position(50.0) is None
        assert wav_info(tmp_path / "a" / "run.wav") == (48000, 2.0)
        rate, sound = read_wav(tmp_path / "a" / "run.wav", 1.0, 0.5)
        assert rate == 48000 and len(sound) == 24000 and sound[0] == pytest.approx(10000 / 32768) and sound.dtype == np.float32
        head = (tmp_path / "a" / "run.wav").read_bytes()[:40]
        assert head[20:22] == b"\x03\x00" and head[34:36] == b"\x20\x00"        # float, 32 bits
        # The other kinds are read too: 16 and 24-bit whole numbers
        (tmp_path / "s.wav").write_bytes(wav_bytes(pcm(0.5, value=16384), 16000))
        assert read_wav(tmp_path / "s.wav")[1][0] == pytest.approx(0.5)
        import struct
        three = (b"RIFF" + struct.pack("<I", 36 + 6) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, 48000, 144000, 3, 24)
                 + b"data" + struct.pack("<I", 6) + b"\x00\x00\x40" + b"\x00\x00\xc0")
        (tmp_path / "t.wav").write_bytes(three)
        assert list(read_wav(tmp_path / "t.wav")[1]) == [0.5, -0.5]

    async def test_a_take_is_a_place_in_the_run_and_the_edit_cuts_into_it(self, server):
        import zipfile
        from autocue.wavs import read_wav
        check = server.line_check
        check.set_script(render_script_with_word_indices(SCRIPT)[2], SCRIPT)
        check.start_session()
        tape, now = self.tape(check)
        check.begin_master(tape)
        tape.close()
        record = check._record(check.sentences[1], [Heard("welcome", now + 0.2, now + 0.6)], now + 0.2, now + 1.2)
        check._keep_audio(record, pcm(1.4), 16000, 0.2, now)       # its own file begins at `now`: a second into the run
        assert record["master"].endswith(tape.path.name) and record["masterAt"] == pytest.approx(1.0, abs=0.002)
        check.end_master()
        assert check.masters[0]["seconds"] == 6.0 and check.masters[0]["rate"] == 48000
        saved = json.loads((check.out_dir / f"session_{check.stamp}.json").read_text(encoding="utf-8"))
        assert saved["masters"] == check.masters
        # The sound at the take's in-point is the run's sound a second in (channel 1 only: the mic)
        assert read_wav(tape.path, record["masterAt"], 0.01)[1][0] == pytest.approx(0.1, abs=0.001)
        # The edit is over the run's file, at full depth, and long enough to pull either end out
        xml = check.edit_xml()
        assert tape.path.name in xml and "take_0001.wav" not in xml and "<depth>32</depth>" in xml
        assert "<duration>150</duration>" in xml and "<samplerate>48000</samplerate>" in xml
        first = int(re.search(r"<in>(\d+)</in>", xml).group(1))
        cut = check.edit_pieces()
        assert first == round((1.0 + cut[0]["start"]) * 25) and cut[0]["take"] == record["id"]
        assert check.edit_files() == [tape.path]
        names = zipfile.ZipFile((await server._handle_edit_zip(FakeRequest()))._path).namelist()
        assert tape.path.name in names and "take_0001.wav" not in names and f"edit_{check.stamp}.json" in names
        # Opened again later, the takes still know their run
        stamp = check.stamp
        check.close()
        assert check.adopt(stamp) and check.masters[0]["file"] == record["master"] and tape.path.name in check.edit_xml()

    async def test_a_run_with_no_take_in_it_is_kept(self, server):
        check = server.line_check
        check.set_script(render_script_with_word_indices(SCRIPT)[2], SCRIPT)
        check.start_session()
        tape, _ = self.tape(check)
        check.begin_master(tape)
        tape.close()
        check.end_master()
        assert tape.path.is_file() and len(check.masters) == 1 and check.master is None
        assert "nothing heard" in check.recordings()[0]["name"]


class TestTidy:
    """Claude goes through the read and cuts what was said twice, keeping the last go."""

    SAID = ("We're tracking stories on AI. We're tracking stories on artificial intelligence.",
            [("We're", 0, 200), ("tracking", 200, 500), ("stories", 500, 800), ("on", 800, 900), ("AI.", 900, 1200),
             ("We're", 1500, 1700), ("tracking", 1700, 2000), ("stories", 2000, 2300), ("on", 2300, 2400),
             ("artificial", 2400, 2900), ("intelligence.", 2900, 3500)])

    def claude(self, answer=None, error=None):
        from types import SimpleNamespace
        from autocue.director import Director
        asked = []

        class Messages:
            async def create(self, **kwargs):
                asked.append(kwargs)
                if error:
                    raise error
                return SimpleNamespace(stop_reason="end_turn", content=[
                    SimpleNamespace(type="text", text=json.dumps(answer))])
        return Director(key_file=Path("no-such-key"), client=SimpleNamespace(messages=Messages())), asked

    async def a_read(self, tmp_path, said=None):
        rig = Rig(tmp_path, FakeClient(said or self.SAID))
        await rig.read(1, LINE_1)
        await rig.settle()
        await rig.online.drain()
        return rig

    async def test_the_repeated_start_is_cut_and_the_last_go_kept(self, tmp_path):
        rig = await self.a_read(tmp_path)
        take = rig.check.results[0]
        take.pop("cutGoes", None)
        # Stand the take back up as it came, both goes in it (the rule that trims a restart is not on trial here)
        take["words"] = [[w, a, b] for w, a, b in self.SAID[1]]
        take["heard"] = self.SAID[0]
        rig.check.director, asked = self.claude({"cut": [0, 1, 2, 3, 4], "reason": "first go cut"})
        done = await rig.check.tidy()
        assert done == {"asked": 1, "lines": 1, "words": 5, "failed": 0, "rough": 0, "error": ""}
        assert take["cut"] == [0, 1, 2, 3, 4] == take["cutByHand"] and take["tidied"]
        assert "artificial intelligence." in rig.check.cutlist_rows()[1][7]
        assert "AI." not in rig.check.subtitles()
        # What was asked: the line, the numbered words, the best model, with the script as context
        (request,) = asked
        question = json.loads(request["messages"][0]["content"])
        assert question["line_as_scripted"].lower().startswith("welcome back")
        assert question["words_said"][4] == {"n": 4, "word": "AI."} and len(question["words_said"]) == 11
        assert request["model"] == "claude-opus-5-5" and request["thinking"] == {"type": "adaptive"}
        assert "Welcome back to the channel" in request["system"][1]["text"]
        # Asked once: a second pass leaves the line be
        assert (await rig.check.tidy())["asked"] == 0 and len(asked) == 1
        # And the scissors put the words back, as for a cut made by hand
        await rig.check.trim(take["id"], [])
        assert take["cut"] == []

    async def test_it_tidies_by_itself_when_asked_to(self, tmp_path):
        """With the setting on, a line is tidied a moment after its accurate words arrive."""
        said = ("So, um, welcome back to the channel.",
                [("So,", 100, 300), ("um,", 400, 700), ("welcome", 1000, 1300), ("back", 1300, 1500),
                 ("to", 1500, 1600), ("the", 1600, 1700), ("channel.", 1700, 2200)])
        rig = Rig(tmp_path, FakeClient(said))
        rig.check.configure({"enabled": True, "auto_tidy": True})
        rig.check.tidy_wait = 0.0
        rig.check.director, asked = self.claude({"cut": [0, 1], "reason": "lead-in"})
        rig.say("so um")
        await rig.read(1, LINE_1)
        await rig.settle()
        await rig.online.drain()
        for _ in range(20):
            await asyncio.sleep(0.01)
        take = rig.check.results[0]
        assert len(asked) == 1 and take["cut"] == [0, 1] and take["tidied"]
        assert rig.sent[-1]["type"] == "line_updated" and rig.sent[-1]["line"]["cut"] == [0, 1]

    async def test_it_does_not_tidy_by_itself_unless_asked(self, tmp_path):
        rig = await self.a_read(tmp_path)
        assert rig.check._tidy_task is None and rig.check.settings["auto_tidy"] is False

    async def test_a_line_said_as_written_is_not_asked_about(self, tmp_path):
        rig = await self.a_read(tmp_path, ("Welcome back to the channel.",
                                           [("Welcome", 0, 300), ("back", 300, 500), ("to", 500, 600),
                                            ("the", 600, 700), ("channel.", 700, 1200)]))
        rig.check.director, asked = self.claude({"cut": [], "reason": ""})
        assert (await rig.check.tidy())["asked"] == 0 and asked == []

    async def test_a_bad_answer_or_no_answer_cuts_nothing(self, tmp_path):
        rig = await self.a_read(tmp_path)
        take = rig.check.results[0]
        take["words"] = [[w, a, b] for w, a, b in self.SAID[1]]
        take.pop("cut", None)
        rig.check.director, _ = self.claude({"cut": list(range(11)), "reason": "all of it"})
        done = await rig.check.tidy()
        assert (done["lines"], done["failed"]) == (0, 1) and "whole line" in done["error"]
        assert not take.get("cut") and "tidied" not in take
        rig.check.director, _ = self.claude(error=ConnectionError("down"))
        done = await rig.check.tidy()
        assert done["failed"] == 1 and done["error"] and not take.get("cut")
        # Numbers that are not words of the line are ignored
        rig.check.director, _ = self.claude({"cut": [0, 99, -1, True, "2"], "reason": ""})
        await rig.check.tidy()
        assert take["cut"] == [0]

    async def test_rough_words_are_not_cut_by(self, tmp_path):
        rig = Rig(tmp_path, FakeClient(None))            # the online transcript failed
        rig.say("so um")
        await rig.read(1, LINE_1)
        await rig.settle()
        await rig.online.drain()
        rig.check.director, asked = self.claude({"cut": [0], "reason": ""})
        done = await rig.check.tidy()
        assert (done["asked"], done["rough"]) == (0, 1) and asked == []

    async def test_tidying_by_itself_is_a_setting(self, server):
        response = await server._handle_line_check_save(FakeRequest({"auto_tidy": True}))
        assert json.loads(response.body)["auto_tidy"] is True and server.line_check.settings["auto_tidy"] is True

    async def test_the_route_wants_a_key(self, server):
        from autocue.director import Director
        server.line_check.director = Director(key_file=server.line_check.out_dir / "no-key")
        response = await server._handle_tidy(FakeRequest())
        assert response.status == 400 and "key" in json.loads(response.body)["error"]
        page = (await server._handle_remote(None)).text
        assert 'id="tidy-btn"' in page and "/line-check/tidy" in page and 'id="lc-key-save"' in page
