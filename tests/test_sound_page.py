"""
The Sound page (asked for on 2026-12-22): the microphone, the headphones and a test of both, with pretend sound cards.
"""

import asyncio
import json
import struct
import time
import wave
from pathlib import Path

import pytest

from autocue import monitor, soundpage
from autocue.config import DEFAULT_CONFIG, _deep_merge
from autocue.mixer import Mixer, read_controls
from autocue.soundcheck import SoundCheck, verdict
from autocue.soundpage import Ear, chime, plain_name

from .test_recorder import Request, body
from .test_recorder import server as server  # noqa: F401 - the fixture
from .test_sound_monitor import SPEAKER, proc

# What the Pi's own adapter says (amixer -c Device scontents)
ADAPTER = """Simple mixer control 'Speaker',0
  Capabilities: pvolume pswitch pswitch-joined
  Playback channels: Front Left - Front Right
  Limits: Playback 0 - 45
  Mono:
  Front Left: Playback 25 [56%] [-20.00dB] [on]
  Front Right: Playback 25 [56%] [-20.00dB] [on]
Simple mixer control 'Mic',0
  Capabilities: pvolume pvolume-joined cvolume cvolume-joined pswitch pswitch-joined cswitch cswitch-joined
  Playback channels: Mono
  Capture channels: Mono
  Limits: Playback 0 - 36 Capture 0 - 30
  Mono: Playback 15 [42%] [0.00dB] [off] Capture 20 [67%] [20.00dB] [on]
"""
SOCKET = """Simple mixer control 'PCM',0
  Capabilities: pvolume pvolume-joined pswitch pswitch-joined
  Playback channels: Mono
  Limits: Playback -10239 - 400
  Mono: Playback 0 [96%] [0.00dB] [on]
"""
MIC = {"index": 3, "name": "USB Advanced Audio Device: Audio (hw:1,0)", "channels": 1}
OTHER = {"index": 5, "name": "Vocaster One USB: Audio (hw:4,0)", "channels": 2}


class Cards:
    """Sound cards that remember what amixer did to them."""

    def __init__(self):
        self.play = {"Headphones": 96, "Device": 56, "1": 56}
        self.take = {"Device": 67, "1": 67}
        self.on, self.did, self.jack = {}, [], {}

    def __call__(self, *args):
        a = [x for x in args if x not in ("-M", "-q")]
        card, what = a[1], a[2]
        if what == "contents":
            return self.jack.get(card, "")
        if card not in self.play:
            return None if what == "sset" else ""
        if what == "scontents":
            text = (SOCKET.replace("96%", f"{self.play[card]}%") if card == "Headphones" else
                    ADAPTER.replace("56%", f"{self.play[card]}%").replace("67%", f"{self.take[card]}%"))
            return text.replace("dB] [on]", "dB] [off]") if self.on.get(card) is False else text
        self.did.append(tuple(a[1:]))
        value = a[-1]
        if value.endswith("%"):
            (self.take if a[4] == "capture" else self.play)[card] = int(value[:-1])
        elif value in ("mute", "unmute"):
            self.on[card] = value == "unmute"
        return ""


