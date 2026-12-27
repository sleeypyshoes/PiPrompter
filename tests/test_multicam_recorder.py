"""Rolling the cameras through the multicam engine (recorder.Multicam, 2026-12-21, the user's choice).

Start asks the engine to record on every camera and Stop to cut; as with Bluetooth only what each
camera reports is believed. The ready screen checks battery, card and connection before a read,
and a button anywhere gives a quick look at one camera at a time (the peek).
"""

import asyncio
from pathlib import Path

from autocue import recorder
from autocue.recorder import Multicam

STATIC = Path(__file__).parents[1] / "src" / "autocue" / "static"


class FakeEngine:
    """The multicam engine as the backend sees it: its state, and record_all."""

    def __init__(self, cams=None, up=True, obey=True):
        self.cams = cams if cams is not None else [
            {"id": "a7", "name": "A7 III", "connected": True, "recording": False, "battery": 80,
             "batteryMinutes": 90, "cardMinutes": 120, "error": ""},
            {"id": "nano", "name": "Nano", "connected": True, "recording": False, "battery": 99,
             "batteryMinutes": None, "cardMinutes": None, "error": ""}]
        self.up, self.obey, self.asked = up, obey, []

    async def status(self, url):
        if not self.up:
            return {"up": False, "cameras": [], "problem": "The multicam engine isn't running"}
        return {"up": True, "version": "0.9.9", "cameras": [dict(c) for c in self.cams], "problem": ""}

    async def record_all(self, url, on):
        self.asked.append(on)
        if self.obey is True:
            for c in self.cams:
                if c["connected"]:
                    c["recording"] = on
        elif self.obey:     # only these do as asked
            for c in self.cams:
                if c["id"] in self.obey:
                    c["recording"] = on
        return {c["id"]: None for c in self.cams if c["connected"]}


def make(engine, events=None):
    events = [] if events is None else events

    async def changed():
        return None
    m = Multicam("http://127.0.0.1:8080", lambda name, what, **kw: events.append((name, what)), changed,
                 status=engine.status, record_all=engine.record_all)
    m.confirm, m.step = 0.3, 0.01
    m.feed = quiet_feed                 # never a real engine's live feed from a test
    return m


async def quiet_feed(url):
    """A live feed that never says anything (and is never up)."""
    await asyncio.Event().wait()
    yield {}


def go(coro):
    return asyncio.run(coro)


class TestRollingAndCutting:
    def test_start_rolls_every_camera_and_says_so_only_when_they_do(self):
        engine, events = FakeEngine(), []
        m = make(engine, events)

        async def run():
            await m._read()
            missed = await m.roll()
            return missed, m.state()
        missed, state = go(run())
        assert missed == [] and engine.asked == [True]
        assert state["recording"] and state["rolling"] == 2
        assert ("A7 III", "roll_sent") in events and ("A7 III", "recording") in events and ("Nano", "recording") in events

    def test_a_camera_that_does_not_start_is_named(self):
        engine = FakeEngine(obey={"a7"})
        m = make(engine)
        missed = go(m.roll())
        assert missed == ["Nano"]
        state = m.state()
        assert not state["recording"] and state["rolling"] == 1
        assert next(c for c in state["cameras"] if c["name"] == "Nano")["error"] == "did not start recording"

    def test_a_camera_not_connected_is_named_and_the_rest_roll(self):
        engine = FakeEngine()
        engine.cams[1]["connected"] = False
        m = make(engine)
        assert go(m.roll()) == ["Nano"]
        assert m.state()["rolling"] == 1

    def test_stop_cuts_only_what_is_rolling(self):
        engine, events = FakeEngine(), []
        m = make(engine, events)
        go(m.roll())
        missed = go(m.cut())
        assert missed == [] and engine.asked == [True, False]
        assert ("A7 III", "stop_sent") in events and ("A7 III", "stopped") in events
        assert m.state()["rolling"] == 0

    def test_stop_with_nothing_rolling_sends_nothing(self):
        engine = FakeEngine()
        m = make(engine)
        assert go(m.cut()) == [] and engine.asked == []

    def test_the_engine_down_is_said_and_the_read_carries_on(self):
        m = make(FakeEngine(up=False))
        assert go(m.roll()) == ["multicam"]
        state = m.state()
        assert state["problem"] == "The multicam engine isn't running" and state["engine"]["up"] is False

    def test_the_session_names_each_camera_and_what_it_did(self):
        """The conform needs roll_sent, recording, stop_sent and stopped per camera, as with Bluetooth."""
        engine, events = FakeEngine(), []
        m = make(engine, events)
        go(m.roll())
        go(m.cut())
        kinds = [w for n, w in events if n == "Nano"]
        assert kinds.index("roll_sent") < kinds.index("recording") < kinds.index("stop_sent") < kinds.index("stopped")


class TestRecAllInMulticam:
    """REC ALL pressed on multicam's page or a phone: the prompter is told, so a freestyle shoot follows."""

    def test_cameras_started_and_stopped_elsewhere_are_reported(self):
        engine, told = FakeEngine(), []
        m = make(engine)
        m.every = 0.01

        async def on_record(on):
            told.append(on)
        m.on_record = on_record

        async def run():
            await m.connect()
            await asyncio.sleep(0.05)
            for c in engine.cams:
                c["recording"] = True       # REC ALL in multicam
            await asyncio.sleep(0.05)
            for c in engine.cams:
                c["recording"] = False
            await asyncio.sleep(0.05)
            await m.close()
        go(run())
        assert told == [True, False]

    def test_the_prompters_own_roll_is_not_news(self):
        engine, told = FakeEngine(), []
        m = make(engine)
        m.every = 0.01

        async def on_record(on):
            told.append(on)
        m.on_record = on_record

        async def run():
            await m.connect()
            await asyncio.sleep(0.03)
            await m.roll()
            await asyncio.sleep(0.05)
            await m.cut()
            await asyncio.sleep(0.05)
            await m.close()
        go(run())
        assert told == []

    def test_cameras_already_rolling_at_the_first_reading_start_nothing(self):
        engine, told = FakeEngine(), []
        for c in engine.cams:
            c["recording"] = True
        m = make(engine)
        m.every = 0.01

        async def on_record(on):
            told.append(on)
        m.on_record = on_record

        async def run():
            await m.connect()
            await asyncio.sleep(0.05)
            await m.close()
        go(run())
        assert told == []


