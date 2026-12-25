"""
Headsets on the Audio page: connecting, pairing and having one back (asked for on 2026-12-22, when the
headset dropped out in the middle of setting up), and the sound sent to it always in one form, as
changing it crashed the Pi's Bluetooth.
"""

from __future__ import annotations

import asyncio

import numpy as np
import pytest

from autocue import monitor, soundpage
from autocue.monitor import Monitor

from .test_devices import FakeCtl
from .test_recorder import server as server  # noqa: F401 - the fixture
from .test_sound_monitor import fake_aplay, proc
from .test_sound_page import desk as desk  # noqa: F401 - the fixture
from .test_sound_page import do, kept

HEADSET = "02:00:00:00:00:14"
MUSIC = f"bluealsa:DEV={HEADSET},PROFILE=a2dp"


class Radio(FakeCtl):
    """A Pi whose headset can be switched off, and a search that can be stopped."""

    def __init__(self):
        super().__init__()
        self.off, self.slow = False, None

    async def _ask(self, *args, wait=20.0):
        if self.slow is not None and args[0] in ("connect", "--timeout"):
            await self.slow.wait()
        if self.off and args[0] == "connect":
            self.asked.append(args)
            return 1, "Failed to connect"
        return await super()._ask(*args, wait=wait)


@pytest.fixture
def phones(desk, tmp_path, monkeypatch):  # noqa: F811
    radio = desk.bluetooth = Radio()
    radio.paired_now[HEADSET] = "ATH-M50xBT2"
    root, listed = proc(tmp_path), monitor.outputs
    monkeypatch.setattr(monitor, "bluetooth_sinks", lambda *a: radio.connected & {HEADSET})
    for where in ("autocue.soundpage.sound_outputs", "autocue.server.sound_outputs"):
        monkeypatch.setattr(where, lambda paired: listed(paired, {a: {"play", "call-play"} for a in radio.connected}, root))
    monkeypatch.setattr(soundpage.SoundPage, "PAUSE", 0.0)
    return desk


class TestConnecting:
    async def test_it_is_listed_and_one_press_connects_it_and_listens_through_it(self, phones):
        before = await phones.sound_page.state()
        assert [o["ready"] for o in before["outs"] if o["id"] == "bt:" + HEADSET] == [False]
        assert not any(o["id"].startswith("btcall:") for o in before["outs"])
        mic = kept(phones).get("audio_device_name"), before["mic"]["name"]
        status, d = await do(phones, "connect", HEADSET)
        assert status == 200 and d["trouble"] == {} and d["doing"] == "" and d["out"]["away"] is None
        assert [o["id"] for o in d["outs"] if o["on"]] == ["bt:" + HEADSET]
        # The headset has a mic, and the one in use is still the one in use
        assert (kept(phones).get("audio_device_name"), d["mic"]["name"]) == mic
        assert any(t.get("type") == "sound_page" and t["doing"] == "Connecting to ATH-M50xBT2" for t in phones.told)

    async def test_switched_off_it_says_so_and_offers_it_again(self, phones):
        phones.bluetooth.off = True
        _, d = await do(phones, "connect", HEADSET)
        assert d["trouble"] == {"what": "connect", "address": HEADSET, "say": "ATH-M50xBT2 wasn't found. Is it switched on, and near?"}
        phones.bluetooth.off = False
        assert (await do(phones, "connect", HEADSET))[1]["trouble"] == {}

    async def test_connected_with_no_sound_is_told_apart(self, phones, monkeypatch):
        monkeypatch.setattr(monitor, "bluetooth_sinks", lambda *a: set())
        _, d = await do(phones, "connect", HEADSET)
        assert d["trouble"]["say"] == "ATH-M50xBT2 is connected, but it can't play sound yet"

    async def test_one_thing_at_a_time_and_only_sound_devices(self, phones):
        phones.bluetooth.slow = asyncio.Event()
        first = asyncio.create_task(do(phones, "connect", HEADSET))
        await asyncio.sleep(0.05)
        assert (await do(phones, "connect", HEADSET))[0] == 409
        phones.bluetooth.slow.set()
        assert (await first)[0] == 200
        assert (await do(phones, "connect", "02:00:00:00:00:12"))[0] == 409       # the game controller
        assert (await do(phones, "connect", None))[0] == 409

    async def test_dropped_out_it_is_said_until_it_is_back(self, phones):
        await do(phones, "connect", HEADSET)
        phones.bluetooth.connected.clear()
        phones.headset_lost = HEADSET
        away = (await phones.sound_page.state())["out"]["away"]
        assert away == {"address": HEADSET, "name": "ATH-M50xBT2", "dropped": True}
        assert (await do(phones, "connect", HEADSET))[1]["out"]["away"] is None and phones.headset_lost == ""

    async def test_the_watch_sees_it_go_and_come_back(self, phones, monkeypatch):
        real = asyncio.sleep
        monkeypatch.setattr("autocue.server.asyncio.sleep", lambda s: real(0.01))
        phones.bluetooth.connected.add(HEADSET)
        watch = asyncio.create_task(phones._sound_watch())
        await real(0.3)
        phones.bluetooth.connected.clear()
        await real(0.3)
        lost = phones.headset_lost
        phones.bluetooth.connected.add(HEADSET)
        await real(0.3)
        watch.cancel()
        assert lost == HEADSET and phones.headset_lost == ""


