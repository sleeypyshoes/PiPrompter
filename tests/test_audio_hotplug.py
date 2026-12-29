"""
Tests for hot-plugging mics: finding a mic by name when its number changes,
noticing it go silent when unplugged, and picking it up again.
"""

from types import SimpleNamespace

import pytest

import autocue.main as main_mod
from autocue.audio import AudioCapture, base_name, device_name, find_input, sound_cards
from autocue.main import AutocueApp

VOCASTER = "Vocaster One USB: Audio (hw:1,0)"


def devices(*names):
    return [{"index": i, "name": n, "channels": 2} for i, n in enumerate(names)]


class TestFindByName:
    def test_base_name_drops_card_number(self):
        """The ALSA card number changes on replug; the rest of the name doesn't."""
        assert base_name(VOCASTER) == "Vocaster One USB: Audio"
        assert base_name("Focusrite USB (2)") == "Focusrite USB"
        assert base_name("MacBook Pro Microphone") == "MacBook Pro Microphone"

    def test_found_after_number_shift(self):
        """Plugging in another USB device moves the mic to a new number."""
        devs = devices("bcm2835 Headphones", "USB Camera: Audio (hw:1,0)",
                       "Vocaster One USB: Audio (hw:2,0)")
        assert find_input(VOCASTER, devs) == 2

    def test_exact_name_preferred(self):
        devs = devices("Mic (hw:3,0)", VOCASTER)
        assert find_input(VOCASTER, devs) == 1

    def test_missing(self):
        """An unplugged mic isn't found."""
        assert find_input(VOCASTER, devices("bcm2835 Headphones")) is None
        assert find_input(None, devices("x")) is None

    def test_device_name(self):
        assert device_name(1, devices("a", VOCASTER)) == VOCASTER
        assert device_name(None, devices("a")) is None
        assert device_name(7, devices("a")) is None

    def test_sound_cards(self, tmp_path):
        """The Linux card list is read as text; elsewhere there is none."""
        f = tmp_path / "cards"
        f.write_text(" 0 [USB ]: USB-Audio\n", encoding="utf-8")
        assert "USB-Audio" in sound_cards(str(f))
        assert sound_cards(str(tmp_path / "missing")) is None


class TestIsAlive:
    def test_silent_device_is_dead(self):
        """No audio from the device for 2 s means it's gone (unplugged)."""
        cap = AudioCapture()
        cap.running = True
        cap.stream = object()
        cap.opened_at = 100.0
        assert cap.is_alive(now=101.0)
        assert not cap.is_alive(now=103.0)
        cap.last_callback = 102.5
        assert cap.is_alive(now=103.0)

    def test_closed_is_dead(self):
        assert not AudioCapture().is_alive()


# --------------------------------------------------------------- the app


class FakeCapture:
    opened: list = []

    def __init__(self, chunk_duration_ms=100, device=None, channel=None, full=False, rate=0, gain_db=0.0):
        self.device = device
        self.want_rate, self.rate, self.gain_db = rate, rate or 48000, gain_db
        self.description = f"device {device}"
        self.alive = True
        self.stopped = False
        self.last_chunk_time = 0.0

    def start(self):
        FakeCapture.opened.append(self.device)

    def stop(self):
        self.stopped = True

    def set_gain(self, db):
        self.gain_db = db

    def is_alive(self, timeout=2.0, now=None):
        return self.alive


class FakeServer:
    def __init__(self):
        self.sent = []

    async def broadcast(self, message):
        self.sent.append(message)


class FakeTranscriber:
    def __init__(self):
        self.resets = 0

    def reset(self):
        self.resets += 1


@pytest.fixture
def app(monkeypatch):
    world = {"cards": "card A\n", "devices": devices("Headphones", VOCASTER), "rescans": 0}

    def rescan():
        world["rescans"] += 1

    monkeypatch.setattr(main_mod, "sound_cards", lambda: world["cards"])
    monkeypatch.setattr(main_mod, "rescan_devices", rescan)
    monkeypatch.setattr(main_mod, "find_input", lambda name: find_input(name, world["devices"]))
    monkeypatch.setattr(main_mod, "AudioCapture", FakeCapture)
    FakeCapture.opened = []
    a = AutocueApp(audio_device=1, audio_device_name=VOCASTER)
    a.server = FakeServer()
    a.transcriber = FakeTranscriber()   # prompting
    a.world = world
    return a


async def check(app):
    app._next_audio_check = 0.0
    app._next_mic_retry = 0.0
    await app._check_audio_hotplug()


