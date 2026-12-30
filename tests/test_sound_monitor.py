"""
The prompter's sound out, and hearing the mic live: on the Pi through
that sound out (a Bluetooth speaker or headset, the headphone socket), and
on a phone through the remote, each with a level bar.
"""

import asyncio
import sys
from pathlib import Path

from autocue import monitor
from autocue.monitor import Monitor
from tests.test_devices import FakeCtl
from tests.test_recorder import Request, body
from tests.test_recorder import server as server  # noqa: F401 - the fixture

PAGE = Path(__file__).parent.parent / "src" / "autocue" / "static"

# /proc/asound/cards as the Pi has it, with the USB mic adapter that also has a socket
CARDS = """ 0 [Headphones     ]: bcm2835_headpho - bcm2835 Headphones
                      bcm2835 Headphones
 1 [Device         ]: USB-Audio - USB Advanced Audio Device
                      C-Media Electronics Inc. USB Advanced Audio Device at usb-fe980000.usb-1, full
 2 [vc4hdmi0       ]: vc4-hdmi - vc4-hdmi-0
                      vc4-hdmi-0
 3 [vc4hdmi1       ]: vc4-hdmi - vc4-hdmi-1
                      vc4-hdmi-1
 4 [Mic            ]: USB-Audio - Recording Only
                      A mic with no socket
"""
SPEAKER = {"address": "02:00:00:00:00:11", "name": "soundcore Motion 300", "kind": "Speaker", "connected": True}
PAD = {"address": "02:00:00:00:00:12", "name": "Xbox Wireless Controller", "kind": "Game controller", "connected": True}


def page(name: str = "index.html") -> str:
    return (PAGE / name).read_text(encoding="utf-8")


def between(text: str, start: str, end: str) -> str:
    at = text.index(start)
    return text[at:text.index(end, at + len(start))]


def proc(tmp_path: Path) -> Path:
    root = tmp_path / "asound"
    if root.exists():
        return root
    root.mkdir()
    (root / "cards").write_text(CARDS, encoding="utf-8")
    for n in range(4):
        (root / f"card{n}" / "pcm0p").mkdir(parents=True)
    (root / "card4" / "pcm0c").mkdir(parents=True)      # records only
    return root


class TestTheOutputs:
    def test_each_card_that_can_play_by_a_name_that_says_what_it_is(self, tmp_path):
        assert monitor.cards(proc(tmp_path)) == [
            {"id": "card:Headphones", "name": "Headphone socket on the Pi", "pcm": "default:CARD=Headphones"},
            {"id": "card:Device", "name": "USB: USB Advanced Audio Device", "pcm": "default:CARD=Device"},
            {"id": "card:vc4hdmi0", "name": "Screen, by HDMI 1", "pcm": "default:CARD=vc4hdmi0"},
            {"id": "card:vc4hdmi1", "name": "Screen, by HDMI 2", "pcm": "default:CARD=vc4hdmi1"},
        ]

    def test_no_cards_is_no_outputs(self, tmp_path):
        assert monitor.cards(tmp_path / "nothing") == []

    def test_the_bluetooth_speakers_that_can_be_played_to_now(self):
        listed = "/org/bluealsa/hci0/dev_02_00_00_00_00_11/a2dpsrc/sink\n/org/bluealsa/hci0/dev_11_22_33_44_55_66/a2dpsnk/source\n"
        assert monitor.bluetooth_sinks(listed) == {"02:00:00:00:00:11"}

    def test_paired_speakers_and_headsets_join_the_cards_and_say_when_they_are_not_connected(self, tmp_path):
        found = monitor.outputs([SPEAKER, PAD], set(), proc(tmp_path))
        speaker = found[-2]
        assert speaker == {"id": "bt:02:00:00:00:00:11", "name": "soundcore Motion 300", "ready": False,
                           "pcm": "bluealsa:DEV=02:00:00:00:00:11,PROFILE=a2dp"}
        assert all(o["name"] != "Xbox Wireless Controller" for o in found)
        assert monitor.outputs([SPEAKER], {"02:00:00:00:00:11"}, proc(tmp_path))[-2]["ready"] is True


