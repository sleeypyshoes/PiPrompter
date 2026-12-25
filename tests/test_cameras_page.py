"""
The Cameras page and "Test my cameras" (asked for on 2026-12-22), with pretend cameras.

A test starts the cameras only when it is pressed and always stops them. Its clips are never a recording's, and
nothing on a camera's card is touched.
"""

import asyncio
import json
import os
import time
from pathlib import Path

import pytest

from autocue import cameratest, multicam_link
from autocue.camerapage import CamerasPage
from autocue.cameratest import CameraTest, Tests, about_time, when
from autocue.ftpin import Inbox
from autocue.ingest import INBOX, Footage
from autocue.multicam_link import TEST_SOURCE
from autocue.pipeline import Pipeline
from autocue.recorder import Multicam
from autocue.soundpage import Refused

from .test_ftpin import clip
from .test_ingest import FakeVolumes, make_recording, settle
from .test_multicam_recorder import FakeEngine as Engine
from .test_multicam_recorder import quiet_feed
from .test_recorder import Request, body
from .test_recorder import server as server  # noqa: F401 - the fixture


class Cameras(Engine):
    """Multicam with an A7IV and an A7III, which notes who asked it to record."""

    def __init__(self, **kwargs):
        super().__init__([
            {"id": "a7iv", "name": "A7IV", "connected": True, "recording": False, "battery": 100, "batteryMinutes": None, "cardMinutes": 366, "error": "", "enabled": True},
            {"id": "a7iii", "name": "A7III", "connected": True, "recording": False, "battery": 100, "batteryMinutes": None, "cardMinutes": None, "error": "", "enabled": True},
            {"id": "phone", "name": "phone", "connected": True, "recording": False, "battery": None, "batteryMinutes": None, "cardMinutes": None, "error": "", "enabled": False}], **kwargs)
        self.stuck, self.dead = set(), set()

    async def record_all(self, url, on, source=multicam_link.SOURCE):
        self.asked.append((on, source))
        errors = {}
        for c in self.cams:
            if not c["enabled"] or not c["connected"]:
                continue
            if on and c["id"] in self.dead:
                errors[c["id"]] = "the card is full"
            elif on or c["id"] not in self.stuck:
                c["recording"] = on
        return errors

    def rolling(self):
        return [c["id"] for c in self.cams if c["recording"]]


async def nothing():
    return None


def link(engine, changed=nothing):
    m = Multicam("http://127.0.0.1:8080", lambda name, what, **kw: None, changed, status=engine.status, record_all=engine.record_all)
    m.confirm, m.step, m.feed = 0.15, 0.01, quiet_feed
    return m


@pytest.fixture
async def desk(server):  # noqa: F811
    """The prompter with those cameras, read once."""
    engine = Cameras()
    server.recorder = link(engine, server._recorder_changed)
    await server.recorder._read()
    page = server.cameras_page
    page.test.seconds, page.test.settle = 0.05, 0.01
    server.level = lambda: {"missing": False}
    yield server, page, engine
    await page.test.finish()


async def over(page):
    await settle(lambda: not page.test.busy())