class TestHotplug:
    async def test_opens_by_name(self, app):
        """The mic opens at whatever number its name has now."""
        app.world["devices"] = devices("Headphones", "Camera (hw:1,0)", "Vocaster One USB: Audio (hw:2,0)")
        assert await app._start_audio()
        assert FakeCapture.opened == [2]

    async def test_missing_mic_reported(self, app):
        """Starting with the mic unplugged says so instead of opening another one."""
        app.world["devices"] = devices("Headphones")
        assert not await app._start_audio()
        assert app.audio is None and app._mic_missing
        assert "isn't connected" in app.server.sent[-1]["message"]

    async def test_unplug_and_replug_mid_take(self, app):
        """Unplugged: closed and reported. Plugged back in: reopened, the
        recogniser reset, and every screen told."""
        await app._start_audio()
        await check(app)                       # first look: remembers the card list
        app.audio.alive = False                # mic goes silent
        app.world["cards"] = "card B\n"
        app.world["devices"] = devices("Headphones")
        await check(app)
        assert app.audio is None and app._mic_missing
        assert any(m.get("flash") == "Mic lost" for m in app.server.sent)

        app.world["cards"] = "card A\n"        # plugged back in
        app.world["devices"] = devices("Headphones", "Vocaster One USB: Audio (hw:3,0)")
        await check(app)
        assert app.audio is not None and not app._mic_missing
        assert FakeCapture.opened[-1] == 1
        assert any(m.get("flash") == "Mic back" for m in app.server.sent)
        assert app.transcriber.resets >= 1

    async def test_new_device_refreshes_lists(self, app):
        """Plugging something in while idle rescans and tells the screens."""
        app.transcriber = None                 # not prompting
        await check(app)
        app.world["cards"] = "card A\ncard B\n"
        await check(app)
        assert app.world["rescans"] >= 1
        assert app.server.sent[-1] == {"type": "audio_devices_changed"}

    async def test_working_mic_reopened_around_rescan(self, app):
        """A change while the mic works: it is reopened (PortAudio can't rescan
        with a stream open) and keeps listening."""
        await app._start_audio()
        await check(app)
        first = app.audio
        app.world["cards"] = "card A\ncard B\n"
        await check(app)
        assert first.stopped and app.audio is not None and app.audio is not first

    async def test_only_the_chosen_mic_going_makes_it_unheard(self, app):
        """What was heard of it holds until it is unplugged itself, with the mic open or closed."""
        from autocue.soundpage import Ear
        app.server.ear, app.transcriber = Ear(), None
        app.server.ear.met = True
        await check(app)
        app.world["cards"] = "card A\ncard B\n"
        await check(app)
        assert app.server.ear.met
        app.world.update(cards="card B\n", devices=devices("Headphones"))
        await check(app)
        assert not app.server.ear.met

    async def test_not_waiting_when_stopped(self, app):
        """Stopping prompting stops waiting for the mic."""
        app.world["devices"] = devices("Headphones")
        await app._start_audio()
        await app._cleanup_audio_and_transcriber()
        assert not app._mic_missing


class TestServerList:
    async def test_selected_found_by_name(self, tmp_path, monkeypatch):
        """/audio-devices marks the chosen mic by name, or says it's missing."""
        import json

        import autocue.server as server_mod
        from autocue.server import WebServer
        srv = WebServer(samples_dir=str(tmp_path), takes_dir=str(tmp_path / "t"))
        monkeypatch.setattr(server_mod, "rescan_devices", lambda: None)
        monkeypatch.setattr(server_mod, "load_config",
                            lambda: {"audio_device": 1, "audio_device_name": VOCASTER})
        monkeypatch.setattr(server_mod, "input_devices",
                            lambda: devices("Headphones", "Cam (hw:1,0)", "Vocaster One USB: Audio (hw:2,0)"))
        data = json.loads((await srv._handle_get_audio_devices(None)).text)
        assert data["selected"] == 2 and not data["missing"]
        monkeypatch.setattr(server_mod, "input_devices", lambda: devices("Headphones"))
        data = json.loads((await srv._handle_get_audio_devices(None)).text)
        assert data["selected"] is None and data["missing"]