@pytest.fixture
def desk(server, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(soundpage, "load_config", lambda: json.loads(json.dumps(_deep_merge(DEFAULT_CONFIG, server.saved))))
    monkeypatch.setattr(soundpage, "save_config", lambda c: server.saved.update(json.loads(json.dumps(c))) or True)
    root = proc(tmp_path)
    listed = monitor.outputs
    monkeypatch.setattr(soundpage, "sound_outputs", lambda paired: listed(paired, {}, root))
    monkeypatch.setattr("autocue.server.sound_outputs", lambda paired: listed(paired, {}, root))
    mics = [dict(MIC)]
    monkeypatch.setattr(soundpage, "input_devices", lambda: [dict(m) for m in mics])
    monkeypatch.setattr(soundpage, "PAUSE", 0.0)
    cards = Cards()
    server.sound_page.mixer = Mixer(cards)
    server.cards, server.mics, server.told = cards, mics, []

    async def broadcast(message):
        server.told.append(message)
    monkeypatch.setattr(server, "broadcast", broadcast)
    return server


def kept(server):  # noqa: F811
    return json.loads(json.dumps(server.saved))


async def do(server, what, to=None):  # noqa: F811
    r = await server._handle_sound_page_do(Request({"do": what, "to": to}))
    return r.status, body(r)


class TestTheLevelsOfACard:
    def test_the_pis_adapter_and_its_own_socket(self):
        found = read_controls(ADAPTER)
        assert found["Speaker"] == {"play": 56, "play_on": True, "take": None, "take_on": None}
        assert found["Mic"] == {"play": 42, "play_on": False, "take": 67, "take_on": True}
        mixer = Mixer(Cards())
        assert mixer.output("Device") == {"control": "Speaker", "level": 56, "muted": False}
        assert mixer.input("Device") == {"control": "Mic", "level": 67, "muted": False}
        assert mixer.output("Headphones")["level"] == 96 and mixer.input("Headphones") is None

    def test_a_screen_a_missing_card_and_no_amixer_have_none(self):
        assert Mixer(Cards()).output("vc4hdmi0") is None and Mixer(Cards()).set_output("vc4hdmi0", 50) is False
        assert Mixer(lambda *a: None).output("Device") is None and Mixer(lambda *a: None).jack("Device") is None

    def test_a_mics_way_through_to_the_headphones_is_not_the_volume(self):
        only = ADAPTER[ADAPTER.index("Simple mixer control 'Mic'"):]
        assert Mixer(lambda *a: only).output("Mic") is None and Mixer(lambda *a: only).input("Mic")["level"] == 67

    def test_a_card_id_is_never_an_option_of_amixers(self):
        asked = []
        mixer = Mixer(lambda *a: asked.append(a) or "")
        for bad in ("", "-D", "a b", "x;y", "../1"):
            mixer.output(bad), mixer.jack(bad)
        assert [a for a in asked if a[2] in ("", "a b", "x;y", "../1")] == []

    def test_whether_something_is_in_the_socket_only_where_the_card_can_tell(self):
        cards = Cards()
        cards.jack["Device"] = "numid=5,iface=CARD,name='Headphone Jack'\n  ; type=BOOLEAN,access=r-------,values=1\n  : values=on\n"
        cards.jack["vc4hdmi0"] = "numid=1,iface=CARD,name='HDMI Jack'\n  ; type=BOOLEAN,access=r-------,values=1\n  : values=on\n"
        mixer = Mixer(cards)
        assert mixer.jack("Device") is True and mixer.jack("vc4hdmi0") is None and mixer.jack("Headphones") is None
        cards.jack["Device"] = cards.jack["Device"].replace("values=on", "values=off")
        assert mixer.jack("Device") is False


def test_a_level_under_the_mark_is_never_called_good():
    """27 Dec 2026: peaks of -40 were called good, because of a loud moment twenty seconds before. The mark is -18 to -6."""
    def says(*stretches):
        ear, now = Ear(), 100.0
        for seconds, peak in stretches:
            for i in range(int(seconds * 10)):
                now += 0.101
                ear.note(now, 10 ** ((peak if i % 5 else -65) / 20))
        return ear.says(now)["say"]
    assert says((10, -10)) == "Your level is good"
    assert "good" not in says((10, -10), (4, -41)) and "good" not in says((10, -20)) and "good" not in says((10, -41))



def heard(*parts):
    """An Ear after (seconds, peak) of each part, and the moment it ended."""
    ear, now = Ear(), 100.0
    for seconds, peak in parts:
        for _ in range(round(seconds * 10)):
            now += 0.1
            ear.note(now, peak)
    return ear, now


class TestWhatTheMicSoundsLike:
    @pytest.mark.parametrize("parts, state", [
        (((5, 0.0),), "No sound"), (((5, 0.004),), "Listening"),
        (((4, 0.002), (3, 0.3)), "Working"), (((4, 0.001), (3, 0.03)), "Too quiet"), (((4, 0.002), (3, 0.9)), "Too loud")])
    def test_in_a_word_or_two(self, parts, state):
        ear, now = heard(*parts)
        assert ear.says(now)["state"] == state

    def test_a_quiet_room_is_not_a_quiet_voice(self):
        ear, now = heard((6, 0.003))
        assert ear.says(now) == {"state": "Listening", "say": "Say something to check the microphone"}
        ear, now = heard(*VOICE, (6, 0.003))
        assert ear.says(now) == {"state": "Working", "say": "Say something to check your level"}

    def test_nothing_is_said_of_a_mic_that_stopped(self):
        ear, now = heard((5, 0.3))
        assert ear.says(now + 3)["state"] == ""
        ear.note(now + 10, 0.0)         # open again: the old sound is not mixed in
        assert len(ear.heard) == 1

    async def test_the_level_says_it(self, desk):
        for _ in range(3):
            desk.note_level(struct.pack("<160h", *([12000, -12000] * 80)))
        found = json.loads((await desk._handle_level(None)).text)
        assert found["state"] == "Listening" and found["now"] > -10

    def test_names_as_a_person_says_them(self):
        assert plain_name(MIC["name"]) == "USB Advanced Audio Device" and plain_name("Vocaster One USB: USB Audio (hw:2,0)") == "Vocaster One USB"


class TestTheMicrophone:
    async def test_as_it_stands(self, desk):
        await do(desk, "mic", 3)
        s = (await do(desk, "stay"))[1]
        assert s["mic"]["name"] == monitor.ADAPTER and s["mic"]["plugged"] and s["mic"]["input"] == 67
        assert s["final"] == {"choice": "same", "name": monitor.ADAPTER} and s["locked"] == ""

    async def test_a_name_of_his_own_is_kept_and_shown_everywhere(self, desk, monkeypatch):
        await do(desk, "mic", 3)
        status, s = await do(desk, "name", "  Desk   mic ")
        assert status == 200 and s["mic"]["name"] == "Desk mic" and kept(desk)["sound"]["names"] == {"USB Advanced Audio Device: Audio": "Desk mic"}
        desk.mics[0]["name"] = "USB Advanced Audio Device: Audio (hw:2,0)"      # in another socket, with another number
        assert (await do(desk, "stay"))[1]["mic"]["name"] == "Desk mic"
        monkeypatch.setattr("autocue.server.input_devices", lambda: [dict(desk.mics[0])])
        monkeypatch.setattr("autocue.server.rescan_devices", lambda: None)
        assert body(await desk._handle_get_audio_devices(None))["devices"][0]["label"] == "Desk mic"
        assert (await do(desk, "name", ""))[1]["mic"]["name"] == monitor.ADAPTER

    async def test_unplugged_is_said_and_no_other_is_taken(self, desk):
        await do(desk, "mic", 3)
        await do(desk, "name", "Desk mic")
        desk.apply_requested.clear()
        desk.mics[:] = [dict(OTHER)]
        s = (await do(desk, "stay"))[1]
        assert s["mic"]["plugged"] is False and s["mic"]["name"] == "Desk mic" and s["mic"]["input"] is None
        assert [m["on"] for m in s["mics"]] == [False] and "audio" not in desk.apply_requested
        assert kept(desk)["audio_device_name"] == MIC["name"]

    async def test_another_is_chosen_only_by_pressing_it(self, desk):
        desk.mics.append(dict(OTHER))
        status, s = await do(desk, "mic", 5)
        assert status == 200 and [m["name"] for m in s["mics"] if m["on"]] == ["Vocaster One USB"] and "audio" in desk.apply_requested
        assert (await do(desk, "mic", 99))[0] == 409 and (await do(desk, "mic", True))[0] == 409

    async def test_its_input_level(self, desk):
        await do(desk, "mic", 3)
        status, s = await do(desk, "input", 50)
        assert status == 200 and s["mic"]["input"] == 50 and desk.cards.did[-1] == ("1", "sset", "Mic", "capture", "50%")
        for bad in ("50", None, True, float("nan")):
            assert (await do(desk, "input", bad))[0] == 409

    async def test_nothing_of_it_changes_in_a_read(self, desk):
        desk.mics.append(dict(OTHER))
        await do(desk, "mic", 3)
        before, desk.is_prompting = kept(desk), True
        for what, to in (("mic", 5), ("input", 20), ("gain", 6)):
            status, said = await do(desk, what, to)
            assert status == 409 and "Locked while you read" in said["error"]
        assert (await desk._handle_line_check_save(Request({"gain_db": 6}))).status == 409
        assert kept(desk) == before and desk.cards.take["1"] == 67 and (await do(desk, "volume", 40))[0] in (200, 409)

    async def test_the_old_choice_of_mic_waits_too_unless_the_mic_has_gone(self, desk):
        class Ws:
            said: list = []

            async def send_json(self, m):
                self.said.append(m)
        desk.is_prompting = True
        desk.note_level(bytes(320))
        await desk._on_set_audio_device_message(Ws(), {"deviceIndex": None})
        assert Ws.said[-1]["success"] is False and "audio" not in desk.apply_requested
        desk._levels = [(time.monotonic() - 9, 0.0, 0.0)]
        await desk._on_set_audio_device_message(Ws(), {"deviceIndex": None})
        assert "audio" in desk.apply_requested


class TestTheHeadphones:
    async def test_no_more_is_claimed_than_is_known(self, desk):
        s = (await do(desk, "out", "card:Device"))[1]
        assert s["out"]["state"] == "Adapter connected, plug in your headphones" and s["out"]["muted"] is False
        desk.cards.jack["Device"] = "numid=5,iface=CARD,name='Headphone Jack'\n  ; type=BOOLEAN\n  : values=on\n"
        assert (await do(desk, "stay"))[1]["out"]["state"] == "Headphones plugged in"

    async def test_nothing_chosen_and_a_screen(self, desk):
        assert (await do(desk, "stay"))[1]["out"]["state"] == "Choose where to listen"
        assert (await do(desk, "volume", 50))[0] == 409
        s = (await do(desk, "out", "card:vc4hdmi0"))[1]
        assert s["out"]["level"] is None and s["out"]["note"] == "Its volume is set on the screen"
        assert (await do(desk, "volume", 50))[0] == 409

    async def test_the_first_time_is_quiet_and_each_keeps_its_own(self, desk):
        await do(desk, "out", "card:Device")
        assert desk.cards.play["Device"] == 30
        await do(desk, "volume", 70)
        await do(desk, "out", "card:Headphones")
        assert desk.cards.play["Headphones"] == 30
        assert (await do(desk, "out", "card:Device"))[1]["out"]["level"] == 70
        assert kept(desk)["sound"]["levels"] == {"card:Device": 70}

    async def test_up_in_steps_and_down_at_once(self, desk):
        await do(desk, "out", "card:Device")
        desk.cards.did.clear()
        await do(desk, "volume", 65)
        assert [d[-1] for d in desk.cards.did] == ["40%", "50%", "60%", "65%"]
        desk.cards.did.clear()
        await do(desk, "volume", 5)
        assert [d[-1] for d in desk.cards.did] == ["5%"]

    async def test_turned_down_while_it_is_still_rising(self, desk, monkeypatch):
        await do(desk, "out", "card:Device")
        monkeypatch.setattr(soundpage, "PAUSE", 0.05)
        rising = asyncio.create_task(do(desk, "volume", 100))
        await asyncio.sleep(0.08)
        await do(desk, "volume", 10)
        await rising
        assert desk.cards.play["Device"] == 10 and kept(desk)["sound"]["levels"]["card:Device"] == 10

    async def test_mute(self, desk):
        await do(desk, "out", "card:Device")
        assert (await do(desk, "mute", True))[1]["out"]["muted"] is True and (await do(desk, "mute", False))[1]["out"]["muted"] is False

    async def test_after_the_power_was_cut(self, desk):
        await do(desk, "out", "card:Device")
        await do(desk, "volume", 45)
        desk.cards.play["Device"] = 100
        await desk.sound_page.bring_back()
        assert desk.cards.play["Device"] == 45

    async def test_a_prompter_that_never_used_the_page_is_left_as_it_is(self, desk):
        desk.sound_out = "card:Device"
        await desk.sound_page.bring_back()
        assert desk.cards.did == [] and desk.cards.play["Device"] == 56

    async def test_the_old_settings_keep_the_names_and_levels(self, desk):
        await do(desk, "out", "card:Device")
        await do(desk, "volume", 45)
        await desk._handle_sound_save(Request({"volume": 150}))
        assert kept(desk)["sound"] == {"out": "card:Device", "volume": 150, "levels": {"card:Device": 45}}

    def test_the_test_sound_is_short_and_soft(self, tmp_path):
        chime(tmp_path / "c.wav")
        with wave.open(str(tmp_path / "c.wav")) as f:
            data = struct.unpack(f"<{f.getnframes() * 2}h", f.readframes(f.getnframes()))
            assert f.getnframes() / f.getframerate() == 1.5 and 1500 < max(map(abs, data)) < 7000 and data[0] == 0

    async def test_the_test_sound_never_plays_into_a_read(self, desk):
        await do(desk, "out", "card:Device")
        desk.is_prompting = True
        assert "Not while you read" in (await do(desk, "chime"))[1]["error"]

    async def test_a_test_sound_that_cannot_be_played_says_so(self, desk):
        await do(desk, "out", "card:Device")
        desk.sound_page.player = "no-such-player"
        assert (await do(desk, "chime"))[0] == 409


class TestHearYourself:
    @pytest.fixture(autouse=True)
    def _pretend_player(self, desk, monkeypatch):
        desk.monitor.tool = "no-such-player"

    async def test_off_until_asked_and_off_again_when_the_page_is_gone(self, desk, monkeypatch):
        await do(desk, "out", "card:Device")
        assert (await do(desk, "stay"))[1]["hearing"] is False
        monkeypatch.setattr(soundpage, "STAYS", 0.6)
        assert (await do(desk, "hear", True))[1]["hearing"] is True
        for _ in range(4):
            await asyncio.sleep(0.25)
            await do(desk, "stay")
        assert desk.monitor.on
        await asyncio.sleep(1.4)
        assert not desk.monitor.on and desk.told[-1]["type"] == "sound" and desk.told[-1]["monitor"]["on"] is False

    async def test_not_through_a_speaker_or_a_screen(self, desk, monkeypatch):
        await do(desk, "out", "card:vc4hdmi0")
        assert "howls" in (await do(desk, "hear", True))[1]["error"]

        async def paired():
            return [SPEAKER]
        monkeypatch.setattr(desk, "_paired_sound", paired)
        monkeypatch.setattr(soundpage, "sound_outputs", lambda p: [{"id": "bt:" + SPEAKER["address"], "name": "x", "ready": True, "pcm": "x"}])
        desk.sound_out = "bt:" + SPEAKER["address"]
        assert "howls" in (await do(desk, "hear", True))[1]["error"] and not desk.monitor.on

    async def test_another_output_stops_it(self, desk):
        await do(desk, "out", "card:Device")
        await do(desk, "hear", True)
        assert (await do(desk, "out", "card:Headphones"))[1]["hearing"] is False

    async def test_a_sound_test_is_done_in_quiet(self, desk):
        await do(desk, "out", "card:Device")
        await do(desk, "hear", True)

        class Ask(Request):
            match_info = {"what": "start"}
        await desk._handle_soundcheck_do(Ask({}))
        assert not desk.monitor.on and (await do(desk, "hear", True))[0] == 409
        await desk.sound_check.cancel()


class TestTheVerdict:
    LINE = {"speech": -17.0, "peak": -6.0, "floor": -60.0}

    @pytest.mark.parametrize("warned, tones, say", [
        ([], [], "Your sound is good"), (["No speech was heard. Is the mic on, and was the line read?"], [50.0], "I couldn't hear you"),
        (["Turn the mic up about 12 dB", "The room is noisy. Is something running near the mic?"], [], "You're too quiet"),
        (["Too loud: turn the mic down"], [], "You're too loud"), (["The room is noisy. Is something running near the mic?"], [], "Your room is noisy"),
        (["The room is noisy. Is something running near the mic?"], [47.2], "Your room is noisy, with a steady hum"),
        (["A hum or fan at 47 Hz"], [47.2], "There's a steady hum")])
    def test_one_thing_and_what_to_do(self, warned, tones, say):
        found = verdict({"line": self.LINE, "room": {}, "warnings": warned, "tones": tones})
        assert found["say"] == say and found["do"] and found["good"] is (not warned)

    def test_how_much_louder(self):
        assert verdict({"line": {**self.LINE, "speech": -30.0, "peak": -20.0}, "warnings": ["Turn the mic up about 12 dB"]})["gain"] == 12
        assert verdict({}) is None

    async def test_unplugged_in_the_middle(self, tmp_path):
        check = SoundCheck(tmp_path, tmp_path / "room.wav")
        await check.begin("Hello")
        await check.lost()
        assert check.phase == "failed" and "unplugged" in check.problem and check.want_path() is None
        await check.lost()          # and once only

    async def test_no_test_without_a_mic(self, desk, monkeypatch):
        monkeypatch.setattr(desk, "level", lambda: {"missing": True})

        class Ask(Request):
            match_info = {"what": "start"}
        r = await desk._handle_soundcheck_do(Ask({}))
        assert r.status == 409 and "microphone" in body(r)["error"] and desk.sound_check.phase == "idle"


async def test_only_its_own_buttons(desk):
    for what in ("", "_card", "nothing", None, "__init__", "MIC"):
        assert (await do(desk, what))[0] == 409
    assert Path(soundpage.__file__).name == "soundpage.py"


STATIC = Path(soundpage.__file__).parent / "static"


def text(name):
    return (STATIC / name).read_text(encoding="utf-8")


class TestOnTheScreens:
    def test_one_page_for_both(self):
        for name, pre in (("index.html", "'sb-sc'"), ("remote.html", "'sp'")):
            page = text(name)
            assert '<script src="/sound-page.js"></script>' in page and f"pre: {pre}" in page and "case 'sound_page':" in page
        assert "['Sound', ['Audio', 'Sound check'," in text("remote.html")

    async def test_it_is_served_and_never_an_old_one(self, desk):
        r = await desk._handle_sound_page_script(None)
        assert r.headers["Cache-Control"] == "no-cache" and "javascript" in r.headers["Content-Type"]

    def test_the_level_rests(self):
        """The page asks only while it is on the screen, and the tile only for two minutes after somebody touched something."""
        js, page = text("sound-page.js"), text("index.html")
        assert "if (busy || !shown || !use.showing()) return;" in js and "clearInterval(timer);" in js
        wanted = page[page.index("function tileWanted() {"):page.index("async function tileLevel() {")]
        for need in ("!document.hidden", "!prompterActive()", "< 120000", "getClientRects().length > 0"):
            assert need in wanted

    def test_it_is_drawn_by_moving_one_bar(self):
        js = text("sound-page.js")
        assert "el.bar.style.transform" in js and "el.bar.style.width" not in js

    def test_the_final_sound_offers_nothing_that_is_not_built(self):
        js = text("sound-page.js")
        assert "Same as listening" in js and "camera" not in js.lower()

    def test_every_page_says_what_it_is_for(self):
        page = text("index.html")
        assert page.count('<div class="sb-why') == 4
        groups = {g.split('"')[0] for g in page.split('data-menu="')[1:]}
        said = page[page.index("const MENU_WHY = {"):page.index("// In the order they are shown")]
        assert len(groups) == 8 and all(f"            {g}: '" in said for g in groups if g.isidentifier())


def at(level):
    return 10 ** (level / 20)


EMPTY_SOCKET = ((1, at(-79)), (1, at(-88)), (3, at(-78)))       # as measured on the Pi's adapter, 29 Dec 2026


VOICE = ((0.5, at(-70)), *[(0.3, at(-12)), (0.2, at(-45))] * 6)


class TestWhetherAMicIsThere:
    def test_a_socket_with_nothing_in_it_waits_for_a_mic(self):
        """It was called Working, and the empty recording was found out about afterwards."""
        ear, now = heard(*EMPTY_SOCKET)
        assert ear.waiting and ear.says(now)["state"] == "Waiting for a mic" and "plugged in" in ear.says(now)["say"]
        assert heard((1.5, at(-78)))[0].says(101.5)["state"] == "Listening"        # not judged before it was listened to

    def test_the_hiss_of_a_socket_is_not_a_mic(self):
        """29 Dec 2026, on the Pi's adapter: with its level at 70% nothing but hiss was called Working."""
        for parts in ([(10, at(-67))], [(3, at(-78))] + [(0.3, at(-61)), (1, at(-71))] * 6, [(20, at(-57))]):
            ear, now = heard(*parts)
            assert ear.waiting and not ear.met and ear.says(now)["state"] == "Waiting for a mic"

    def test_blips_over_bare_silence_are_not_a_mic(self):
        """The same evening, with the adapter's level at 0: an average of -100, blips of -71 to -61, and "Working"."""
        blips = [(0.9, 0.0), (0.1, at(-71)), (1.9, 0.0), (0.1, at(-61))] * 7
        ear, now = heard(*blips)
        assert ear.says(now)["state"] == "Waiting for a mic"
        ear, now = heard(*VOICE, *blips)        # a mic was there, and was pulled out of the adapter
        assert not ear.met and ear.says(now)["state"] == "Waiting for a mic"
        for part in VOICE:                      # and is put back
            for _ in range(round(part[0] * 10)):
                now += 0.1
                ear.note(now, part[1])
        assert ear.met and ear.says(now)["state"] != "Waiting for a mic"

    def test_a_voice_over_the_hiss_is(self):
        ear, now = heard((5, at(-67)), *[(0.2, at(-34)), (0.1, at(-60))] * 5)
        assert ear.met and not ear.waiting and ear.says(now)["state"] != "Waiting for a mic"

    def test_even_noise_is_neither_missing_nor_working(self):
        """A fan, or a hum: a mic may well be there, but nobody has been heard by it."""
        ear, now = heard((20, at(-45)))
        assert not ear.waiting and not ear.met and ear.says(now) == {"state": "Listening", "say": "Say something to check the microphone"}

    def test_a_level_that_lets_nothing_through_is_said(self):
        ear, now = heard((5, at(-90)))
        ear.shut = soundpage.AT_ZERO
        assert ear.says(now)["state"] == "Level at zero" and "Turn it up" in ear.says(now)["say"]
        ear, now = heard(*VOICE)
        ear.shut = soundpage.AT_ZERO            # this adapter lets sound through all the same
        assert ear.says(now)["state"] == "Working"

    async def test_the_adapters_level_is_looked_at_with_the_meter(self, desk):
        """At 0 it was silent, and nothing on any screen said why."""
        await do(desk, "mic", 3)
        for level, on, shut in ((0, True, "Level at zero"), (70, False, "Muted"), (70, True, "")):
            desk.cards.take.update(dict.fromkeys(desk.cards.take, level))
            desk.cards.on.update(dict.fromkeys(desk.cards.take, on))
            desk.sound_page._looked = -100.0
            await desk._handle_level(None)
            await desk.sound_page._looking
            assert desk.ear.shut == shut
            assert any("inside the microphone's adapter" in p for p in desk.assist.now()["problems"]) is bool(shut)
        desk.cards.take.update(dict.fromkeys(desk.cards.take, 0))
        await do(desk, "input", 60)
        assert desk.ear.shut == ""

    async def test_a_read_is_not_disturbed_to_look(self, desk):
        desk.sound_page._looked, desk.is_prompting = -100.0, True
        await desk._handle_level(None)
        assert desk.sound_page._looking is None

    async def test_an_open_mic_is_not_called_heard(self, desk):
        """An AI was told heard: true of a socket with nothing in it."""
        desk.ear, _ = heard(*EMPTY_SOCKET)
        assert (await desk.assist._sound())["level"]["heard"] is False

    def test_a_mic_in_a_quiet_room_is_there(self):
        ear, now = heard((3, at(-78)), (1, at(-35)), (20, at(-78)))         # once heard it stays, however quiet it gets
        assert ear.met and not ear.waiting and ear.says(now)["state"] == "Working"

    def test_the_click_of_a_plug_is_not_a_mic(self):
        ear, _ = heard((4, at(-78)), (0.2, at(-10)), (4, at(-78)))
        assert ear.waiting and not ear.met

    def test_the_gain_makes_no_mic_of_noise_and_no_noise_of_a_mic(self):
        for gain, peak, waits in ((24, -54, True), (-24, -70, False)):
            ear = Ear()
            for i in range(50):
                ear.note(100 + i / 10, at(peak), gain)
            assert ear.waiting is waits

    def test_a_mic_that_is_off_is_still_no_sound(self):
        ear, now = heard((5, 0.0))
        assert ear.says(now)["state"] == "No sound"

    def test_known_while_closed_and_forgotten_when_unplugged(self):
        ear, now = heard(*EMPTY_SOCKET)
        ear.note(now + 60, at(-78))
        assert ear.waiting
        ear, _ = heard(*VOICE)
        ear.afresh()
        assert ear.met
        ear.unplugged()
        assert not ear.met and not ear.waiting

    async def test_an_ai_is_told_before_anything_is_recorded(self, desk):
        desk.ear, _ = heard(*EMPTY_SOCKET)
        assert any("heard no voice since it was plugged in" in p for p in desk.assist.now()["problems"])
        desk.ear, _ = heard(*VOICE)
        assert not any("heard no voice" in p for p in desk.assist.now()["problems"])

    async def test_turning_the_level_does_not_lose_the_mic(self, desk):
        desk.ear, _ = heard(*VOICE)
        await do(desk, "gain", 6)
        assert desk.ear.met and desk.ear.heard == []