class TestWhatThePageShows:
    async def test_each_camera_as_it_is_and_what_it_does_not_say(self, desk):
        """A7III gives no card time over USB: that is said, never guessed. One switched off is only named."""
        _server, page, _engine = desk
        s = page.state()
        assert s["say"] == "2 ready to record with your read." and s["off"] == ["phone"] and s["trouble"] == ""
        assert [(c["name"], c["say"]) for c in s["cameras"]] == [
            ("A7IV", "100%, 6 h 6 min on the card"), ("A7III", "100%, card space not reported")]

    async def test_what_is_wrong_comes_first(self, desk):
        """A camera that went, one with little left, and multicam not running."""
        server, page, engine = desk
        engine.cams[0]["connected"], engine.cams[1]["battery"] = False, 12
        await server.recorder._read()
        s = page.state()
        assert s["say"] == "1 ready to record with your read. A7IV not connected." and s["trouble"] == "bad"
        assert [c["state"] for c in s["cameras"]] == ["bad", "warn"]
        engine.up = False
        await server.recorder._read()
        assert page.state()["say"] == "Multicam isn't running, so the cameras can't be seen." and page.state()["cameras"] == []

    async def test_stills_come_through_the_prompter_and_two_screens_ask_once(self, desk):
        """How old a picture is goes with it where multicam says so, and is left out where it does not."""
        server, page, _engine = desk
        asked = []

        async def picture(url, ident):
            asked.append(ident)
            return b"\xff\xd8jpeg", (12.0 if ident == "a7iv" else None), ident != "a7iv"
        page.picture = picture
        server.camera_access.may_answer = lambda request: True      # who may see them: test_camera_access.py

        class Asks:
            def __init__(self, ident):
                self.match_info = {"id": ident}
        first, second = await asyncio.gather(*(server._handle_cameras_page_picture(Asks("a7iv")) for _ in range(2)))
        assert first.body == second.body == b"\xff\xd8jpeg" and asked == ["a7iv"]
        assert first.headers["X-Frame-Age-Ms"] == "12000" and first.headers["X-Frame-Live"] == "0"
        other = await server._handle_cameras_page_picture(Asks("a7iii"))
        assert "X-Frame-Age-Ms" not in other.headers and other.headers["X-Frame-Live"] == "1"
        assert (await server._handle_cameras_page_picture(Asks("nobody"))).status == 204

    async def test_no_pictures_while_anything_is_read_or_recorded(self, desk):
        """The Pi and the radio are left to the recording."""
        server, page, engine = desk

        async def picture(url, ident):
            raise AssertionError("asked for a picture")
        page.picture = picture
        server.is_prompting = True
        assert await page.still("a7iv") is None and page.state()["resting"] == "Pictures rest while you read"
        server.is_prompting = False
        engine.cams[1]["recording"] = True
        await server.recorder._read()
        assert await page.still("a7iv") is None and page.state()["resting"] == "Pictures rest while the cameras record"

    async def test_multicam_says_how_old_a_picture_is_or_does_not(self, monkeypatch):
        """The headers of the version after 0.15.2, and none from 0.15.1."""
        from aiohttp import web
        from aiohttp.test_utils import TestServer
        more = {}

        async def snap(request):
            return web.Response(body=b"jpeg", content_type="image/jpeg", headers=more)
        app = web.Application()
        app.router.add_get("/snapshot/{name}", snap)
        async with TestServer(app) as at:
            url = str(at.make_url("")).rstrip("/")
            assert await multicam_link.picture(url, "a7iv") == (b"jpeg", None, True)
            more.update({"X-Frame-Age-Ms": "4200", "X-Frame-Live": "0"})
            assert await multicam_link.picture(url, "a7iv") == (b"jpeg", 4.2, False)