class TestTheDefault:
    """The choice is ALSA's default for playing, so Chromium (playing the takes) follows it; recording is left alone."""

    def test_written_marked_as_ours_and_only_for_playing(self, tmp_path):
        rc = tmp_path / ".asoundrc"
        assert monitor.write_default("bluealsa:DEV=02:00:00:00:00:11,PROFILE=a2dp", path=rc) == ""
        text = rc.read_text(encoding="utf-8")
        assert text.startswith(monitor.MARK)
        assert 'playback.pcm { type plug slave { pcm "bluealsa:DEV=02:00:00:00:00:11,PROFILE=a2dp" rate 48000 channels 2 } }' in text
        assert 'capture.pcm "sysdefault"' in text

    def test_the_pis_own_choice_takes_ours_away(self, tmp_path):
        rc = tmp_path / ".asoundrc"
        monitor.write_default("default:CARD=Headphones", path=rc)
        assert monitor.write_default("", path=rc) == "" and not rc.exists()
        assert monitor.write_default("", path=rc) == ""

    def test_one_written_by_hand_is_left_alone(self, tmp_path):
        rc = tmp_path / ".asoundrc"
        rc.write_text("pcm.!default hw:1\n", encoding="utf-8")
        assert "left alone" in monitor.write_default("default:CARD=Headphones", path=rc)
        assert rc.read_text(encoding="utf-8") == "pcm.!default hw:1\n"


# A stand-in for aplay: what it is given goes into a file beside it
APLAY = r"""
import sys
out = open(sys.argv[1], "ab")
while True:
    data = sys.stdin.buffer.read(320)
    if not data:
        break
    out.write(data)
    out.flush()
"""


def fake_aplay(tmp_path: Path) -> tuple[str, Path]:
    program, heard = tmp_path / "fake_aplay.py", tmp_path / "heard.raw"
    program.write_text(APLAY, encoding="utf-8")
    if sys.platform == "win32":
        launcher = tmp_path / "aplay.cmd"
        launcher.write_text(f'@"{sys.executable}" "{program}" "{heard}"\r\n', encoding="utf-8")
    else:
        launcher = tmp_path / "aplay"
        launcher.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{program}" "{heard}"\n', encoding="utf-8")
        launcher.chmod(0o755)
    return str(launcher), heard


class TestMonitoringOnThePi:
    async def test_what_the_mic_hears_is_played_and_the_mic_kept_open(self, tmp_path):
        listeners: set = set()
        kept = []
        live = Monitor(listeners, lambda: 16000, lambda: kept.append(1))
        live.tool, heard = fake_aplay(tmp_path)
        live.start("default:CARD=Headphones")
        assert live.on and len(listeners) == 1
        for _ in range(3):
            for queue in listeners:
                queue.put_nowait(b"\x10\x00" * 800)       # a twentieth of a second
            await asyncio.sleep(0.05)
        for _ in range(100):
            if heard.exists() and heard.stat().st_size >= 3 * 1600:
                break
            await asyncio.sleep(0.05)
        live.stop()
        await asyncio.sleep(0.2)
        assert heard.read_bytes()[:4] == b"\x10\x00\x10\x00"
        assert kept and not live.on and not listeners

    async def test_it_says_when_it_cannot_play(self, tmp_path):
        listeners: set = set()
        live = Monitor(listeners, lambda: 16000, lambda: None)
        live.tool = str(tmp_path / "no-such-player")
        live.start("bluealsa:DEV=02:00:00:00:00:11,PROFILE=a2dp")
        for queue in listeners:
            queue.put_nowait(b"\x00\x00" * 800)
        for _ in range(40):
            if live.problem:
                break
            await asyncio.sleep(0.05)
        live.stop()
        assert live.problem.startswith("Couldn't play")

    def test_the_volume_turns_it_up_without_wrapping_round(self):
        live = Monitor(set(), lambda: 16000, lambda: None)
        import numpy as np
        sound = np.array([1000, -1000, 30000], dtype="<i2").tobytes()
        assert live.louder(sound) == sound
        live.volume = 200
        assert np.frombuffer(live.louder(sound), dtype="<i2").tolist() == [2000, -2000, 32767]

    def test_it_never_lets_the_delay_grow(self):
        """aplay plays at its own pace: sound it has not caught up with is skipped."""
        run = between(Path(monitor.__file__).read_text(encoding="utf-8"), "async def _run(self)", "async def _close(")
        assert "if sent - (now - began) > AHEAD:" in run and monitor.AHEAD <= 0.5
        assert '"--buffer-time=150000"' in Path(monitor.__file__).read_text(encoding="utf-8")