class TestTheState:
    def test_cameras_carry_battery_and_card(self):
        m = make(FakeEngine())
        go(m._read())
        cam = m.state()["cameras"][0]
        assert cam == {"name": "A7 III", "address": "multicam:a7", "id": "a7", "connected": True, "recording": False,
                       "error": "", "battery": 80, "batteryMinutes": 90, "cardMinutes": 120}

    def test_minutes_are_whole(self):
        """The engine gives card time as 621.4: screens show 621."""
        from autocue.multicam_link import camera_of
        cam = camera_of({"id": "x", "name": "X", "state": {"connected": True, "storage": {"minutes": 621.4},
                                                          "battery_time": {"minutes": 89.6}}})
        assert cam["cardMinutes"] == 621 and cam["batteryMinutes"] == 90

    def test_it_is_offered_and_made(self):
        assert "multicam" in recorder.BACKENDS

        async def changed():
            return None
        made = recorder.make({"backend": "multicam", "multicam": {"url": "http://127.0.0.1:9999"}}, lambda *a, **k: None, changed)
        assert isinstance(made, Multicam) and made.url == "http://127.0.0.1:9999"


class TestTheScreens:
    def page(self):
        return (STATIC / "index.html").read_text(encoding="utf-8")

    def test_the_ready_screen_checks_each_camera(self):
        html = self.page()
        assert "function camIssue(c) {" in html
        for said in ("' not connected'", "' min of card'", "': battery '", "' min of battery'"):
            assert said in html
        assert "\"Multicam isn't running\"" in html

    def test_long_values_never_spill(self):
        """The user's photo of 21 Dec: wrapped values ran over their neighbours. A tile keeps its size and cuts them short."""
        html = self.page()
        assert ".sb-tile > span { display: block; padding: 0 2.2vw; overflow: hidden; text-overflow: ellipsis; }" in html
        assert "-webkit-line-clamp: 2;" in html
        assert "issues[0] + (issues.length > 1 ? `  +${issues.length - 1}` : '')" in html
        assert "`None of ${many} connected`" in html

    def test_record_warns_of_a_problem_and_goes_ahead(self):
        html = self.page()
        start = html[html.index("function recordStart() {"):html.index("function stepOn() {")]
        assert "if (issues.length) toast(issues.join('  ·  '), 'warning');" in start
        assert "sendWs({ type: 'start_prompting'" in start

    def test_the_peek_is_a_button_anywhere_one_camera_at_a_time(self):
        html = self.page()
        assert "peek: 'Look at a camera (again for the next, then off)'," in html
        assert "10: 'multicam', 11: 'peek', 12: 'back', 13: 'on' };" in html     # the left stick: Multicam (21 Dec)
        assert "peek: ['c']," in html and "peek: () => peekNext()," in html
        assert "if (!cams.open && !osk.open && controls.pad[i] === 'peek') { peekNext(); return; }" in html
        assert "/stream/${encodeURIComponent(cam.id)}?q=light" in html
        assert "document.getElementById('peek-img').removeAttribute('src');" in html

    def test_buttons_kept_from_before_get_the_peek(self):
        """Saved choices kept the right stick as Nothing, so the new default never reached them (21 Dec)."""
        html = self.page()
        assert "const PAD_ADDED = { 2: { 11: 'peek' }, 3: { 10: 'multicam' } };" in html
        assert "if (added && v < n && (a === 'none' || !a) && !taken) a = added;" in html
        assert "return { pad, keys, v: CONTROLS_V };" in html

    def test_the_remote_offers_multicam(self):
        html = (STATIC / "remote.html").read_text(encoding="utf-8")
        assert '<option value="multicam">Multicam: every camera in the multicam viewer</option>' in html
        assert "if (String(c.address).startsWith('multicam:')) {" in html


class TestTheCameraOfThisDevice:
    def test_start_rolls_it_without_being_set_up_and_a_later_choice_is_kept(self, monkeypatch):
        """On a phone or tablet multicam's cameras are chosen, once. On a Pi or a computer nothing changes."""
        monkeypatch.delenv("GORILLAGEAR_OWN_CAMERA", raising=False)
        config = {"recorder": {"backend": "off", "press": "pair"}, "line_check": {"keep_audio": False}}
        assert not recorder.for_our_own_camera(config) and config["recorder"]["backend"] == "off"
        monkeypatch.setenv("GORILLAGEAR_OWN_CAMERA", "127.0.0.1:8090")
        assert recorder.for_our_own_camera(config)
        assert config["recorder"] == {"backend": "multicam", "press": "pair"} and config["line_check"]["keep_audio"] is True
        config["recorder"]["backend"] = "off"
        assert not recorder.for_our_own_camera(config) and config["recorder"]["backend"] == "off"

    def test_cameras_already_set_up_are_left_alone(self, monkeypatch):
        """Someone with a Sony over Bluetooth keeps it."""
        monkeypatch.setenv("GORILLAGEAR_OWN_CAMERA", "127.0.0.1:8090")
        config = {"recorder": {"backend": "sony_ble"}}
        assert recorder.for_our_own_camera(config) and config["recorder"]["backend"] == "sony_ble"