class TestLevelMeter:
    """The mic's level for the remote: measured from the sound read, and the mic opened for it when idle."""

    def chunk(self, peak):
        import numpy as np
        return (np.sin(np.arange(1600) / 5.0) * peak * 32767).astype("<i2").tobytes()

    def server(self, tmp_path):
        from autocue.server import WebServer
        s = WebServer(takes_dir=str(tmp_path / "takes"))
        s.audio_idle = lambda: False
        return s

    async def test_the_level_is_in_decibels_below_full_scale(self, tmp_path):
        import json
        s = self.server(tmp_path)
        assert s.meter_wanted() is False
        first = json.loads((await s._handle_level(None)).body)
        assert s.meter_wanted() is True and first["open"] is False and first["now"] == -100.0 and first["missing"] is False
        s.note_level(self.chunk(0.5))
        level = s.level()
        assert level["open"] is True and level["peak"] == pytest.approx(-6.0, abs=0.2)
        assert level["average"] == pytest.approx(-9.0, abs=0.3) and level["clipping"] is False
        s.note_level(self.chunk(1.0))
        assert s.level()["clipping"] is True and s.level()["peak"] == pytest.approx(0.0, abs=0.1)

    async def test_nothing_after_a_while_is_a_missing_mic(self, tmp_path):
        s = self.server(tmp_path)
        await s._handle_level(None)
        s.meter_since -= 5
        assert s.level()["missing"] is True
        # Digital silence is a mic that is there and sending nothing: not missing
        s.note_level(bytes(3200))
        assert s.level()["missing"] is False and s.level()["peak"] == -100.0 and s.level()["open"] is True

    async def test_a_mic_studio_has_for_a_moment_is_not_missing(self, tmp_path):
        """The meter on the remote says so, not that there is no microphone."""
        import time
        s = self.server(tmp_path)
        await s._handle_level(None)
        s.meter_since -= 5
        s.lent_until = time.monotonic() + 5
        assert s.level()["missing"] is False and s.level()["lent"] is True

    async def test_the_mic_is_opened_for_the_meter_and_closed_after(self, app):
        app.transcriber = None                  # not prompting
        noted = []
        app.server.listeners = []
        app.server.note_level = noted.append
        app.server.note_speech = lambda _chunk: None
        app.server.practice = SimpleNamespace(feed=lambda _chunk, _at: None)
        app.server.spoken = app.server.practice
        app.server.meter_until = float("inf")
        wanted = [True]
        app.server.meter_wanted = lambda: wanted[0]
        FakeCapture.get_chunk = lambda self, timeout=0.05: b"\x01\x00" * 800
        FakeCapture.sample_rate = 16000
        try:
            await app._meter_tick()
            assert FakeCapture.opened == [1] and app._meter_audio is True and len(noted) == 1
            assert app.server.sent == []        # opened without a word to the screens
            capture = app.audio
            wanted[0] = False
            await app._meter_tick()
            assert capture.stopped is True and app.audio is None and app._meter_audio is False
        finally:
            del FakeCapture.get_chunk, FakeCapture.sample_rate

    async def test_a_mic_open_for_prompting_is_left_alone(self, app):
        await app._start_audio()
        capture = app.audio
        app.server.meter_wanted = lambda: False
        await app._meter_tick()                 # prompting (a transcriber is loaded)
        assert app.audio is capture and capture.stopped is False

    def test_the_remote_has_the_meter_and_the_groups(self):
        from pathlib import Path
        page = (Path(__file__).parent.parent / "src" / "autocue" / "static" / "remote.html").read_text(encoding="utf-8")
        for needle in ('id="mic-check"', "fetch('/level')", "SET_GROUPS", "['Sound', ['Audio', 'Sound check', 'Sound cleaning']]",
                       # Each section is a line that opens, some with their own switch; Footage is three of them
                       "const SEC_LINE", "'Card reader': { sw: 'ft-card'", "'Camera Wi-Fi': { sw: 'ft-ftp'",
                       '<div class="section-title">After filming</div>', "grid-template-columns: 1fr 1fr 1fr 1.2fr 1.5fr"):
            assert needle in page, needle
        # A switch on a section's line is a setting that exists
        import re as _re
        for ident in _re.findall(r"(?:sw|sel|sum|opt): '([a-z-]+)'", page[page.index("const SEC_LINE"):page.index("(function groupSettings")]):
            assert f'id="{ident}"' in page, ident
        # Every section of the settings has a group to go in
        import re
        start = page.index('id="tab-settings"')
        titles = re.findall(r'<div class="section-title">(?:<span>)?([^<]+)', page[start:page.index("</section>", start)])
        groups = page[page.index("const SET_GROUPS"):page.index("(function groupSettings")]
        assert titles and all(f"'{t.strip()}'" in groups for t in titles), titles