class TestTheServer:
    def outputs(self, monkeypatch, tmp_path):
        written = []
        monkeypatch.setattr("autocue.server.sound_outputs", lambda paired: monitor.outputs([SPEAKER], {SPEAKER["address"]}, proc(tmp_path)))
        monkeypatch.setattr("autocue.server.sound_default", lambda pcm, mics: written.append(pcm) or "")
        return written

    async def test_what_it_could_play_through_and_how_it_stands(self, server, monkeypatch, tmp_path):
        self.outputs(monkeypatch, tmp_path)
        state = body(await server._handle_sound(None))
        assert state["out"] == "" and state["monitor"] == {"on": False, "volume": 100, "problem": ""}
        assert {"id": "bt:02:00:00:00:00:11", "name": "soundcore Motion 300", "ready": True} in state["outputs"]
        assert all("pcm" not in o for o in state["outputs"])

    async def test_choosing_the_speaker_makes_it_the_default_and_is_kept(self, server, monkeypatch, tmp_path):
        written = self.outputs(monkeypatch, tmp_path)
        state = body(await server._handle_sound_save(Request({"out": "bt:02:00:00:00:00:11", "volume": 150})))
        assert state["out"] == "bt:02:00:00:00:00:11" and state["monitor"]["volume"] == 150
        assert written == ["bluealsa:DEV=02:00:00:00:00:11,PROFILE=a2dp"]
        from autocue.server import load_config
        assert load_config()["sound"] == {"out": "bt:02:00:00:00:00:11", "volume": 150}
        assert any(m.get("type") == "sound" for m in server.sent)

    async def test_an_output_that_is_not_there_is_refused(self, server, monkeypatch, tmp_path):
        self.outputs(monkeypatch, tmp_path)
        response = await server._handle_sound_save(Request({"out": "bt:00:00:00:00:00:00"}))
        assert response.status == 400

    async def test_monitoring_on_and_off(self, server, monkeypatch, tmp_path):
        self.outputs(monkeypatch, tmp_path)
        started = []
        monkeypatch.setattr(server.monitor, "start", lambda pcm: started.append(pcm) or setattr(server.monitor, "on", True))
        await server._handle_sound_save(Request({"out": "card:Headphones"}))
        assert started == []        # choosing where it goes does not start it
        state = body(await server._handle_sound_save(Request({"monitor": True})))
        assert started == ["default:CARD=Headphones"] and state["monitor"]["on"] is True
        # Moved to another output while on: it follows
        await server._handle_sound_save(Request({"out": "bt:02:00:00:00:00:11"}))
        assert started[-1] == "bluealsa:DEV=02:00:00:00:00:11,PROFILE=a2dp"
        state = body(await server._handle_sound_save(Request({"monitor": False})))
        assert state["monitor"]["on"] is False

    def test_listening_keeps_the_mic_open_read_or_no_read(self, server):
        import inspect
        for handler in (server._handle_listen_pcm, server._handle_listen):
            assert "self._keep_mic_open()" in inspect.getsource(handler)
        server.meter_until = 0
        server._keep_mic_open()
        assert server.meter_wanted()


class TestOnThePrompter:
    def test_the_audio_page_has_the_output_with_its_level(self):
        html = page()
        assert "sound: ['soundpage', 'sound']" in html
        draw = between(html, "            sound(d) {", "storage(d) {")
        for wanted in ("mxPick('snd-out', 'Play through'", "mxSwitch('snd-monitor', 'Hear the mic live through it'",
                       "mxPick('snd-volume', 'Its volume'", '<div class="lvl" id="mx-level">'):
            assert wanted in draw
        assert "'snd-monitor': v => ['sound', '/sound', { monitor: v }]" in html

    def test_a_level_in_the_corner_while_the_mic_is_heard_here(self):
        html = page()
        assert '<div id="mon-float" data-gg-theme="dark" class="lvl-box" hidden>' in html
        show = between(html, "function levelShow() {", "setInterval(")
        assert "!(s && s.monitor && s.monitor.on)" in show
        assert "case 'sound':" in html


class TestOnThePhone:
    def test_listen_is_with_the_mic_and_plays_as_it_comes(self):
        html = page("remote.html")
        assert 'id="mic-listen"' in html and "pv-listen" not in html and "listen.wav" not in html
        assert "url: '/listen.pcm'" in html and 'src="/listen.js"' in html
        play = page("listen.js")
        assert "fetch(use.url + '?' + Date.now()" in play
        # Each piece put on the clock just ahead; behind or too far ahead, the clock starts again from now
        assert "if (at < now + 0.02 || at > now + 0.4) at = now + 0.1;" in play

    def test_listening_shows_the_level_and_goes_on_on_another_tab(self):
        html = page("remote.html")
        assert "if (micTimer === null) $('mic-check').click();" in html
        tick = between(html, "async function micTick()", "function micShow(")
        assert "if (!mon.on && (Date.now() > micUntil" in tick

    def test_the_prompters_sound_can_be_set_from_the_phone(self):
        html = page("remote.html")
        # With the mic's own settings, where it is looked for, not with Devices
        at = html.index('<b>The microphone, in detail</b>')
        assert at < html.index('<div id="dv-sound"></div>') < html.index('<div class="section-title">', at + 1)
        assert "Output: the prompter plays through" in html
        draw = between(html, "function renderSound()", "async function soundSave(")
        assert 'id="snd-out"' in draw and 'id="snd-monitor"' in draw and 'id="snd-volume"' in draw
        assert "case 'sound':" in html