class TestTheTest:
    async def test_it_records_on_the_cameras_in_use_and_stops_them(self, desk):
        """Asked as piprompter-test, not of the camera switched off, and nothing rolls before the press or after."""
        server, page, engine = desk
        page.state()
        assert engine.asked == [] and engine.rolling() == []
        await page.do({"do": "test"})
        await settle(lambda: page.test.phase == "recording")
        assert engine.rolling() == ["a7iv", "a7iii"] and page.state()["resting"] == "Pictures rest while the cameras are tested"
        await over(page)
        assert engine.rolling() == [] and engine.asked == [(True, TEST_SOURCE), (False, TEST_SOURCE)]
        rows = {r["name"]: r for r in page.state()["test"]["rows"]}
        assert rows["A7IV recorded and stopped"]["state"] == rows["A7III recorded and stopped"]["state"] == "good"
        assert rows["Room on the cards"]["say"] == "A7IV has 6 h 6 min. A7III: not reported, so look at the camera"
        assert not server.free.on       # no freestyle was started by it

    @pytest.mark.parametrize("why", ["read", "shoot", "camera", "copy", "edit", "sound", "audio", "engine", "nobody"])
    async def test_it_is_refused_when_something_else_goes_first(self, desk, why):
        """During a read, a recording, a copy or an edit no camera is started."""
        server, page, engine = desk
        if why == "read":
            server.is_prompting = True
        elif why == "shoot":
            server.free.on = True
        elif why == "camera":
            engine.cams[0]["recording"] = True
        elif why == "copy":
            server.footage.cards["x"] = {"state": "copying"}
        elif why == "edit":
            server.pipeline.jobs["s"] = {"stages": {"conform": {"state": "running"}}, "facts": {}}
        elif why == "sound":
            server.sound_check.phase = "line"
        elif why == "audio":
            server.mode = "audio"
        elif why == "engine":
            engine.up = False
        else:
            for c in engine.cams:
                c["connected"] = False
        await server.recorder._read()
        answer = await server._handle_cameras_page_do(Request({"do": "test"}))
        assert answer.status == 409 and body(answer)["error"] and engine.asked == [] and page.tests.tests == []
        server.is_prompting = server.free.on = False

    async def test_a_read_goes_first_and_finds_the_cameras_stopped(self, desk):
        """Start pressed in the middle of a test: the test's clip is ended before the read's is begun."""
        server, page, engine = desk
        page.test.seconds = 30
        await page.do({"do": "test"})
        await settle(lambda: page.test.phase == "recording")
        server.is_prompting = True
        await server._roll(True)
        assert engine.asked == [(True, TEST_SOURCE), (False, TEST_SOURCE), (True, multicam_link.SOURCE)] and engine.rolling() == ["a7iv", "a7iii"]
        assert not page.test.busy()
        with pytest.raises(Refused):
            await page.do({"do": "stop"})       # the read's cameras are not the test's to stop
        server.is_prompting = False

    async def test_a_camera_that_does_not_stop_is_said_loudly_until_it_has(self, desk):
        """On every screen, with a button to try again, until multicam says it has stopped."""
        server, page, engine = desk
        engine.stuck = {"a7iii"}
        await page.do({"do": "test"})
        await over(page)
        assert any(m["type"] == "recorder_warning" and m["message"] == "A7III is still recording after the test. Stop it on the camera" for m in server.sent)
        t = page.state()["test"]
        assert t["going"] == ["A7III"] and t["rows"][1]["state"] == "bad" and t["rows"][1]["name"] == "A7III is still recording"
        assert len([a for a in engine.asked if a[0] is False]) == 3         # it was asked again before that was said
        engine.stuck = set()
        await page.do({"do": "stop"})
        assert engine.rolling() == [] and page.state()["test"]["going"] == []

    async def test_stopped_by_hand_on_the_camera(self, desk):
        """The warning goes by itself once the camera says it has stopped."""
        server, page, engine = desk
        engine.stuck = {"a7iii"}
        await page.do({"do": "test"})
        await over(page)
        engine.cams[1]["recording"] = False
        await server.recorder._read()
        await page.cameras_changed()
        assert page.state()["test"]["going"] == [] and page.tests.last["running"] is False

    async def test_one_that_does_not_record_and_one_that_drops_off(self, desk):
        """Said by name, with what multicam gave as the reason."""
        server, page, engine = desk
        engine.dead = {"a7iii"}
        page.test.seconds = 0.2
        await page.do({"do": "test"})
        await settle(lambda: page.test.phase == "recording")
        engine.cams[0]["connected"] = False
        await over(page)
        rows = page.state()["test"]["rows"]
        assert rows[0]["name"] == "A7IV recorded, then dropped off" and rows[0]["state"] == "bad"
        assert any("may still be recording" in m.get("message", "") for m in server.sent)
        assert rows[1]["name"] == "A7III did not record" and rows[1]["say"] == "The card is full"

    async def test_multicam_going_away_in_the_middle_still_ends_it(self, desk):
        """Nothing hangs, and nobody is told that a camera stopped when that is not known."""
        server, page, engine = desk
        await page.do({"do": "test"})
        await settle(lambda: page.test.phase == "recording")
        engine.up = False
        await over(page)
        assert not any(r["state"] == "good" and "stopped" in r["name"] for r in page.state()["test"]["rows"])

    async def test_a_restart_in_the_middle_stops_them(self, desk, tmp_path):
        """What was started for a test is stopped when the program is back, and what was not is left alone."""
        server, page, engine = desk
        folder = tmp_path / "t"
        tests = Tests(folder)
        tests.tests.append({"id": "x", "at": time.time(), "seconds": 10, "running": True, "mic": "none",
                            "cameras": [{"id": "a7iv", "name": "A7IV", "rolled": time.time()}]})
        tests.save()
        for source, left in ((TEST_SOURCE, []), ("somebody", ["a7iv"])):
            engine.cams[0]["recording"] = True
            await server.recorder._read()
            server.recorder.live, server.recorder.take = True, {"recording": True, "source": source}
            back = CameraTest(Tests(folder), lambda: server.recorder, nothing)
            back.settle = 0.01
            await back.after_restart()
            assert engine.rolling() == left
            tests.save()