class TestGainAndRate:
    """The mic turned up or down in decibels, and the sample rate asked of it."""

    def test_the_gain_is_in_what_is_recognised_and_what_is_recorded(self, tmp_path):
        import numpy as np
        from autocue.audio import AudioConverter, MasterTape
        from autocue.wavs import read_wav
        tone = (np.sin(np.arange(4800) / 10.0) * 0.1).astype(np.float32)
        converter = AudioConverter(in_rate=16000, dtype=np.float32, out_rate=16000)
        plain = np.frombuffer(converter.process(tone.tobytes()), dtype="<i2")
        converter.gain = 10 ** (6 / 20)
        louder = np.frombuffer(converter.process(tone.tobytes()), dtype="<i2")
        assert np.abs(louder).max() / np.abs(plain).max() == pytest.approx(1.995, abs=0.01)
        tape = MasterTape(tmp_path / "run.wav", 48000, 1, np.float32, None, 32)
        tape.gain = 0.5
        tape.add(1.0, tone.tobytes())
        tape.close()
        _rate, samples = read_wav(tmp_path / "run.wav")[:2]
        assert np.abs(np.asarray(samples)).max() == pytest.approx(0.05, abs=0.001)

    def test_the_gain_is_held_within_its_range_and_reaches_a_run_under_way(self):
        capture = AudioCapture(gain_db=6)
        assert capture.gain == pytest.approx(1.995, abs=0.01)
        capture.set_gain(99)
        assert capture.gain_db == 24.0
        capture.set_gain(-99)
        assert capture.gain_db == -24.0 and capture.gain == pytest.approx(0.063, abs=0.001)

        class Part:
            gain = 1.0
        capture.converter, capture.master = Part(), Part()
        capture.set_gain(-6)
        assert capture.converter.gain == capture.master.gain == pytest.approx(0.501, abs=0.001)

    def test_the_rate_asked_for_is_tried_first_then_the_mics_own(self):
        info = {"max_input_channels": 1, "default_samplerate": 48000}
        asked = AudioCapture(full=True, rate=96000)._candidate_settings(info)
        assert [c[0] for c in asked][:4] == [96000, 96000, 48000, 48000]
        own = AudioCapture(full=True)._candidate_settings(info)
        assert own[0][0] == 48000

    async def test_the_mic_is_opened_with_the_settings_from_the_remote(self, app):
        class Check:
            settings = {"gain_db": 4.0, "audio_rate": 44100}
        app.server.line_check = Check()
        await app._start_audio()
        assert app.audio.want_rate == 44100 and app.audio.gain_db == 4.0
        # Turned in the remote while the mic is open: it follows
        Check.settings = {"gain_db": -3.0, "audio_rate": 44100}
        app.server.meter_wanted = lambda: False
        await app._meter_tick()
        assert app.audio.gain_db == -3.0 and app.server.mic_opened == {"rate": 44100, "asked": 44100}

    async def test_the_settings_are_saved_within_their_limits(self, tmp_path, monkeypatch):
        import json
        import autocue.server as srv
        kept = {}
        monkeypatch.setattr(srv, "load_config", lambda: dict(kept))
        monkeypatch.setattr(srv, "save_config", lambda config: kept.update(config) or True)
        server = srv.WebServer(takes_dir=str(tmp_path / "takes"))

        class Asked:
            def __init__(self, body):
                self.body = body

            async def json(self):
                return self.body
        out = json.loads((await server._handle_line_check_save(Asked({"gain_db": 40, "audio_rate": 96000}))).body)
        assert out["gain_db"] == 24.0 and out["audio_rate"] == 96000
        out = json.loads((await server._handle_line_check_save(Asked({"gain_db": -2.5, "audio_rate": 12345}))).body)
        assert out["gain_db"] == -2.5 and out["audio_rate"] == 96000        # a rate that is not offered is not taken

    def test_the_remote_has_the_controls(self):
        from pathlib import Path
        page = (Path(__file__).parent.parent / "src" / "autocue" / "static" / "remote.html").read_text(encoding="utf-8")
        for needle in ('id="mic-gain"', 'id="mic-rate"', "gain_db: db", "fetch('/storage')", "/storage/clear", "/storage/browse", 'id="st-places"'):
            assert needle in page
        mic = page[page.index('<b>The microphone, in detail</b>'):page.index('<div class="section-title">Speech model')]
        assert 'id="lc-bits"' in mic         # the bit depth sits with the other sound settings


class TestNoMicAtAll:
    """With every mic unplugged there is no default input: the list is empty, not an error."""

    def test_the_list_is_empty_and_says_so(self, monkeypatch):
        import autocue.audio as audio

        def no_default(device=None, kind=None):
            if kind == "input":
                raise audio.sd.PortAudioError("Error querying device -1")
            return [{"name": "bcm2835 Headphones", "hostapi": 0, "max_input_channels": 0}]
        monkeypatch.setattr(audio.sd, "query_hostapis", lambda: [{"name": "ALSA"}, {"name": "OSS"}])
        monkeypatch.setattr(audio.sd, "query_devices", no_default)
        assert audio._get_default_hostapi_index() == 0
        assert audio.input_devices() == []
