"""multicam's live feed (/ws, multicam's docs/prompter.md, 2026-12-21).

Recording started or stopped there, marks made there and live cuts come at once instead of from the
2 s state readings: a freestyle shoot follows REC ALL without the wait, marks reach the shoot, and
each cut goes into the session for the edit and the tally on the glass.
"""

import asyncio
from pathlib import Path

from autocue.freestyle_run import FreestyleRun
from autocue.recorder import Multicam

STATIC = Path(__file__).parents[1] / "src" / "autocue" / "static"


def go(coro):
    return asyncio.run(coro)


class Engine:
    def __init__(self):
        self.cams = [{"id": "a", "name": "Wide", "connected": True, "recording": False},
                     {"id": "b", "name": "Close", "connected": True, "recording": False}]
        self.api = 0

    async def status(self, url):
        return {"up": True, "version": "0.11.0", "api": self.api, "cameras": [dict(c) for c in self.cams], "problem": ""}

    async def record_all(self, url, on):
        for c in self.cams:
            c["recording"] = on
        return {c["id"]: None for c in self.cams}


def make(messages, events=None, changed_count=None):
    events = [] if events is None else events
    engine = Engine()

    async def changed():
        if changed_count is not None:
            changed_count.append(1)
    m = Multicam("http://127.0.0.1:8080", lambda name, what, **kw: events.append((name, what, kw)), changed,
                 status=engine.status, record_all=engine.record_all)
    m.confirm, m.step, m.every = 0.3, 0.01, 0.01

    async def feed(url):
        assert url == "ws://127.0.0.1:8080/ws"
        for msg in messages:
            await asyncio.sleep(0.01)
            yield msg
        await asyncio.Event().wait()
    m.feed = feed
    return m, engine, events


class TestTheFeed:
    def test_rec_all_there_is_told_at_once(self):
        told = []
        m, engine, events = make([
            {"type": "snapshot", "switcher": None, "take": None},
            {"type": "recording", "state": "started", "source": "all", "at": "x", "ts": 1,
             "cameras": [{"id": "a", "name": "Wide", "ok": True, "confirmed_at": "y"}]},
            {"type": "recording", "state": "stopped", "source": "all", "at": "x", "ts": 2, "cameras": []}])

        async def on_record(on):
            told.append(on)
        m.on_record = on_record

        async def run():
            await m.connect()
            await asyncio.sleep(0.1)
            assert m.live
            await m.close()
        go(run())
        assert told == [True, False]
        started = [e for e in events if e[1] == "recording_started"][0]
        assert started[2]["confirmed"] == {"a": "y"} and started[2]["source"] == "all"

    def test_with_the_feed_up_the_readings_do_not_report_it_too(self):
        told = []
        m, engine, _ = make([{"type": "snapshot"}])

        async def on_record(on):
            told.append(on)
        m.on_record = on_record

        async def run():
            await m.connect()
            await asyncio.sleep(0.05)
            for c in engine.cams:
                c["recording"] = True       # seen by a reading, but the feed said nothing
            await asyncio.sleep(0.05)
            await m.close()
        go(run())
        assert told == []

    def test_the_prompters_own_roll_coming_back_on_the_feed_is_not_news(self):
        told = []
        m, engine, _ = make([])

        async def on_record(on):
            told.append(on)
        m.on_record = on_record

        async def run():
            await m.roll()
            await m.event({"type": "recording", "state": "started", "ts": 5, "cameras": []})
        go(run())
        assert told == []

    def test_with_api_1_who_started_it_decides_not_the_timing(self):
        told = []
        m, engine, _ = make([])
        engine.api = 1                  # read with the cameras, as from multicam's /api/ping

        async def on_record(on):
            told.append(on)
        m.on_record = on_record

        async def run():
            await m.roll()
            # Ours, even long after: ignored. REC ALL pressed there straight after ours: reported
            await m.event({"type": "recording", "state": "started", "source": "piprompter", "ts": 5, "cameras": []})
            await m.event({"type": "recording", "state": "stopped", "source": "all", "ts": 6, "cameras": []})
        go(run())
        assert told == [False]

    def test_the_link_sends_who_asked(self):
        import inspect

        from autocue import multicam_link
        assert multicam_link.SOURCE == "piprompter"
        assert multicam_link.TEST_SOURCE == "piprompter-test"       # "Test my cameras": not a read, and no shoot
        assert inspect.signature(multicam_link.record_all).parameters["source"].default == multicam_link.SOURCE
        assert 'json={"on": bool(on), "source": source}' in inspect.getsource(multicam_link.record_all)

    def test_marks_made_outside_the_frame_reach_the_shoot_and_framed_ones_do_not(self):
        marks = []
        m, _, _ = make([])

        async def on_mark(t):
            marks.append(t)
        m.on_mark = on_mark

        async def run():
            await m.event({"type": "freestyle_mark", "ts": 1798047201330, "framed": False, "source": "page"})
            await m.event({"type": "freestyle_mark", "ts": 1798047202000, "framed": True, "source": "page"})
        go(run())
        assert marks == [1798047201.33]

    def test_cuts_in_a_take_go_into_the_session(self):
        m, _, events = make([])

        async def run():
            await m.event({"type": "switch", "camera_id": "b", "camera_name": "Close", "at": "t", "ts": 9,
                           "take_id": "20261221-173314", "countdown": True, "source": "pad"})
            await m.event({"type": "switch", "camera_id": "a", "camera_name": "Wide", "at": "t", "ts": 10,
                           "take_id": None, "countdown": False, "source": "page"})
        go(run())
        cuts = [e for e in events if e[1] == "switch"]
        assert len(cuts) == 1           # a cut with nothing recording is not logged
        name, _, kw = cuts[0]
        assert name == "Close" and kw["camera_id"] == "b" and kw["countdown"] is True and kw["take"] == "20261221-173314"

    def test_a_takes_start_says_which_camera_is_live(self):
        """multicam sends no cut for the camera live as a take starts: its switcher's state says."""
        def start(switcher):
            m, _, events = make([])

            async def run():
                await m.event({"type": "switcher", "switcher": switcher})
                await m.event({"type": "take", "take": {"id": "t1", "recording": True, "started": {"at": "t", "ts": 1798047194215}}})
                await m.event({"type": "take", "take": {"id": "t1", "recording": False}})
            go(run())
            assert events[1] == ("multicam", "take_ended", {"id": "t1"})
            return events[0]
        assert start({"on": True, "camera_id": "a", "camera_name": "Wide"}) == (
            "multicam", "take_started", {"id": "t1", "ts": 1798047194215, "live": "Wide", "live_id": "a"})
        for nobody in ({"on": False, "camera_id": "a", "camera_name": "Wide"}, None):       # live switching is off
            assert start(nobody) == ("multicam", "take_started", {"id": "t1", "ts": 1798047194215})

    def test_the_tally_is_the_live_camera_and_the_next(self):
        count = []
        m, _, _ = make([], changed_count=count)

        async def run():
            await m.event({"type": "switcher", "switcher": {"on": True, "camera_id": "a", "camera_name": "Wide",
                           "pending": {"camera_id": "b", "camera_name": "Close", "cut_ts": 7, "remaining_ms": 3000}}})
        go(run())
        assert m.state()["tally"] == {"camera": "Wide", "id": "a", "next": "Close", "cutTs": 7}
        assert count
        go(m.event({"type": "switcher", "switcher": {"on": False}}))
        assert m.state()["tally"] is None

    def test_an_https_engine_is_reached_over_wss(self):
        m, _, _ = make([])
        m.url = "https://studio.example:8443"
        assert m._ws_url() == "wss://studio.example:8443/ws"