class TestItsMicrophone:
    async def test_the_mic_is_recorded_with_it_and_never_as_a_reads(self, desk):
        """The main loop records it the way it does a sound check (App._master_tick)."""
        from autocue.main import AutocueApp

        class Tape:
            def __init__(self, path):
                self.path = path

        class Mic:
            master = None

            def record(self, path, bits):
                self.master = Tape(path)
                return self.master

            def end_record(self):
                self.master = None
        server, page, _engine = desk
        app = AutocueApp.__new__(AutocueApp)
        app.server, app.audio, app._master_until = server, Mic(), None
        page.test.seconds = 0.2
        await page.do({"do": "test"})
        app._master_tick()
        assert app.audio.master.path.name == "microphone.wav" and "camera_tests" in str(app.audio.master.path)
        await over(page)
        app._master_tick()
        assert app.audio.master is None and server.line_check.master is None


def a_test(tests, at, seconds=10.0, cameras=(("a7iv", "A7IV"),), **more):
    """A test as it is kept: made `at`, its cameras rolled a second later."""
    test = {"id": time.strftime("%Y-%m-%d %H%M%S", time.localtime(at)), "at": at, "seconds": 10, "running": False, "mic": "",
            "cameras": [{"id": i, "name": n, "rolled": at + 1, "stopped": at + 1 + seconds, "sends": True} for i, n in cameras], **more}
    tests.tests.append(test)
    tests.save()
    return test


