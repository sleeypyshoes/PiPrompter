"""
The enhanced clean online (HANDOVER-sound.md, Part F): Auphonic's
settings from the cleaning's, which runs go up together, lining the
result up with the run, the client against a stand-in for Auphonic's API,
the stage in the queue, and the key on the server.

Nothing here talks to Auphonic itself. The live check is
`AUTOCUE_AUPHONIC_LIVE=1`, with a key saved: it costs credit.
"""

import json
import os
import sys
from pathlib import Path

import numpy as np
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from autocue import enhance
from autocue.cleaning import DEFAULTS, settings_of
from autocue.enhance import Auphonic, Enhancing, algorithms, batches, enhanced_path, is_enhanced, lag, note_path, returned_path
from autocue.pipeline import Pipeline
from autocue.wavs import read_wav
from tests.test_cleaning import FFMPEG, a_read, needs_ffmpeg, settle, write

RATE = 48000
A = "2026-12-06_10-00-00"
KEY = "k" * 32


# ------------------------------------------------------------------ settings

class TestAuphonicsSettings:
    def test_off_out_of_the_box(self):
        s = settings_of(None)
        assert (s["enhance"], s["strength"], s["echo"]) == ("off", "standard", "off")

    def test_changing_them_leaves_the_preset_alone(self):
        """They are not the offline clean's: Voiceover stays Voiceover."""
        assert settings_of(None, {"enhance": "auphonic", "strength": "strongest"})["preset"] == "voiceover"

    def test_nothing_may_leave_the_timeline(self):
        a = algorithms(DEFAULTS)
        assert a["cutter"] is False
        assert all(a[k] is False for k in ("silence_cutter", "filler_cutter", "cough_cutter", "music_cutter"))

    def test_strength_and_echo(self):
        assert (algorithms({**DEFAULTS, "strength": "gentle"})["denoisemethod"], algorithms({**DEFAULTS, "strength": "gentle"})["denoiseamount"]) == ("dynamic", 12)
        assert algorithms({**DEFAULTS, "strength": "strongest"})["denoisemethod"] == "speech_isolation"
        assert algorithms(DEFAULTS)["deverbamount"] == -1
        assert algorithms({**DEFAULTS, "echo": "strong"})["deverbamount"] == 15

    def test_the_rest_follow_the_offline_clean(self):
        a = algorithms({**DEFAULTS, "breaths": "reduce", "breath_db": 10, "loudness": -23, "ceiling": -2, "tones": "off",
                        "level": "off", "rumble": 0})
        assert a["debreathamount"] in (9, 12) and a["loudnesstarget"] == -23 and a["maxpeak"] == -2.0
        assert a["dehumamount"] == -1 and a["leveler"] is False and a["compressor"] == "off" and a["filtering"] is False
        assert algorithms({**DEFAULTS, "breaths": "leave"})["debreathamount"] == -1
        assert algorithms({**DEFAULTS, "loudness": 0})["normloudness"] is False
        assert algorithms({**DEFAULTS, "loudness": -19})["loudnesstarget"] == -19


# ------------------------------------------------------------------- batches

class TestWhichRunsGoUpTogether:
    def test_short_runs_are_joined_to_three_minutes(self):
        """Auphonic charges at least 3 minutes a time."""
        assert batches([(RATE, 60.0)] * 7) == [[0, 1, 2], [3, 4, 5, 6]]

    def test_a_long_run_goes_by_itself(self):
        assert batches([(RATE, 400.0), (RATE, 300.0)]) == [[0], [1]]

    def test_a_short_lot_at_the_end_joins_the_one_before(self):
        assert batches([(RATE, 170.0), (RATE, 20.0), (RATE, 30.0)]) == [[0, 1, 2]]

    def test_one_run(self):
        assert batches([(RATE, 12.0)]) == [[0]]

    def test_only_runs_of_one_rate_together(self):
        assert batches([(RATE, 30.0), (44100, 30.0)]) == [[0], [1]]

    def test_none(self):
        assert batches([]) == []


# ------------------------------------------------------------------ lining up

class TestLiningUp:
    def test_a_shift_is_found_to_the_sample(self):
        x = a_read()
        for shift in (0, 37, -120):
            other = np.zeros(len(x) + 2 * RATE, dtype=np.float32)
            other[RATE + shift:RATE + shift + len(x)] = 0.5 * x
            found, match = lag(x, other, RATE, RATE)
            assert found == shift and match > 0.9

    def test_other_sound_does_not_match(self):
        rng = np.random.default_rng(3)
        x = a_read()
        other = (0.1 * rng.standard_normal(len(x) + 2 * RATE)).astype(np.float32)
        assert lag(x, other, RATE, RATE)[1] < enhance.MATCH