class FakeServer:
    is_prompting = False


class TestMarksAtATimeOfDay:
    def test_a_mark_from_multicam_lands_at_its_time_in_the_shoot(self):
        run = FreestyleRun(FakeServer(), clock=lambda: 413.0, wall=lambda: 1013.0)
        run.on, run.started, run.mono = True, 1000.0, 400.0

        async def tell():
            return None
        run._tell = tell
        go(run.mark_wall(1012.5))
        assert run.marks == [412.5]

    def test_none_when_no_shoot_is_on(self):
        run = FreestyleRun(FakeServer())
        go(run.mark_wall(5.0))
        assert run.marks == []


def page():
    return (STATIC / "index.html").read_text(encoding="utf-8")


class TestThePageAndMulticam:
    def test_multicams_mark_is_logged_with_its_time(self):
        html = page()
        assert "} else if (d.mark) {" in html
        assert "sendWs({ type: 'freestyle_mark', ts: isNaN(ts) ? Date.now() : ts });" in html

    def test_captions_go_into_multicams_page_when_it_can_show_them(self):
        html = page()
        assert "cams.captions = !!d.captions;" in html
        assert "w.postMessage({ type: 'multicam-captions', phrases: show ? last : [] }, '*');" in html
        assert "show && !theirs ?" in html

    def test_lb_and_rb_reach_multicam_from_the_bar_too(self):
        assert "if ((i === 4 || i === 5) && cams.ready) { camsPad(CAMS_PAD[i]); return; }" in page()

    def test_menu_stops_cameras_rolling_without_a_shoot(self):
        html = page()
        assert "else if (camsRolling) { sendWs({ type: 'stop_cameras' }); toast('Stopping the cameras'); }" in html

    def test_the_live_camera_shows_beside_rec(self):
        html = page()
        assert '<span id="tally-badge" hidden></span>' in html
        assert "tally.innerHTML = 'LIVE: ' + escapeHtml(t.camera)" in html

    def test_one_pill_in_the_same_corner_on_both_screens(self):
        html = page()
        assert html.count('class="sb-seg side-pill"') == 2
        assert ".side-pill { position: absolute; top: var(--pill-top); left: var(--pill-left);" in html
        assert "sb-cams-btn" not in html        # the second "Multicam" on the Camera row has gone


