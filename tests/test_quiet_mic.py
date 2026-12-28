"""The microphone was quiet in the last read: said before the next one, on the prompter, the remote and to an AI, with a way to turn it up."""

import asyncio
import json
import shutil
import subprocess
import wave
from pathlib import Path

import numpy as np
import pytest

from autocue import quietmic
from autocue.assist import device_kind
from autocue.quietmic import QuietMic
from autocue.soundcheck import how_much_up, warnings

from .test_recorder import Request, body
from .test_recorder import server as server  # noqa: F401 - the fixture
from .test_sound_page import desk as desk  # noqa: F401 - the fixture
from .test_sound_page import do

STATIC = Path(__file__).parents[1] / "src/autocue/static"


def voice(path, loud, seconds=6, rate=16000):
    """A WAV of somebody speaking: loud and quiet by turns, over a quiet room."""
    rng = np.random.default_rng(1)
    x = rng.uniform(-1, 1, rate * seconds) * np.where(np.arange(rate * seconds) // (rate // 2) % 2, loud, 0.0004)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(rate)
        f.writeframes((x * 32767).astype("<i2").tobytes())


async def read(desk, loud, seconds=6.0):  # noqa: F811
    """A run of the recording in hand has ended."""
    check = desk.line_check
    voice(check.out_dir / "audio_x" / "run_01.wav", loud)
    check.masters = [{"file": "audio_x/run_01.wav", "seconds": seconds}]
    desk.quiet_mic._task = None
    desk.quiet_mic.ended()
    if desk.quiet_mic._task:
        await desk.quiet_mic._task


async def press(desk, what):  # noqa: F811
    r = await desk.quiet_mic._handle_do(Request({"do": what}))
    return r.status, body(r)


@pytest.fixture
def quiet(desk, monkeypatch):  # noqa: F811
    monkeypatch.setattr(quietmic, "load_config", lambda: desk.saved)
    return desk


class TestHowMuchUp:
    @pytest.mark.parametrize("speech, peak, up", [(-30, -20, 12), (-33.2, -18.4, 10), (-27.3, -11.6, 0), (-16, -20, 0), (None, None, 0), (-34, None, 16)])
    def test_never_so_far_that_it_is_too_loud(self, speech, peak, up):
        """28 Dec 2026: a real read whose peaks were at -11.6 was told to go up 9 dB, which would have been too loud."""
        assert how_much_up(speech, peak) == up

    def test_a_voice_at_the_mark_is_not_called_quiet(self):
        """The Sound page's own mark begins at -18: a level it calls good is not found fault with afterwards."""
        assert warnings(None, {"speech": -28.0, "peak": -17.0, "floor": -65.0}, []) == []


class TestBeforeTheNextRead:
    async def test_a_quiet_read_is_said_and_turned_up(self, quiet):
        """The card's button turns the gain up by what it says, and then there is nothing more to say."""
        await read(quiet, 0.03)
        up = quiet.quiet_mic.state()["up"]
        assert up > 5 and quiet.told[-1] == {"type": "quiet_mic", "up": up, "gain": up}
        assert f"gain {up}" in quiet.quiet_mic.says() and any("quiet in the last" in p for p in quiet.assist.now()["problems"])
        status, said = await press(quiet, "up")
        assert status == 200 and said["turned"] == up and said["up"] == 0
        assert quiet.line_check.settings["gain_db"] == up and quiet.quiet_mic.says() == ""

    async def test_a_good_read_says_nothing(self, quiet):
        await read(quiet, 0.3)
        assert quiet.quiet_mic.state()["up"] == 0 and quiet.assist.now()["problems"] == []

    async def test_nobody_speaking_and_a_moment_of_sound_say_nothing(self, quiet):
        """A run of silence is not a quiet voice, and two seconds are too short to go by."""
        await read(quiet, 0.0004)
        await read(quiet, 0.03, seconds=2.0)
        assert quiet.quiet_mic.state()["up"] == 0

    async def test_not_now_is_until_the_next_read(self, quiet):
        await read(quiet, 0.03)
        assert (await press(quiet, "later"))[1]["up"] == 0
        await read(quiet, 0.03)
        assert quiet.quiet_mic.state()["up"] > 0

    async def test_another_microphone_is_not_judged_by_it(self, quiet):
        await read(quiet, 0.03)
        quiet.saved["audio_device_name"] = "Another"
        assert quiet.quiet_mic.state()["up"] == 0

    async def test_turned_by_hand(self, quiet):
        """Turned up on the Sound page, it is reckoned with, and no screen goes on asking."""
        await read(quiet, 0.03)
        up = quiet.quiet_mic.state()["up"]
        await do(quiet, "gain", up)
        assert quiet.quiet_mic.state()["up"] == 0 and [m for m in quiet.told if m["type"] == "quiet_mic"][-1]["up"] == 0

    async def test_not_while_reading(self, quiet):
        """The gain is locked during a read, so nothing is turned and it is said why."""
        await read(quiet, 0.03)
        quiet.is_prompting = True
        status, said = await press(quiet, "up")
        assert status == 409 and "Locked" in said["error"] and (await press(quiet, "sing"))[0] == 400

    async def test_a_file_that_has_gone(self, quiet):
        quiet.line_check.masters = [{"file": "audio_x/gone.wav", "seconds": 9}]
        quiet.quiet_mic.ended()
        await quiet.quiet_mic._task
        assert quiet.quiet_mic.state()["up"] == 0


NODE = shutil.which("node")


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_the_card_is_never_over_a_read():
    """Shown before a read, gone during it, back after it, and closed for good by Not now."""
    js = """
const el = () => ({ kids: [], on: {}, hidden: false, append(k) { this.kids.push(k); }, setAttribute() {}, addEventListener(n, f) { this.on[n] = f; } });
global.document = { createElement: el };
const asked = []; global.fetch = async (u, o) => { asked.push(JSON.parse(o.body).do); return { ok: true, json: async () => ({ up: 0 }) }; };
""" + (STATIC / "quiet-mic.js").read_text(encoding="utf-8") + """
let reading = false; const out = [], q = QuietMic(el(), { reading: () => reading, changed() {}, toast() {} });
const see = () => out.push(!q.card.hidden);
see(); q.set({ up: 9 }); see(); reading = true; q.show(); see(); reading = false; q.show(); see(); q.close(); see();
setTimeout(() => console.log(JSON.stringify([out, asked, q.card.kids[0].textContent])), 20);
"""
    done = subprocess.run([NODE, "-"], input=js, capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stderr
    out, asked, words = json.loads(done.stdout)
    assert out == [False, True, False, True, False] and asked == ["later"] and "9 dB" in words


class TestWhichScreens:
    @pytest.mark.parametrize("agent, touch, kind", [
        ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Safari", True, "iPad"), ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Safari", False, "Mac"),
        ("Mozilla/5.0 (iPhone; CPU iPhone OS 20_0)", True, "iPhone"), ("Mozilla/5.0 (Linux; Android 16; K) Mobile", True, "Android phone"),
        ("Mozilla/5.0 (Windows NT 10.0; Win64)", True, "Windows computer"), ("", False, "A device")])
    def test_what_it_is(self, agent, touch, kind):
        """An iPad says that it is a Mac, so a finger tells them apart."""
        assert device_kind(agent, touch) == kind

    async def test_each_is_named(self, desk):  # noqa: F811
        """This computer, an iPad that is the prompter, and a phone with the remote whose screen has gone dark."""
        class Page:
            closed, here, agent, touch, showing, remote_seen = False, False, "", False, None, -99.0

        here, pad, phone = Page(), Page(), Page()
        here.here, here.agent = True, "Windows NT"
        here.showing = {"seen": False, "reading": False, "key": "", "line": "", "heard": asyncio.get_running_loop().time()}
        pad.agent, pad.touch = "Macintosh", True
        phone.agent, phone.remote_seen = "iPhone", 1.0
        desk.websockets.update({here, pad, phone})
        desk.prompters.known[pad] = {"id": "abcdefgh", "name": "Studio iPad", "ready": True, "awake": True}
        now = desk.assist.now()
        assert {(s["name"], s["type"], s["awake"]) for s in now["screens"]} == {("This computer", "Windows computer", False), ("Studio iPad", "iPad", True)}
        assert now["remotes"] == [{"name": "iPhone", "type": "iPhone", "awake": False}]
        assert desk.assist._in_view()       # the script on a tablet is in view: nobody is told that it is on no screen


def test_every_screen_has_the_card():
    """The prompter and the remote both load it, and hear of it on joining and later."""
    for page in ("index.html", "remote.html"):
        text = (STATIC / page).read_text(encoding="utf-8")
        for words in ('<script src="/quiet-mic.js"></script>', "QuietMic(", "quietMic.set(data.quietMic)", "case 'quiet_mic':"):
            assert words in text, (page, words)
    assert QuietMic.state.__doc__