# ---------------------------------------------------- a stand-in for Auphonic

class FakeAuphonic:
    """Auphonic's production API as far as we use it. The 'enhanced' sound is the upload at 44.1 kHz, halved and 5 ms late."""

    def __init__(self, credits=2.0, fail=False, garbage=False):
        self.credits, self.fail, self.garbage, self.jingle = credits, fail, garbage, 0.0
        self.calls, self.made, self.deleted, self.uploads, self.bodies = [], {}, [], [], []
        app = web.Application(client_max_size=1 << 30)
        app.router.add_route("*", "/api/{tail:.*}", self.handle)
        app.router.add_get("/download/{uuid}", self.download)
        self.server = TestServer(app)

    def authorised(self, request):
        return request.headers.get("Authorization") == f"bearer {KEY}"

    async def handle(self, request):
        tail = request.match_info["tail"]
        self.calls.append((request.method, tail))
        if not self.authorised(request):
            return web.json_response({"error_message": "Unauthorized"}, status=401)
        if tail == "user.json":
            return web.json_response({"data": {"credits": self.credits}})
        if tail == "productions.json" and request.method == "POST":
            self.bodies.append(await request.json())
            uuid = f"p{len(self.made) + 1}"
            self.made[uuid] = {"polls": 0, "file": None}
            return web.json_response({"data": {"uuid": uuid}})
        parts = tail.split("/")
        uuid = parts[1] if len(parts) > 1 else parts[0].removesuffix(".json")
        if parts[0] == "production" and len(parts) == 3 and parts[2] == "upload.json":
            form = await request.post()
            self.made[uuid]["file"] = form["input_file"].file.read()
            self.uploads.append(len(self.made[uuid]["file"]))
            return web.json_response({"data": {}})
        if parts[0] == "production" and len(parts) == 3 and parts[2] == "start.json":
            return web.json_response({"data": {}})
        if parts[0] == "production" and len(parts) == 2 and request.method == "DELETE":
            self.deleted.append(parts[1].removesuffix(".json"))
            return web.json_response({"data": {}})
        if parts[0] == "production" and len(parts) == 2:
            uuid = parts[1].removesuffix(".json")
            job = self.made[uuid]
            job["polls"] += 1
            if self.fail:
                return web.json_response({"data": {"status": 2, "error_message": "Bad audio"}})
            if job["polls"] < 2:
                return web.json_response({"data": {"status": 4, "status_string": "Audio Processing"}})
            return web.json_response({"data": {"status": 3, "status_string": "Done", "used_credits": {"combined": 0.05},
                                               "output_files": [{"download_url": str(self.server.make_url(f"/download/{uuid}"))}]}})
        return web.json_response({"error_message": "no such"}, status=404)

    async def download(self, request):
        if not self.authorised(request):
            return web.Response(status=401)
        import io
        import wave
        raw = self.made[request.match_info["uuid"]]["file"]
        path = Path(os.environ["FAKE_AUPHONIC_TMP"]) / "up.wav"
        path.write_bytes(raw)
        rate, x = read_wav(path)
        x = x.astype(np.float64)
        if self.garbage:
            x = np.random.default_rng(1).standard_normal(len(x)) * 0.1
        # 44.1 kHz, by plain interpolation, 5 ms late, half as loud
        n = int(len(x) * 44100 / rate)
        y = 0.5 * np.interp(np.arange(n) * rate / 44100, np.arange(len(x)), x)
        y = np.concatenate((0.2 * np.sin(np.arange(int(self.jingle * 44100)) * 0.05), np.zeros(int(0.005 * 44100)), y))
        out = io.BytesIO()
        with wave.open(out, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(3)
            w.setframerate(44100)
            whole = np.clip(np.round(y * 8388607), -8388608, 8388607).astype("<i4")
            w.writeframes(whole.view(np.uint8).reshape(-1, 4)[:, :3].tobytes())
        return web.Response(body=out.getvalue(), content_type="audio/wav")


@pytest.fixture
async def fake(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_AUPHONIC_TMP", str(tmp_path))
    monkeypatch.setattr(enhance, "POLL", 0.01)
    f = FakeAuphonic()
    await f.server.start_server()
    yield f
    await f.server.close()


def service(fake, tmp_path, key=KEY):
    path = tmp_path / "key"
    if key:
        path.write_text(key)
    return Auphonic(key_file=path, api=str(fake.server.make_url("/api")))


class TestTheClient:
    async def test_ready_with_a_key_and_credit(self, fake, tmp_path):
        s = service(fake, tmp_path)
        assert await s.check() == "" and s.credits == 2.0

    async def test_no_key(self, fake, tmp_path):
        assert await service(fake, tmp_path, key=None).check() == "Add your Auphonic key"

    async def test_a_key_not_accepted(self, fake, tmp_path):
        assert "did not accept" in await service(fake, tmp_path, key="x" * 30).check()

    async def test_no_credit(self, fake, tmp_path):
        fake.credits = 0
        assert "No Auphonic credit" in await service(fake, tmp_path).check()

    async def test_offline(self, tmp_path):
        s = Auphonic(key_file=tmp_path / "key", api="http://127.0.0.1:9/api")
        (tmp_path / "key").write_text(KEY)
        assert "Can't reach Auphonic" in await s.check()

    async def test_sent_cleaned_brought_back_and_deleted_from_auphonic(self, fake, tmp_path):
        src = write(tmp_path / "in.wav", a_read(seconds=3))
        told = []
        report = await service(fake, tmp_path).enhance(src, tmp_path / "out.wav", DEFAULTS, lambda d, w: told.append(w))
        assert (tmp_path / "out.wav").is_file() and read_wav(tmp_path / "out.wav")[0] == 44100
        assert report["production"] == "p1" and report["minutes"] == 3.0 and fake.deleted == ["p1"]
        body = fake.bodies[0]
        assert body["output_files"] == [{"format": "wav-24bit", "mono_mixdown": True}]
        assert body["algorithms"]["silence_cutter"] is False and body["algorithms"]["denoise"] is True
        assert "Sending to Auphonic" in told and any(w.startswith("Auphonic:") for w in told)

    async def test_a_failed_production_says_why_and_is_deleted_all_the_same(self, fake, tmp_path):
        fake.fail = True
        src = write(tmp_path / "in.wav", a_read(seconds=3))
        with pytest.raises(RuntimeError, match="Bad audio"):
            await service(fake, tmp_path).enhance(src, tmp_path / "out.wav", DEFAULTS, lambda d, w: None)
        assert fake.deleted == ["p1"] and not (tmp_path / "out.wav").exists()


# ------------------------------------------------------------------ the stage

@pytest.fixture
async def rig(tmp_path, fake):
    audio = tmp_path / f"audio_{A}"
    audio.mkdir()
    runs = [write(audio / "run_01_10-00-01.wav", a_read(seconds=12, seed=1)),
            write(audio / "run_02_10-05-00.wav", a_read(seconds=8, seed=2), bits=24)]
    queue = Pipeline(tmp_path)
    queue.poll = 0.01
    queue.sync([{"stamp": A, "name": "First"}])
    settings = {**DEFAULTS, "enhance": "auphonic"}
    stage = Enhancing(queue, lambda stamp: runs if stamp == A else [], lambda: settings, service(fake, tmp_path))
    stage.tool = FFMPEG or "ffmpeg"
    queue.start()
    yield queue, stage, runs, settings
    await queue.stop()


def done(queue):
    return queue.jobs[A]["stages"]["enhance"]["state"] in ("done", "failed", "skipped")


@needs_ffmpeg
class TestTheStage:
    async def test_each_run_gets_an_enhanced_file_its_own_length_and_in_step(self, rig, fake):
        queue, stage, runs, settings = rig
        before = [r.read_bytes() for r in runs]
        assert queue.ask(A, "enhance") == ""
        await settle(lambda: done(queue), 30)
        entry = queue.jobs[A]["stages"]["enhance"]
        assert entry["state"] == "done", entry
        assert entry["message"].startswith("2 runs enhanced") and "3 min" in entry["message"]
        assert len(fake.uploads) == 1           # both short runs went up as one
        for run, raw in zip(runs, before, strict=True):
            assert run.read_bytes() == raw      # the raw is never touched
            rate, x = read_wav(run)
            rate2, y = read_wav(enhanced_path(run))
            assert rate2 == rate and len(y) == len(x)
            found, match = lag(x, np.concatenate((np.zeros(RATE), y, np.zeros(RATE))).astype(np.float32), RATE, RATE)
            assert abs(found) <= 1 and match > 0.8, (found, match)
            note = json.loads(note_path(run).read_text())
            assert note["report"]["joined"] == 2 and abs(note["report"]["line_up"]["shift_ms"] - 5) < 0.5
        assert is_enhanced(runs[0], stage.how(settings))
        assert not list(runs[0].parent.glob(".enhance_*")) and not list(runs[0].parent.glob("*.part"))

    async def test_asked_again_nothing_is_sent(self, rig, fake):
        queue, stage, runs, settings = rig
        queue.ask(A, "enhance")
        await settle(lambda: done(queue), 30)
        queue.ask(A, "enhance")
        await settle(lambda: queue.jobs[A]["stages"]["enhance"]["message"] == "Already enhanced", 10)
        assert len(fake.uploads) == 1

    async def test_with_the_strength_changed_it_is_made_again(self, rig, fake):
        queue, stage, runs, settings = rig
        queue.ask(A, "enhance")
        await settle(lambda: done(queue), 30)
        settings["strength"] = "strongest"
        assert not is_enhanced(runs[0], stage.how(settings))
        queue.ask(A, "enhance")
        await settle(lambda: len(fake.uploads) == 2 and done(queue), 30)
        assert fake.bodies[-1]["algorithms"]["denoisemethod"] == "speech_isolation"

    async def test_with_the_setting_off_a_recording_it_is_asked_for_is_still_done(self, rig, fake):
        """It only ever goes when it is asked for, so with a key saved the asking is enough."""
        queue, stage, runs, settings = rig
        settings["enhance"] = "off"
        queue.ask(A, "enhance")
        await settle(lambda: done(queue), 30)
        assert queue.jobs[A]["stages"]["enhance"]["state"] == "done" and len(fake.uploads) == 1

    @pytest.mark.parametrize("why", ["no key", "raw only"])
    async def test_off_it_is_skipped(self, rig, fake, why):
        queue, stage, runs, settings = rig
        settings["enhance"] = "off"
        if why == "no key":
            stage.service.key_file.unlink(missing_ok=True)
        else:
            settings["processing"] = "off"
        queue.ask(A, "enhance")
        await settle(lambda: done(queue), 10)
        assert queue.jobs[A]["stages"]["enhance"]["state"] == "skipped" and fake.uploads == []

    async def test_no_credit_fails_and_sends_nothing(self, rig, fake):
        queue, stage, runs, settings = rig
        fake.credits = 0
        queue.ask(A, "enhance")
        await settle(lambda: done(queue), 10)
        entry = queue.jobs[A]["stages"]["enhance"]
        assert entry["state"] == "failed" and "credit" in entry["message"] and fake.uploads == []

    async def test_a_result_that_does_not_match_is_not_kept(self, rig, fake):
        queue, stage, runs, settings = rig
        fake.garbage = True
        queue.ask(A, "enhance")
        await settle(lambda: done(queue), 30)
        entry = queue.jobs[A]["stages"]["enhance"]
        assert entry["state"] == "failed" and entry["message"].startswith("Not used. What came back doesn't match the recording. It used 3 min of credit.")
        assert not any(enhanced_path(r).exists() for r in runs)
        assert returned_path(runs[0]).is_file()         # paid for: kept, so it can be looked into

    async def test_with_a_jingle_in_front_it_says_so_and_does_not_say_done(self, rig, fake):
        """Auphonic's free accounts: their price page says files come with a jingle; two of the four sent by 22 Dec 2026 had something in front."""
        queue, stage, runs, settings = rig
        fake.jingle = 6.3
        queue.ask(A, "enhance")
        await settle(lambda: done(queue), 30)
        entry = queue.jobs[A]["stages"]["enhance"]
        assert entry["state"] == "failed" and "put 6 s in front of it, maybe the jingle of its free plan" in entry["message"], entry
        assert "It used 3 min of credit. Your cleaned sound is still there" in entry["message"] and not any(enhanced_path(r).exists() for r in runs)

    async def test_a_newer_version_lines_up_what_was_paid_for_without_sending_it_again(self, rig, fake, monkeypatch):
        queue, stage, runs, settings = rig
        monkeypatch.setattr(enhance, "MATCH", 2.0)          # a version that cannot
        queue.ask(A, "enhance")
        await settle(lambda: done(queue), 30)
        assert queue.jobs[A]["stages"]["enhance"]["state"] == "failed" and len(fake.uploads) == 1
        monkeypatch.undo()
        monkeypatch.setenv("FAKE_AUPHONIC_TMP", str(runs[0].parent.parent))
        monkeypatch.setattr(enhance, "__version__", "99.0")
        queue.ask(A, "enhance")
        await settle(lambda: done(queue), 30)
        assert queue.jobs[A]["stages"]["enhance"]["state"] == "done", queue.jobs[A]["stages"]["enhance"]
        assert len(fake.uploads) == 1 and all(enhanced_path(r).is_file() for r in runs)
        assert not list(runs[0].parent.glob("returned_*"))

    async def test_the_edit_does_not_wait_for_it_when_it_fails(self, rig, fake):
        queue, stage, runs, settings = rig
        fake.credits = 0
        ran = []

        async def edit(job, q):
            ran.append(job["stamp"])
            return "Made"
        queue.register("conform", edit)
        queue.wanted.add("enhance")
        queue.ask(A, "conform")
        await settle(lambda: ran == [A], 10)
        assert queue.jobs[A]["stages"]["enhance"]["state"] == "failed"


class TestTheQueue:
    def test_asking_for_the_edit_asks_for_the_enhanced_clean_first_when_it_is_on(self, tmp_path):
        queue = Pipeline(tmp_path)
        queue.sync([{"stamp": A, "name": "First"}])

        async def work(job, q):
            return ""
        for stage in ("enhance", "conform"):
            queue.register(stage, work)
        queue.ask(A, "conform")
        assert queue.jobs[A]["stages"]["enhance"]["asked"] is False
        queue.wanted.add("enhance")
        queue.ask(A, "conform")
        assert queue.jobs[A]["stages"]["enhance"]["asked"] is True
        assert queue._next() == (queue.jobs[A], "enhance")

    def test_a_job_saved_before_the_stage_was_added_still_loads(self, tmp_path):
        stages = {s: {"state": "done", "asked": False, "progress": None, "message": ""} for s in ("clean", "ingest", "conform", "deliver")}
        (tmp_path / "jobs.json").write_text(json.dumps({"jobs": {A: {"stamp": A, "name": "Old", "stages": stages}}}))
        queue = Pipeline(tmp_path)
        assert queue.jobs[A]["stages"]["enhance"]["state"] == "waiting"
        assert queue.jobs[A]["stages"]["conform"]["state"] == "done"


# ----------------------------------------------------------------- the server

class TestOnTheServer:
    async def test_the_key_route_saves_and_never_sends_it_back(self, tmp_path, fake):
        from autocue.server import WebServer
        srv = WebServer.__new__(WebServer)
        stage = type("S", (), {})()
        stage.service = service(fake, tmp_path, key=None)
        srv.enhancing = stage
        srv.cleaning = type("C", (), {"state": lambda self: {"settings": {}}, "settings": {"enhance": "auphonic"}})()
        told = []

        async def broadcast(message):
            told.append(message)
        srv.broadcast = broadcast

        class Request:
            method = "POST"

            async def json(self):
                return {"key": KEY}
        r = await srv._handle_enhance_key(Request())
        body = json.loads(r.body)
        assert r.status == 200 and body["enhanceKey"] is True and body["problem"] == ""
        assert (tmp_path / "key").read_text() == KEY
        assert KEY not in r.body.decode() and all(KEY not in json.dumps(m) for m in told)
        if not sys.platform.startswith("win"):
            assert (tmp_path / "key").stat().st_mode & 0o777 == 0o600

        class Bad(Request):
            async def json(self):
                return {"key": "short"}
        assert (await srv._handle_enhance_key(Bad())).status == 400

        class Gone(Request):
            method = "DELETE"
        body = json.loads((await srv._handle_enhance_key(Gone())).body)
        assert body["enhanceKey"] is False and not (tmp_path / "key").exists()


# ------------------------------------------------------------- the real thing

@pytest.mark.skipif(not os.environ.get("AUTOCUE_AUPHONIC_LIVE"), reason="talks to Auphonic: AUTOCUE_AUPHONIC_LIVE=1")
async def test_live_check():
    """The key saved on this machine works (this uses no credit: it only asks how much there is)."""
    assert await Auphonic().check() == ""