class TestWhoseClip:
    STAMP = "2026-12-04_10-00-00"

    @pytest.fixture
    async def rig(self, tmp_path):
        """A recording made an hour ago, a camera that sends its clips, and a test made just now."""
        self.now = time.time()
        self.shot = self.now - 3600
        media = tmp_path / "media"
        make_recording(media, self.STAMP, self.shot)
        queue = Pipeline(media)
        queue.poll = 0.01
        queue.sync([{"stamp": self.STAMP, "name": "Morning"}])
        box = Inbox(media / "ftp_inbox", tmp_path / "secret", port=0, passive=None)
        footage = Footage(queue, media, None, FakeVolumes(), inbox=box)
        footage.tests = Tests(tmp_path / "camera_tests")
        footage.configure({"card": False, "ftp": True})
        queue.start()
        yield footage, queue, box, media
        await queue.stop()
        await footage.stop()

    def put(self, folder, name, ended, seconds=10.0):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(clip(ended - seconds, seconds, 3000))
        os.utime(folder / name, (ended, ended))
        return folder / name

    async def test_a_test_clip_over_wifi_goes_to_the_test(self, rig):
        """It leaves the inbox, is no recording's and is not asked about. The camera's clock is an hour out."""
        footage, queue, box, media = rig
        test = a_test(footage.tests, self.now - 20)
        self.put(box.clips, "C0007.MP4", self.now - 9 + 3600)
        await footage.scan()
        assert box.waiting() == 0 and footage.unmatched == [] and test["cameras"][0]["clip"]["file"].endswith("C0007.MP4")
        assert not (media / f"footage_{self.STAMP}").exists() and len(footage.tests.files()) == 1

    async def test_a_recordings_clip_is_never_taken_for_a_tests(self, rig):
        """Longer than the test, or made in the recording: filed with the recording as ever."""
        footage, queue, box, media = rig
        a_test(footage.tests, self.now - 20)
        self.put(box.clips, "C0006.MP4", self.shot + 70, 40.0)
        await footage.scan()
        await settle(lambda: queue.jobs[self.STAMP]["stages"]["ingest"]["state"] == "done")
        assert [p.name for p in (media / f"footage_{self.STAMP}").iterdir()] == ["C0006.MP4"] and footage.tests.files() == []

    async def test_nothing_is_filed_while_the_test_is_on(self, rig):
        """Until it is over nobody can say whose a clip is: it waits."""
        footage, _queue, box, _media = rig
        footage.tests.busy = True
        self.put(box.clips, "C0007.MP4", self.now)
        assert await footage.scan() is False and box.waiting() == 1

    async def test_on_a_card_it_is_left_alone(self, rig, tmp_path):
        """Read from the camera by cable: not copied, not asked about, and still on the card."""
        footage, _queue, _box, media = rig
        a_test(footage.tests, self.now - 20)
        card = tmp_path / "card" / "PRIVATE" / "M4ROOT" / "CLIP"
        mine = self.put(card, "C0007.MP4", self.now - 9)
        other = self.put(card, "C0008.MP4", self.now - 5 * 3600, 25.0)
        footage.cards["usb"] = {"dev": "usb", "mount": str(tmp_path / "card"), "name": "A7III", "state": "found", "ours": False, "clips": 2}
        footage._look_for_strays()
        assert [c["name"] for c in footage.unmatched] == ["C0008.MP4"] and mine.is_file() and other.is_file()
        assert footage.chosen(self.STAMP, footage.cards["usb"]) == [] and footage.tests.files() == []

    async def test_with_no_tests_nothing_is_looked_at_twice(self, rig, monkeypatch):
        """The Pi does no more for this than before for somebody who never presses it."""
        footage, _queue, box, _media = rig
        monkeypatch.setattr(footage.tests, "is_test", lambda *a, **k: pytest.fail("looked for a test's clips"))
        self.put(box.clips, "C0007.MP4", self.now - 9)
        await footage.scan()
        assert INBOX in footage.cards

    async def test_deleting_takes_what_is_here_and_leaves_the_card(self, rig, tmp_path):
        """Only when Delete is pressed. The clip still on the card is still known for a test's afterwards."""
        footage, _queue, box, _media = rig
        tests = footage.tests
        a_test(tests, self.now - 20)
        self.put(box.clips, "C0007.MP4", self.now - 9)
        await footage.scan()
        assert len(tests.files()) == 1 and tests.delete() == 1 and tests.files() == []
        card = self.put(tmp_path / "card" / "M4ROOT" / "CLIP", "C0007.MP4", self.now - 9)
        again = Tests(tests.folder)
        assert again.is_test(card) is not None and card.is_file()

    def test_a_short_clip_of_somebody_elses_is_not_a_tests(self, tmp_path):
        """As long as a test but made at another time, or fitting a real recording as well: not taken."""
        now = time.time()
        tests = Tests(tmp_path / "t")
        a_test(tests, now - 7200)
        assert tests.is_test(self.put(tmp_path, "A.MP4", now - 7189 + 700)) is None
        tests.runs = lambda: [(now - 5400 + 1, now - 5400 + 11)]
        assert tests.is_test(self.put(tmp_path, "B.MP4", now - 5389)) is None


