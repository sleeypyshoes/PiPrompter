"""
Tests for hot-plugging mics: finding a mic by name when its number changes,
noticing it go silent when unplugged, and picking it up again.
"""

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

    def __init__(self, chunk_duration_ms=100, device=None, channel=None, full=False):
        self.device = device
        self.description = f"device {device}"
        self.alive = True
        self.stopped = False

    def start(self):
        FakeCapture.opened.append(self.device)

    def stop(self):
        self.stopped = True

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