def told_cam(recording=False, battery=60, id="a", name="Wide"):
    return {"id": id, "name": name, "state": {"connected": True, "recording": recording, "battery": battery}}


class TestTheFeedSavesReadings:
    """With the feed up and telling of its cameras, the engine is only read now and then (it was twice every 2 s)."""

    @staticmethod
    def engine_with(steps):
        """A feed played by `steps` (messages, or waits in seconds), then left open unless it ends in "drop"."""
        m, engine, events = make([])
        engine.cams = [{"id": "a", "name": "Wide", "connected": True, "recording": False, "battery": 60}]
        reads = []
        was = engine.status

        async def status(url):
            reads.append(1)
            return await was(url)
        m._status = status

        async def feed(url):
            for s in steps:
                if s == "drop":
                    return
                if isinstance(s, (int, float)):
                    await asyncio.sleep(s)
                else:
                    yield s
            await asyncio.Event().wait()
        m.feed = feed
        return m, engine, events, reads

    @staticmethod
    def run(m, during):
        async def go():
            await m.connect()
            await during()
            await m.close()
        asyncio.run(go())

    def test_hardly_read_while_the_feed_tells(self):
        m, _, _, reads = self.engine_with([{"type": "snapshot", "cameras": [told_cam()]}])
        self.run(m, lambda: asyncio.sleep(0.4))
        assert len(reads) <= 4              # connecting, the watch's first, and once for the snapshot

    def test_a_feed_that_gives_no_cameras_changes_nothing(self):
        m, _, _, reads = self.engine_with([{"type": "snapshot"}])
        self.run(m, lambda: asyncio.sleep(0.4))
        assert len(reads) > 8

    def test_what_the_feed_says_of_a_camera_is_shown_and_logged(self):
        m, _, events, reads = self.engine_with([{"type": "snapshot", "cameras": [told_cam()]}, 0.1,
                                                {"type": "camera", "camera": told_cam(True, 41)}])
        seen = []

        async def later():
            await asyncio.sleep(0.25)
            seen.append(m.state()["cameras"][0])
        self.run(m, later)
        assert seen[0]["recording"] is True and seen[0]["battery"] == 41
        assert [e[1] for e in events if e[0] == "Wide"].count("recording") == 1
        assert len(reads) <= 4

    def test_when_it_drops_the_engine_is_read_at_once_and_often_again(self):
        m, _, _, reads = self.engine_with([{"type": "snapshot", "cameras": [told_cam()]}, 0.2, "drop"])
        counts = []

        async def during():
            await asyncio.sleep(0.12)
            counts.append(len(reads))
            await asyncio.sleep(0.5)
            counts.append(len(reads))
        self.run(m, during)
        assert counts[0] <= 4 and counts[1] - counts[0] > 8

    def test_a_camera_started_on_its_own_body_starts_nothing_even_when_the_feed_goes(self):
        m, engine, _, _ = self.engine_with([{"type": "snapshot", "cameras": [told_cam()]}, 0.05,
                                            {"type": "camera", "camera": told_cam(True)}, 0.05, "drop"])
        told = []

        async def on_record(on):
            told.append(on)
        m.on_record = on_record

        async def during():
            await asyncio.sleep(0.05)
            engine.cams[0]["recording"] = True
            await asyncio.sleep(0.3)
        self.run(m, during)
        assert told == []

    def test_a_reading_begun_before_the_feed_spoke_does_not_undo_it(self):
        m, _, _, _ = self.engine_with([])

        async def go():
            await m._read()
            m._cameras_told([told_cam()])
            was = m._status

            async def slow(url):
                got = await was(url)
                m._cameras_told([told_cam(True)], one=True)
                return got
            m._status = slow
            await m._read()
            return m.cameras[0]["recording"]
        assert asyncio.run(go()) is True

    def test_the_feed_before_the_first_reading_loses_no_camera(self):
        m, _, _, _ = self.engine_with([])

        async def go():
            m._cameras_told([told_cam()])
            await m._read()
            return [c["name"] for c in m.cameras]
        assert asyncio.run(go()) == ["Wide"]

    def test_a_camera_not_known_has_the_list_read_again(self):
        m, _, _, _ = self.engine_with([])

        async def go():
            await m._read()
            m._cameras_told([told_cam()])
            m._look.clear()
            m._cameras_told([told_cam(id="new", name="New")], one=True)
            return m._look.is_set(), len(m.cameras)
        assert asyncio.run(go()) == (True, 1)