class TestWhatIsSaid:
    def done(self, tmp_path, **camera):
        tests = Tests(tmp_path / "t")
        test = a_test(tests, time.time() - 60)
        test["cameras"][0].update(camera)
        return CameraTest(tests, lambda: None, nothing), test

    def row(self, test, start, **kwargs):
        return next(r for r in test.rows(**kwargs) if r["name"].startswith(start))

    def test_a_clip_still_coming_is_waited_for(self, tmp_path):
        """Not a failure: it says that it is on its way."""
        t, _ = self.done(tmp_path)
        assert self.row(t, "A7IV recorded and stopped") == {
            "name": "A7IV recorded and stopped", "say": "Its clip is still on its way over Wi-Fi. It stays on the card too", "state": "wait"}
        assert self.row(t, "Sound")["state"] == "wait"

    def test_the_cameras_clock(self, tmp_path):
        """An hour out is said, unless the prompter's own clock is the one in doubt."""
        t, test = self.done(tmp_path)
        stopped = test["cameras"][0]["stopped"]
        test["cameras"][0].update(clip={"file": "x", "came": stopped + 14, "ended": stopped + 3602}, sound="yes")
        assert self.row(t, "A7IV recorded")["say"] == "Clip arrived over Wi-Fi in 14 seconds"
        assert self.row(t, "A7IV clock") == {"name": "A7IV clock", "say": "1 hour fast. Set it on the camera", "state": "check"}
        assert "no internet to set it by" in self.row(t, "A7IV clock", synced=False)["say"]
        assert self.row(t, "Sound lines up")["say"] == "A7IV matches your microphone"

    def test_times_in_words(self):
        assert [about_time(s) for s in (1, 14, 3600, 3661, 7200, 19800, 180, 3 * 86400)] == [
            "1 second", "14 seconds", "1 hour", "1 hour", "2 hours", "5 h 30 min", "3 minutes", "3 days"]
        now = time.mktime((2026, 12, 22, 18, 0, 0, 0, 0, -1))
        assert when(now - 4800, now) == "today, 16:40" and when(now - 86400, now) == "yesterday, 18:00" and when(now - 7 * 86400, now) == "15 December"

    def test_a_file_that_is_spoilt_is_begun_again(self, tmp_path):
        (tmp_path / "tests.json").write_text("not json")
        assert Tests(tmp_path).tests == []
        (tmp_path / "tests.json").write_text(json.dumps({"tests": "x", "clocks": 3}))
        assert Tests(tmp_path).tests == []