class TestANewOne:
    async def test_found_and_paired_and_listened_through(self, phones):
        del phones.bluetooth.paired_now[HEADSET]
        _, d = await do(phones, "find")
        assert [f["name"] for f in d["found"]] == ["ATH-M50xBT2"]       # not the pedal and not the television
        _, d = await do(phones, "pair", HEADSET)
        assert d["found"] is None and d["trouble"] == {} and [o["id"] for o in d["outs"] if o["on"]] == ["bt:" + HEADSET]

    async def test_none_found_and_the_list_closed(self, phones):
        _, d = await do(phones, "find")
        assert d["found"] == [] and d["trouble"]["say"].startswith("None found")
        assert (await do(phones, "leave"))[1]["trouble"] == {}

    async def test_never_looked_for_during_a_read(self, phones):
        phones.is_prompting = True
        for what in ("find", "pair"):
            assert (await do(phones, what, HEADSET))[0] == 409
        assert (await phones._handle_devices_scan(None)).status == 409
        assert not any("scan" in a for a in phones.bluetooth.asked)

    async def test_a_read_that_starts_stops_the_search(self, phones):
        class Child:
            killed = False
            def kill(self):
                self.killed = True
        child = phones.bluetooth._looking = Child()
        phones.bluetooth.stop_looking()
        assert child.killed
        import inspect
        for start in (phones._on_start_prompting_message, phones._on_start_freestyle_message):
            assert "self.bluetooth.stop_looking()" in inspect.getsource(start)


class TestOneFormOfSound:
    @pytest.mark.parametrize("rate", [8000, 16000, 44100, 48000, 96000])
    def test_any_rate_in_pieces_comes_out_as_one_smooth_stereo_sound(self, rate):
        live = Monitor(set(), lambda: rate, lambda: None)
        n = np.arange(rate)
        sound = np.rint(8000 * np.sin(2 * np.pi * 300 * n / rate)).astype("<i2")
        out = np.frombuffer(b"".join(live._steady(p.tobytes(), rate) for p in np.array_split(sound, 37)), "<i2").reshape(-1, 2)
        assert abs(len(out) - 48000) <= 6 and (out[:, 0] == out[:, 1]).all()
        want = 8000 * np.sin(2 * np.pi * 300 * np.arange(len(out)) / 48000)
        late = min(np.abs(out[200:-200, 0] - np.roll(want, k)[200:-200]).max() for k in range(8))
        assert late < 500, late

    async def test_the_mics_rate_changing_never_opens_the_headset_again(self, tmp_path, monkeypatch):
        """What crashed the Pi's Bluetooth: 16 kHz with the mic idle, then 48 kHz a moment later."""
        rate, opened, listeners = [16000], [], set()
        live = Monitor(listeners, lambda: rate[0], lambda: None)
        live.tool, _ = fake_aplay(tmp_path)
        real = asyncio.create_subprocess_exec

        async def run(*args, **more):
            opened.append(args)
            return await real(*args, **more)
        monkeypatch.setattr(asyncio, "create_subprocess_exec", run)
        live.start(MUSIC)
        for r in (16000, 48000, 16000, 48000):
            rate[0] = r
            for queue in listeners:
                queue.put_nowait(b"\x10\x00" * (r // 20))
            await asyncio.sleep(0.2)
        live.stop()
        await asyncio.sleep(0.1)
        assert len(opened) == 1
        said = [str(a) for a in opened[0]]
        assert said[said.index("-c") + 1] == "2" and said[said.index("-r") + 1] == "48000"


class TestOnTheScreens:
    def test_one_audio_section_and_devices_points_to_it(self):
        from .test_sound_page import text
        glass, remote = text("index.html"), text("remote.html")
        assert 'data-menu="sound">Audio</button>' in glass and 'id="mx-sound"' in glass
        # The microphone first, then the headphones, in the one section
        assert glass.index('<div class="settings-title">Microphone</div>') < glass.index('id="mx-sound"') \
            < glass.index('<div class="settings-title">Following the voice</div>')
        assert "mxBtn('audio-open', 'Open Audio')" in glass and 'id="dv-audio"' in remote
        assert "openSettingsSection('Audio')" in remote and "(shut.Sound || shut.Microphone)" in remote
        for old in ("under Microphone", "Settings, Microphone", "pair it under Devices"):
            assert old not in glass and old not in remote

    def test_captions_say_what_they_are_and_go_at_once(self):
        from .test_sound_page import text
        glass = text("index.html")
        assert "Captions are on. What you say shows here." in glass and "phrases: show ? last : []" in glass
        assert "'Captions on, under the pictures'" in glass and "localStorage.setItem('autocue.captions'" in glass
        assert "Live captions" in text("remote.html")
