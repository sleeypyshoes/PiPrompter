"""
Comparing how hard a recording's sound is cleaned before choosing (the user,
2026-12-22): samples of the recording itself at each strength, equally
loud; only the choice does anything to the recording, and only to that
one; and AI Enhance says what it costs before it is sent.
"""

import asyncio
import json
import shutil

import numpy as np
import pytest

from autocue import samples as sm
from autocue.cleaning import NOISE_LEVELS, clean_path, is_clean, note_path, sound_of
from autocue.enhance import credit_needed, enhanced_path
from autocue.wavs import read_wav, wav_header, wav_info
from tests.test_clean_check import Ask, talk, write
from tests.test_clean_check import one as one  # noqa: F401 - the fixture
from tests.test_recorder import body
from tests.test_recorder import server as server  # noqa: F401 - the fixture

RATE = 16000


async def until(true, most=8.0):
    for _ in range(int(most / 0.02)):
        if true():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("it never came")


def long_run(path, seconds=60.0, talk_from=30.0):
    """Quiet, then speech with pauses from `talk_from` for 20 seconds, then quiet."""
    x = np.random.default_rng(2).normal(0, 0.0005, int(seconds * RATE)).astype(np.float32)
    a, b = int(talk_from * RATE), int((talk_from + 20) * RATE)
    x[a:b] += 0.1 * np.sin(np.arange(b - a) * 2 * np.pi * 300 / RATE).astype(np.float32) * (np.arange(b - a) // RATE % 4 < 3)
    return write(path, x)


class TestTheStretch:
    def test_it_is_where_the_talking_is(self, tmp_path):
        at = sm.best_stretch(long_run(tmp_path / "a.wav"), None)
        assert 29.0 <= at <= 36.0

    def test_by_the_words_if_they_are_known(self, tmp_path):
        words = [(5 + n * 0.5, 5.4 + n * 0.5) for n in range(30)]
        assert 4.5 <= sm.best_stretch(long_run(tmp_path / "a.wav"), words) <= 5.5

    def test_a_short_recording_is_heard_whole(self, tmp_path):
        assert sm.best_stretch(write(tmp_path / "a.wav", talk(8)), None) == 0.0

    def test_every_sample_is_as_loud_and_none_breaks_up(self):
        rng, t = np.random.default_rng(1), np.arange(5 * RATE) / RATE
        quiet, loud = 0.01 * np.sin(2 * np.pi * 300 * t), 0.5 * np.sin(2 * np.pi * 300 * t)
        spiky = quiet + (rng.random(len(t)) > 0.9999) * 0.3
        sounds = {k: v.astype(np.float32) for k, v in (("q", quiet), ("l", loud), ("s", spiky))}
        level = sm.matched(sounds, RATE)
        out = {k: sm.at_level(v, RATE, level) for k, v in sounds.items()}
        assert max(abs(sm.speech_db(x, RATE) - level) for x in out.values()) < 0.2
        assert max(float(np.abs(x).max()) for x in out.values()) <= 0.951

    def test_silence_is_left_alone(self):
        still = np.zeros(RATE, np.float32)
        assert not sm.at_level(still, RATE, sm.matched({"a": still}, RATE)).any()


@pytest.fixture
async def ready(one, monkeypatch):  # noqa: F811
    """The recording, a pretend cleaner that notes what it was asked, and nothing going on."""
    server, stamp, path = one  # noqa: F811
    monkeypatch.setattr("autocue.server.save_config", lambda c: True)
    monkeypatch.setattr(shutil, "which", lambda name, *a, **k: "/usr/bin/" + str(name))
    asked = []

    async def pretend(src, dst, settings, tell=None, **more):
        rate, x = read_wav(src)
        asked.append({"src": src, "dst": dst, "settings": settings, "seconds": len(x) / rate, **more})
        for n in range(5):
            if tell:
                tell(n / 5, "Cleaning")
            await asyncio.sleep(0.01)
        write(dst, x * {"very_light": 0.9, "light": 0.7}.get(settings["noise"], 0.5), rate)
        return {"tones": [120.0], "breaths": {"at": []}}
    server.cleaning.cleaner = pretend
    server.samples.poll = 0.02
    server.pipeline.jobs[stamp]["stages"]["clean"].update(state="done", asked=False)
    yield server, stamp, path, asked
    await server.samples.stop()


async def compare(server, stamp, **more):  # noqa: F811
    r = await server._handle_samples_do(Ask({"do": "start", "stamp": stamp, **more}))
    assert r.status == 200, body(r)
    await until(lambda: server.samples.state().get("state") in ("ready", "failed"))
    return server.samples.state()


class TestTheSamples:
    async def test_one_at_each_strength_and_the_recording_is_not_touched(self, ready):
        server, stamp, path, asked = ready
        before = {p.name: p.read_bytes() for p in path.parent.iterdir() if p.is_file()}
        now = await compare(server, stamp)
        assert now["state"] == "ready" and now["have"] == ["raw", *sm.STRENGTHS], now
        assert [{k: a["settings"][k] for k in ("noise", "gaps")} for a in asked] == [NOISE_LEVELS[s] for s in sm.STRENGTHS]
        assert all(a["seconds"] <= sm.SECONDS for a in asked)
        for kind in now["have"]:
            assert (await server._handle_samples_audio(Ask(id=str(now["id"]), kind=kind))).status == 200
        assert before == {p.name: p.read_bytes() for p in path.parent.iterdir() if p.is_file()}
        assert "noise_level" not in server.pipeline.jobs[stamp]["facts"]

    async def test_the_engine_is_the_real_one_with_the_recordings_own_settings(self, ready):
        server, stamp, _, asked = ready
        server.cleaning.configure({}, {"eq": "warm"})
        await compare(server, stamp)
        assert {a["settings"]["eq"] for a in asked} == {"warm"} and all("tones" in a and "words" in a for a in asked)

    async def test_what_is_cleaned_already_is_cut_and_not_made(self, ready):
        server, stamp, path, asked = ready
        how = {**server.cleaning.settings, **NOISE_LEVELS["standard"]}
        note_path(path).write_text(json.dumps({"settings": sound_of(how), "size": path.stat().st_size, "report": {"tones": [61.0]}}))
        assert is_clean(path, how)
        now = await compare(server, stamp)
        assert [a["settings"]["noise"] for a in asked] == ["very_light", "light"] and "standard" in now["have"]
        assert all(a["tones"] == [61.0] for a in asked)        # the hums the whole clean found

    async def test_it_waits_for_the_pi_and_goes_on_after(self, ready):
        server, stamp, _, asked = ready
        clean = server.pipeline.jobs[stamp]["stages"]["clean"]
        clean["state"] = "running"
        await server._handle_samples_do(Ask({"do": "start", "stamp": stamp}))
        await asyncio.sleep(0.1)
        assert server.samples.state()["message"] == "Starts when the sound is cleaned" and not asked
        clean["state"] = "done"
        await until(lambda: server.samples.state()["state"] == "ready")

    async def test_a_read_stops_it_and_none_begins_during_one(self, ready):
        server, stamp, _, asked = ready
        gate = asyncio.Event()
        real, ended = server.cleaning.cleaner, []

        async def slow(*a, **k):
            try:
                await gate.wait()
            except asyncio.CancelledError:
                ended.append(1)
                raise
            return await real(*a, **k)
        server.cleaning.cleaner = slow
        await server._handle_samples_do(Ask({"do": "start", "stamp": stamp}))
        await until(lambda: server.samples.state()["state"] == "making")
        await asyncio.sleep(0.1)
        server.is_prompting = True
        await until(lambda: ended)
        await until(lambda: server.samples.state()["state"] == "waiting")
        assert (await server._handle_samples_do(Ask({"do": "start", "stamp": stamp}))).status == 409
        server.is_prompting = False
        gate.set()
        await until(lambda: server.samples.state()["state"] == "ready")

    async def test_called_off_nothing_is_left(self, ready):
        server, stamp, _, _ = ready
        now = await compare(server, stamp)
        assert list(server.samples.folder.iterdir())
        await server._handle_samples_do(Ask({"do": "stop", "id": now["id"] + 7}))       # another screen's, closing late
        assert server.samples.state()["state"] == "ready"
        await server._handle_samples_do(Ask({"do": "stop", "id": now["id"]}))
        assert server.samples.state() == {"state": "none"} and not server.samples.folder.exists()

    async def test_a_failure_is_said(self, ready):
        server, stamp, _, _ = ready

        async def broken(*a, **k):
            raise RuntimeError("ffmpeg: no room")
        server.cleaning.cleaner = broken
        now = await compare(server, stamp)
        assert now["state"] == "failed" and now["message"] == "ffmpeg: no room"

    async def test_an_enhanced_clean_joins_when_it_is_back(self, ready):
        server, stamp, path, _ = ready
        await compare(server, stamp)
        rate, x = read_wav(path)
        write(enhanced_path(path), x * 0.3, rate)
        now = body(await server._handle_samples(Ask()))
        assert now["have"][-1] == "enhanced"
        at = [sm.speech_db(read_wav(server.samples.file(k))[1], rate) for k in now["have"]]
        assert max(at) - min(at) < 0.5

    async def test_nothing_to_compare(self, ready):
        server, stamp, _, _ = ready
        assert (await server._handle_samples_do(Ask({"do": "start", "stamp": "2001-01-01_00-00-00"}))).status == 404
        assert (await server._handle_samples_do(Ask({"do": "start", "stamp": stamp, "run": 9}))).status == 409
        assert (await server._handle_samples_do(Ask({"do": "dance"}))).status == 400


class TestTheChoice:
    async def use(self, server, stamp, kind):  # noqa: F811
        return await server._handle_recording_sound_do(Ask({"do": "use", "kind": kind}, stamp=stamp))

    async def test_a_strength_cleans_this_recording_only(self, ready):
        server, stamp, _, _ = ready
        before = dict(server.cleaning.settings)
        d = body(await self.use(server, stamp, "gentle"))
        assert d["level"] == "gentle" and d["own"] and d["last"] == "gentle" and d["kept"] == "clean"
        assert server.pipeline.jobs[stamp]["stages"]["clean"]["asked"]
        assert server.cleaning.settings == before and d["all"] == "standard"
        assert {k: server.cleaning.settings_for(stamp)[k] for k in ("noise", "gaps")} == NOISE_LEVELS["gentle"]
        assert server.cleaning.settings_for("another") == before

    async def test_the_clean_stage_uses_it(self, ready):
        server, stamp, path, asked = ready
        await self.use(server, stamp, "very_gentle")
        await server.cleaning.work(server.pipeline.jobs[stamp], server.pipeline)
        assert asked[-1]["src"] == path and asked[-1]["dst"] == clean_path(path) and asked[-1]["settings"]["noise"] == "very_light"
        assert server._clean_level(stamp) == "very_gentle"

    async def test_the_original_needs_no_work(self, ready):
        server, stamp, _, _ = ready
        d = body(await self.use(server, stamp, "raw"))
        assert d["kept"] == "raw" and not server.pipeline.jobs[stamp]["stages"]["clean"]["asked"]
        assert (await self.use(server, stamp, "enhanced")).status == 409        # not made

    async def test_clean_again_goes_back_to_the_settings(self, ready):
        server, stamp, _, _ = ready
        await self.use(server, stamp, "gentle")
        d = body(await server._handle_recording_sound_do(Ask({"do": "again"}, stamp=stamp)))
        assert d["level"] == "standard" and not d["own"]

    async def test_an_edit_there_already_is_said_to_need_making_again(self, ready):
        server, stamp, path, _ = ready
        job = server.pipeline.jobs[stamp]
        how = {**server.cleaning.settings, **NOISE_LEVELS["standard"]}
        note_path(path).write_text(json.dumps({"settings": sound_of(how), "size": path.stat().st_size, "report": {}}))
        job["stages"]["conform"].update(state="done")
        assert not body(await server._handle_recording_sound(Ask(stamp=stamp)))["oldEdit"]
        d = body(await self.use(server, stamp, "gentle"))
        assert d["oldEdit"] and d["edit"] == "clean"
        assert not body(await self.use(server, stamp, "standard"))["oldEdit"]       # back to what the edit has
        assert body(await self.use(server, stamp, "raw"))["oldEdit"]
        assert job["stages"]["conform"]["state"] == "done"                          # it is only made again when asked
        server.pipeline.workers.setdefault("conform", None)
        assert (await server._handle_recording_sound_do(Ask({"do": "edit"}, stamp=stamp))).status == 200
        assert job["stages"]["conform"]["asked"]


class Pretend:
    """An Auphonic that costs nothing: what it is asked is counted."""
    name = "Auphonic"

    def __init__(self, hours=1.5, problem="", key="k"):
        self.hours, self.problem, self.credits, self.sent, self.checked, self._key = hours, problem, 99.0, 0, 0, key

    def key(self):
        return self._key

    async def check(self):
        self.checked += 1
        if not self.problem:
            self.credits = self.hours
        return self.problem

    async def enhance(self, *a, **k):
        self.sent += 1
        raise RuntimeError("not in this test")


class TestTheCredit:
    async def test_what_it_needs_and_what_is_left(self, ready):
        server, stamp, _, _ = ready
        server.enhancing.service = said = Pretend(1.5)
        d = body(await server._handle_sound_credit(Ask(stamp=stamp)))
        assert d == {"key": True, "needs": 3.0, "left": 90, "problem": "", "enough": True} and said.sent == 0

    async def test_no_answer_is_not_a_guess(self, ready):
        server, stamp, _, _ = ready
        server.enhancing.service = Pretend(problem="Can't reach Auphonic: no internet?")
        d = body(await server._handle_sound_credit(Ask(stamp=stamp)))
        assert d["left"] is None and "no internet" in d["problem"]
        server.enhancing.service = Pretend(key=None)
        assert body(await server._handle_sound_credit(Ask(stamp=stamp)))["key"] is False

    async def test_too_little_and_nothing_is_sent(self, ready):
        server, stamp, _, _ = ready
        server.enhancing.service = said = Pretend(0.03)
        assert body(await server._handle_sound_credit(Ask(stamp=stamp)))["enough"] is False
        with pytest.raises(RuntimeError, match="Not enough credit: it needs 3 min and there are 2 left. Nothing was sent"):
            await server.enhancing.work(server.pipeline.jobs[stamp], server.pipeline)
        assert said.sent == 0

    async def test_a_second_press_does_not_send_it_twice(self, ready):
        server, stamp, _, _ = ready
        server.enhancing.service = Pretend()
        first = await server._handle_recording_sound_do(Ask({"do": "enhance"}, stamp=stamp))
        again = await server._handle_recording_sound_do(Ask({"do": "enhance"}, stamp=stamp))
        assert first.status == 200 and again.status == 409 and "already" in body(again)["error"]

    def test_by_the_length_of_what_is_sent(self):
        assert credit_needed([(48000, 20.0)]) == 3.0 and credit_needed([(48000, 600.0)]) == 10.0
        assert credit_needed([(48000, 200.0), (48000, 1000.0)]) == pytest.approx(20.0, abs=0.2)


def test_a_sample_is_a_plain_wav(tmp_path):
    x = np.zeros(RATE, np.float32)
    (tmp_path / "a.wav").write_bytes(wav_header(RATE, len(x)) + x.tobytes())
    assert wav_info(tmp_path / "a.wav") == (RATE, 1.0)


def test_the_pop_up_has_it_and_the_cost_is_on_the_button():
    from tests.test_clean_check import STATIC
    script = (STATIC / "sound-pick.js").read_text(encoding="utf-8")
    for words in ("Compare strengths", "Use this one", "Use for all new sessions", "None of these right?",
                  "Try AI Enhance: uses ${e ? e.needs : ''} min of credit", "Couldn't check your credit", "so nothing will be sent"):
        assert words in script, words
    assert "soundPick.back()" in (STATIC / "index.html").read_text(encoding="utf-8")       # B leaves the comparing first