class TestTheSound:
    def test_the_cameras_sound_against_the_microphones(self, tmp_path):
        """The same talk lines up, other talk does not, and silence is said to be silence."""
        import wave

        import numpy as np
        rate = 48000
        rng = np.random.default_rng(1)

        def talk(seed, seconds):
            r = np.random.default_rng(seed)
            n = int(seconds * rate)
            return np.repeat(r.uniform(0, 1, n // 4800 + 1), 4800)[:n] * np.convolve(r.normal(0, 0.2, n), np.ones(8) / 8, "same")

        def write(name, x):
            with wave.open(str(tmp_path / name), "wb") as f:
                f.setnchannels(1)
                f.setsampwidth(2)
                f.setframerate(rate)
                f.writeframes((np.clip(x, -1, 1) * 32767).astype("<i2").tobytes())
            return tmp_path / name
        said = talk(5, 14)
        mic = write("mic.wav", said)
        same = write("same.wav", said[2 * rate:12 * rate] * 0.4 + rng.normal(0, 0.003, 10 * rate))
        assert cameratest.lines_up(same, mic, 3.5, 7.0) == "yes"
        assert cameratest.lines_up(write("other.wav", talk(9, 10)), mic, 3.5, 7.0) == "no"
        assert cameratest.lines_up(same, write("still.wav", np.zeros(14 * rate)), 3.5, 7.0) == "quiet"
        assert cameratest.lines_up(tmp_path / "none.mp4", mic, 3.5, 7.0) == "unread"


STATIC = Path(__file__).parents[1] / "src" / "autocue" / "static"


class TestOnBothScreens:
    def test_the_tile_opens_the_page_and_the_page_has_the_switch(self):
        glass, script = ((STATIC / n).read_text(encoding="utf-8") for n in ("index.html", "cameras-page.js"))
        assert 'id="sb-mode" onclick="standbyCams(true)"' in glass and "else await standbyMode(to); }" in glass
        assert "btn('video', 'Cameras and sound'" in script and "btn('audio', 'Sound only'" in script

    def test_one_way_to_multicam_on_each_screen(self):
        """The prompter's screen has the Prompter and Multicam switch, so its Cameras page has no second button for it."""
        glass, remote = ((STATIC / n).read_text(encoding="utf-8") for n in ("index.html", "remote.html"))
        made = glass[glass.index("camsPage = CamerasPage("):]
        assert "view:" not in made[:made.index("});")] and 'id="sb-side-multicam"' in glass
        assert "view: () => camsLive(true)" in remote

    def test_the_phone_goes_straight_to_cutting_in_a_read(self):
        """In the middle of a read the Cameras tab is multicam's page, as it was."""
        remote = (STATIC / "remote.html").read_text(encoding="utf-8")
        assert "camsLive(state.prompting || !!free.on || location.hash === '#tab=cams')" in remote

    def test_the_page_is_the_class_it_says(self, server):  # noqa: F811
        assert isinstance(server.cameras_page, CamerasPage) and server.footage.tests is server.cameras_page.tests


class TestTheStrip:
    """How the cameras and the microphone stand, in one line over the script while it is read."""

    @staticmethod
    def drawn(state, heard="null"):
        import shutil
        import subprocess
        node = shutil.which("node")
        if not node:
            pytest.skip("needs Node")
        code = (Path(cameratest.__file__).parent / "static" / "cameras-page.js").read_text(encoding="utf-8")
        done = subprocess.run([node, "-e", code + f"\nconsole.log(camerasStrip({json.dumps(state)}, {heard}));"], capture_output=True, text=True, encoding="utf-8", timeout=20)
        assert done.returncode == 0, done.stderr
        return done.stdout.strip()

    async def test_each_camera_and_the_mic_and_only_what_is_reported(self, desk):
        _server, page, engine = desk
        html = self.drawn(page.state(), '{say: "good", state: ""}')
        assert html == ('<span class=""><i></i><b>A7IV</b><em> 100%, 6 h left</em></span><span class=""><i></i><b>A7III</b><em> 100%</em></span>'
                        '<span class=""><i></i><b>Sound</b><em> good</em></span>')

    async def test_one_that_went_says_so_and_there_is_none_for_sound_only(self, desk):
        server, page, engine = desk
        engine.cams[0]["connected"], engine.cams[1]["cardMinutes"] = False, 24
        await server.recorder._read()
        html = self.drawn(page.state())
        assert '<span class="bad"><i></i><b>A7IV</b><em> not connected</em>' in html and "<em> 100%, 24 min left</em>" in html
        assert self.drawn({**page.state(), "mode": "audio"}, '{say: "good", state: ""}') == ""
        assert self.drawn({"mode": "video", "cameras": []}, '{say: "good", state: ""}') == ""

    def test_the_glass_shows_it_over_the_script_and_asks_only_then(self):
        page = (Path(cameratest.__file__).parent / "static" / "index.html").read_text(encoding="utf-8")
        inside = page[page.index('<div id="prompter-container"'):]
        assert inside.index('id="read-strip"') < inside.index('id="topbar"')       # turned for the glass with the script
        assert "if (data.camerasPage) { camsPage.state(data.camerasPage); readStrip(); }" in page
        assert "(prompterActive() && document.body.classList.contains('cam-strip'))" in page

    def test_the_stick_scrolls_a_long_list_of_results(self):
        page = (Path(cameratest.__file__).parent / "static" / "index.html").read_text(encoding="utf-8")
        scroll = page[page.index("function padScroll("):]
        assert "scope.querySelector('.cp-box')" in scroll[:scroll.index("box.scrollTop +=")]