LISTED = """/org/bluealsa/hci0/dev_02_00_00_00_00_11/a2dpsrc/sink
/org/bluealsa/hci0/dev_AA_BB_CC_DD_EE_01/hfpag/sink
/org/bluealsa/hci0/dev_AA_BB_CC_DD_EE_01/hfpag/source
/org/bluealsa/hci0/dev_11_22_33_44_55_66/a2dpsnk/source
"""
HEADSET = {"address": "AA:BB:CC:DD:EE:01", "name": "Jabra Evolve", "kind": "Headset", "connected": True}


class TestBluetoothMics:
    """A headset, a speaker with a mic, or a Bluetooth lav: each paired one can be recorded from."""

    def test_what_each_device_can_do_now(self):
        assert monitor.bluetooth_links(LISTED) == {"02:00:00:00:00:11": {"play"},
                                                   "AA:BB:CC:DD:EE:01": {"call-play", "call-record"}}
        assert monitor.bluetooth_sinks(LISTED) == {"02:00:00:00:00:11"}

    def test_each_paired_one_is_an_input_by_its_name(self):
        mics = monitor.inputs([SPEAKER, HEADSET, PAD])
        assert mics == [
            {"name": "bluetooth_mic_020000000011", "label": "Bluetooth: soundcore Motion 300",
             "pcm": "bluealsa:DEV=02:00:00:00:00:11,PROFILE=sco"},
            {"name": "bluetooth_mic_AABBCCDDEE01", "label": "Bluetooth: Jabra Evolve",
             "pcm": "bluealsa:DEV=AA:BB:CC:DD:EE:01,PROFILE=sco"},
        ]
        assert monitor.label("bluetooth_mic_AABBCCDDEE01", [HEADSET]) == "Bluetooth: Jabra Evolve"
        assert monitor.label("USB Advanced Audio Device: Audio (hw:1,0)", [HEADSET]) == monitor.ADAPTER
        assert monitor.label("USB PnP Sound Device: Audio (hw:1,0)", []) == "USB PnP Sound Device: Audio (hw:1,0)"      # may be a real mic

    def test_a_tablets_own_mic_isnt_called_a_phones(self, monkeypatch):
        """It is shown by what the device is, and still remembered by the name the app gives it."""
        monkeypatch.setenv("GORILLAGEAR_DEVICE", "iPad")
        assert monitor.label("This phone's microphone", []) == "This iPad's microphone"
        monkeypatch.delenv("GORILLAGEAR_DEVICE")
        assert monitor.label("This phone's microphone", []) == "This phone's microphone"

    def test_a_headset_is_also_an_output_with_its_mic_in_use(self, tmp_path):
        found = {o["id"]: o for o in monitor.outputs([HEADSET], monitor.bluetooth_links(LISTED), proc(tmp_path))}
        assert found["bt:AA:BB:CC:DD:EE:01"]["ready"] is False         # not connected for music now
        call = found["btcall:AA:BB:CC:DD:EE:01"]
        assert call["ready"] is True and call["pcm"] == "bluealsa:DEV=AA:BB:CC:DD:EE:01,PROFILE=sco"
        assert call["name"] == "Jabra Evolve, as a headset (with its mic in use)"

    def test_the_mics_are_written_as_inputs_beside_the_output(self, tmp_path):
        rc = tmp_path / ".asoundrc"
        assert monitor.write_default("", monitor.inputs([HEADSET]), rc) == ""
        text = rc.read_text(encoding="utf-8")
        assert "pcm.!default" not in text          # no output chosen: the Pi's own
        assert 'pcm.bluetooth_mic_AABBCCDDEE01 {\n    type plug slave.pcm "bluealsa:DEV=AA:BB:CC:DD:EE:01,PROFILE=sco"' in text
        assert 'hint { show on description "Bluetooth: Jabra Evolve" }' in text
        monitor.write_default("default:CARD=Headphones", monitor.inputs([HEADSET]), rc)
        both = rc.read_text(encoding="utf-8")
        assert "pcm.!default" in both and "pcm.bluetooth_mic_AABBCCDDEE01" in both
        assert monitor.write_default("", [], rc) == "" and not rc.exists()

    def test_the_tests_never_write_the_real_one(self):
        assert monitor.ASOUNDRC.name == ".asoundrc-under-test"

    async def test_the_input_list_names_bluetooth_mics_and_makes_them_mono(self, server, monkeypatch):
        async def paired():
            return [HEADSET]
        monkeypatch.setattr(server, "_paired_sound", paired)
        monkeypatch.setattr("autocue.server.rescan_devices", lambda: None)
        monkeypatch.setattr("autocue.server.input_devices", lambda: [
            {"index": 1, "name": "USB Advanced Audio Device: Audio (hw:1,0)", "channels": 2},
            {"index": 6, "name": "bluetooth_mic_AABBCCDDEE01", "channels": 128}])
        monkeypatch.setattr(server, "audio_idle", lambda: True)
        found = body(await server._handle_get_audio_devices(None))["devices"]
        assert found[1] == {"index": 6, "name": "bluetooth_mic_AABBCCDDEE01", "channels": 1, "label": "Bluetooth: Jabra Evolve"}
        assert found[0]["label"] == monitor.ADAPTER and found[0]["channels"] == 2
        assert "pcm.bluetooth_mic_AABBCCDDEE01" in monitor.ASOUNDRC.read_text(encoding="utf-8")

    def test_both_screens_show_them_by_name(self):
        assert "escapeHtml(d.label || d.name)" in page("remote.html")
        assert "option.textContent = device.label || device.name;" in page()


class TestTheReviewBar:
    def test_one_slim_row_of_short_words_pinned_under_the_lines(self):
        html = page()
        bar = between(html, '<div id="sb-actions-review">', "</div>")
        assert "&#9654; Play</button>" in bar and ">Continue</button>" in bar and ">Discard</button>" in bar
        assert "#sb-actions-review { display: flex; flex: none; flex-wrap: nowrap;" in html
        assert "#standby #sb-actions-review .sb-btn { font-size: 2vw; padding: 0.5vw 1.5vw; white-space: nowrap; }" in html


def test_a_controller_is_not_an_output():
    assert FakeCtl is not None
    assert all(o["id"] != "bt:" + PAD["address"] for o in monitor.outputs([PAD], {PAD["address"]}, Path("/nonexistent")))


class TestPlayingTo:
    """The sound follows the headset that is connected, as a phone's does (monitor.playing_to)."""

    def found(self, ready=()):
        from autocue.monitor import outputs
        paired = [{"address": "AA", "name": "Old headset", "kind": "Headset"},
                  {"address": "BB", "name": "ATH-M50xBT2", "kind": "Headphones"}]
        return outputs(paired, {a: {"play"} for a in ready}, root=Path("/nonexistent"))

    def test_a_chosen_headset_that_is_off_gives_way_to_one_that_is_on(self):
        """Chosen: a headset that is switched off. Connected: another. The sound goes to the one connected."""
        from autocue.monitor import playing_to
        assert playing_to("bt:AA", self.found(ready=["BB"]))["id"] == "bt:BB"

    def test_the_chosen_one_wins_when_it_is_connected(self):
        from autocue.monitor import playing_to
        assert playing_to("bt:AA", self.found(ready=["AA", "BB"]))["id"] == "bt:AA"

    def test_nothing_chosen_and_a_headset_connected(self):
        from autocue.monitor import playing_to
        assert playing_to("", self.found(ready=["BB"]))["id"] == "bt:BB"

    def test_nothing_connected_keeps_the_choice(self):
        """With nothing to move to, the choice stands (it plays once that headset is back)."""
        from autocue.monitor import playing_to
        assert playing_to("bt:AA", self.found())["id"] == "bt:AA"
        assert playing_to("", self.found()) is None

    def test_a_card_chosen_on_purpose_is_kept(self):
        """The headphone socket chosen: a headset connecting does not take over."""
        from autocue.monitor import playing_to
        card = {"id": "card:Headphones", "name": "Headphone socket", "ready": True, "pcm": "default:CARD=Headphones"}
        assert playing_to("card:Headphones", [card, *self.found(ready=["BB"])])["id"] == "card:Headphones"
        assert playing_to("card:Gone", self.found(ready=["BB"])) is None

    def test_the_server_follows_connections_by_itself(self):
        """A watch asks bluealsa what is connected and rewrites the sound when that changes."""
        code = (Path(__file__).parents[1] / "src" / "autocue" / "server.py").read_text(encoding="utf-8")
        assert "async def _sound_watch(self)" in code and "self.sound_task = asyncio.create_task(self._sound_watch())" in code
        assert '"playing": now["id"] if now else ""' in code
