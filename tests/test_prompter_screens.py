"""
A phone or tablet as the prompter's screen (25 Dec 2026: "some people might want to use their iPad or their phone
with the existing prompter"). It follows, it keeps its own size and mirroring, and nothing it does stops or moves a read.
"""

import re
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import aiohttp
import pytest
from aiohttp import web

import autocue.camera_access as access_mod
import autocue.server as server_mod
from autocue.camera_access import COOKIE, hash_of
from autocue.mover import REPORT_KEEPS
from autocue.prompter_screens import PrompterScreens, clean_look, for_a_screen
from autocue.remote_access import PinGate
from autocue.server import WebServer

STATIC = Path(__file__).parents[1] / "src" / "autocue" / "static"
NODE = shutil.which("node")
ID, OTHER = "aaaaaaaa11111111", "bbbbbbbb22222222"


@pytest.fixture
async def rig(tmp_path, monkeypatch):
    """The real server, with one tablet let in. `open` joins as a prompter's screen, or as a remote."""
    monkeypatch.setattr(server_mod, "load_config", lambda: {})
    monkeypatch.setattr(server_mod, "save_config", lambda config: True)
    monkeypatch.setattr("autocue.mover.load_config", lambda: {})
    monkeypatch.setattr("autocue.mover.save_config", lambda config: True)
    monkeypatch.setattr(access_mod.Path, "home", lambda: tmp_path)
    monkeypatch.chdir(tmp_path)
    server = WebServer(takes_dir=str(tmp_path / "takes"), samples_dir=str(tmp_path / "samples"), scripts_folder=str(tmp_path / "scripts"))
    server.gate = PinGate(0, "246810", b"k" * 32)
    server.app.middlewares.append(server.gate.middleware)
    runner = web.AppRunner(server.app)
    await runner.setup()
    ports = []
    for _ in range(2):
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        ports.append(site._server.sockets[0].getsockname()[1])
    server.gate.port = ports[1]
    key = "k" * 43
    server.camera_access._allow(hash_of(key), "Sam’s iPad")
    http = aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar())
    base, host = f"http://127.0.0.1:{ports[0]}", f"prompter.test:{ports[0]}"
    known = {"Host": host, "Cookie": f"{COOKIE}={key}"}

    async def open_(prompter=True, id_=ID, **more):
        ws = await http.ws_connect(base + "/ws" + ("?as=prompter" if prompter else ""), headers=known)
        ws.init = await until(ws, "init")
        if prompter:
            await ws.send_json({"type": "screen", "id": id_, "name": "iPad", "look": {}, "shown": 59, "ready": True, "awake": True, **more})
        return ws

    yield SimpleNamespace(server=server, http=http, base=base, public=f"http://127.0.0.1:{ports[1]}", known=known, open=open_)
    await http.close()
    await server.camera_access.stop()
    server.is_prompting = False
    await runner.cleanup()


async def until(ws, kind, **want):
    """The next message of a kind, with these in it."""
    while True:
        d = await ws.receive_json(timeout=5)
        if d["type"] == kind and all(d.get(k) == v for k, v in want.items()):
            return d


async def answered(ws):
    """Everything sent before this has been dealt with. Returns what came meanwhile."""
    await ws.send_json({"type": "still"})
    seen = []
    while True:
        d = await ws.receive_json(timeout=5)
        if d["type"] == "still":
            return seen
        seen.append(d["type"])


class TestWhoGetsThePage:
    async def test_a_device_that_is_in_gets_the_script_page(self, rig):
        async with rig.http.get(rig.base + "/prompter", headers=rig.known) as r:
            assert r.status == 200 and 'id="begin"' in await r.text()

    async def test_one_that_is_not_in_is_shown_how_to_ask_and_hears_nothing(self, rig):
        """The page and its socket stand behind the same door as the rest."""
        stranger = {"Host": rig.known["Host"]}
        async with rig.http.get(rig.base + "/prompter", headers=stranger) as r:
            assert "Ask to come in" in await r.text()
        with pytest.raises(aiohttp.WSServerHandshakeError) as refused:
            await rig.http.ws_connect(rig.base + "/ws?as=prompter", headers=stranger)
        assert refused.value.status == 401

    async def test_from_the_internet_the_pin_comes_first(self, rig):
        async with rig.http.get(rig.public + "/prompter", allow_redirects=False) as r:
            assert r.status == 302 and r.headers["Location"] == "/pin"

    async def test_its_parts_are_served(self, rig):
        for name, kind in (("prompter.js", "text/javascript"), ("prompter-screens.js", "text/javascript"), ("keep-awake.mp4", "video/mp4")):
            async with rig.http.get(f"{rig.base}/{name}", headers=rig.known) as r:
                assert r.status == 200 and r.content_type == kind

    async def test_safari_can_ask_for_a_piece_of_the_film(self, rig):
        """Safari plays no film from a server that can't send a part of it."""
        async with rig.http.get(rig.base + "/keep-awake.mp4", headers={**rig.known, "Range": "bytes=0-1"}) as r:
            assert r.status == 206 and len(await r.read()) == 2


class TestItOnlyFollows:
    async def test_nothing_it_sends_changes_the_read(self, rig):
        """A knock, or an old page: a prompter's screen can't stop, pause, jump or change the script."""
        ws = await rig.open()
        rig.server.is_prompting = True
        for d in ({"type": "stop_prompting"}, {"type": "pause"}, {"type": "jump_to", "wordIndex": 5}, {"type": "script", "text": "Gone"},
                  {"type": "settings", "settings": {"fontSize": 9}}, {"type": "prompter_look", "id": ID, "look": {"flip": True}}):
            await ws.send_json(d)
        await answered(ws)
        s = rig.server
        assert s.is_prompting and not s.is_paused and s.jump_requested is None and s.script_text != "Gone" and s.settings.get("fontSize") != 9

    async def test_it_hears_what_it_shows_and_no_more(self, rig):
        """No takes, no devices asking, nothing of the footage: only the script and the place."""
        ws = await rig.open()
        assert "script" not in ws.init and "samples" not in ws.init and ws.init["freestyle"] is False
        assert {"scriptHtml", "settings", "mover", "wordIndex"} <= set(ws.init)
        await answered(ws)
        await rig.server.broadcast({"type": "camera_access", "asks": [{"name": "x"}]})
        await rig.server.broadcast({"type": "jobs", "jobs": []})
        await rig.server.broadcast({"type": "jump_to", "wordIndex": 3})
        assert await answered(ws) == ["jump_to"]

    def test_a_position_carries_no_transcript(self):
        assert for_a_screen({"type": "position", "wordIndex": 4, "transcript": "private", "smooth": {"on": True}}) == {
            "type": "position", "wordIndex": 4, "smooth": {"on": True}}
        assert for_a_screen({"type": "takes"}) is None and for_a_screen("x") is None

    def test_freestyle_is_only_said_to_be_on(self):
        assert for_a_screen({"type": "freestyle", "on": True, "captions": ["private"]}) == {"type": "freestyle", "freestyle": True}


class TestHowEachIsSet:
    async def test_the_remote_lists_it_by_the_name_it_was_let_in_with(self, rig):
        remote = await rig.open(prompter=False)
        assert remote.init["prompterScreens"] == []
        ws = await rig.open()
        got = (await until(remote, "prompter_screens"))["screens"]
        assert [(s["name"], s["shown"], s["look"]["mirror"]) for s in got] == [("Sam’s iPad", 59, False)]
        await ws.close()
        assert (await until(remote, "prompter_screens"))["screens"] == []

    async def test_a_remote_sets_one_and_the_other_is_left_alone(self, rig):
        """Its size is its own: the prompter's own settings don't change either."""
        a, b, remote = await rig.open(), await rig.open(id_=OTHER), await rig.open(prompter=False)
        await answered(a), await answered(b)
        before = dict(rig.server.settings)
        await remote.send_json({"type": "prompter_look", "id": OTHER, "look": {"size": 72, "mirror": True, "rubbish": 1}})
        assert (await until(b, "look"))["look"] == {"size": 72, "mirror": True}
        assert "look" not in await answered(a)
        assert rig.server.settings == before

    async def test_back_after_a_lost_wifi_it_is_listed_once(self, rig):
        """The socket it had may take seconds to be found dead."""
        old = await rig.open()
        await answered(old)
        await answered(await rig.open())
        assert len(rig.server.prompters.known) == 1
        await old.close()

    async def test_a_bad_name_for_itself_is_not_listed(self, rig):
        await answered(await rig.open(id_="<b>"))
        assert not rig.server.prompters.known

    @pytest.mark.parametrize("given, kept", [
        ({"size": 1}, {"size": 16}), ({"size": 9999}, {"size": 240}), ({"size": None}, {"size": None}), ({"size": True}, {}),
        ({"size": float("nan")}, {}), ({"size": "48"}, {}), ({"margin": 99}, {"margin": 30}), ({"margin": -4}, {"margin": 0}),
        ({"mirror": 1, "flip": True}, {"flip": True}), (None, {}), ([], {})])
    def test_only_settings_that_make_sense_are_kept(self, given, kept):
        assert clean_look(given) == kept


class TestWhichScreenIsInCharge:
    def rig(self):
        time = [100.0]
        return time, PrompterScreens(SimpleNamespace(), clock=lambda: time[0])

    def test_the_prompters_own_screen_comes_first(self):
        time, s = self.rig()
        assert s.may_say("tablet")
        s.main_said()
        assert not s.may_say("tablet")

    def test_a_tablet_takes_over_once_the_main_screen_has_gone(self):
        time, s = self.rig()
        s.main_said()
        time[0] += REPORT_KEEPS + 0.1
        assert s.may_say("tablet")

    def test_of_two_tablets_the_first_stays_in_charge_until_it_goes_quiet(self):
        time, s = self.rig()
        assert s.may_say("a") and not s.may_say("b")
        time[0] += 1
        assert s.may_say("a") and not s.may_say("b")
        time[0] += REPORT_KEEPS + 0.1
        assert s.may_say("b") and not s.may_say("a")

    async def test_a_tablet_never_moves_a_script_the_main_screen_shows(self, rig):
        """At a steady speed the tablet's word on the place is dropped while the main screen says its own."""
        ws, main = await rig.open(), await rig.open(prompter=False)
        rig.server.is_prompting, rig.server.mover.how = True, "steady"
        await ws.send_json({"type": "steady_at", "word": 7})
        assert (await until(ws, "lead"))["on"] is True and rig.server.mover.word == 7
        await main.send_json({"type": "steady_at", "word": 20})
        while rig.server.mover.word != 20:
            await answered(ws)
        await ws.send_json({"type": "steady_at", "word": 3})
        assert (await until(ws, "lead"))["on"] is False and rig.server.mover.word == 20


@pytest.mark.skipif(NODE is None, reason="Node is not installed here")
class TestASteadyScriptOnASecondScreen:
    SETUP = """
        const { Rows, ScriptMotion } = require(process.argv[1]);
        const m = new ScriptMotion(0); m.layout(new Rows(Array.from({ length: 400 }, (_, i) => [i, 40 * Math.floor(i / 8)])), 0);
        m.choose('steady', 120, false, 0); m.place(0, 0);
        const out = (o) => console.log(JSON.stringify(o));
    """

    def run(self, js):
        import json
        r = subprocess.run([NODE, "-e", self.SETUP + js, str(STATIC / "glide.js")], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        return json.loads(r.stdout)

    def test_it_comes_to_agree_without_a_hop_or_a_step_back(self):
        """A row and a half ahead of the screen in charge: it slows until they agree."""
        got = self.run("""m.nudge(1.5, 0); let t = 1, last = m.y(1), back = 0, fast = 0;
            for (let i = 0; i < 1500; i++) { t += 0.02; if (i % 50 === 0) m.lean(2 * t, t); const y = m.y(t); if (y < last - 1e-6) back++; fast = Math.max(fast, (y - last) / 0.02); last = y; }
            out({ off: m.word(t) - 2 * t, back, fast, want: m._want() });""")
        assert abs(got["off"]) < 1.5 and got["back"] == 0 and got["fast"] <= 1.36 * got["want"]

    def test_with_nobody_in_charge_it_keeps_the_speed_as_set(self):
        got = self.run("m.nudge(1, 0); m.lean(0, 1); const slow = m._speed(3); m.lean(null, 3); out({ slow, now: m._speed(4), want: m._want() });")
        assert got["slow"] < got["want"] and got["now"] == pytest.approx(got["want"])


class TestThePage:
    PAGE = (STATIC / "prompter.html").read_text(encoding="utf-8")
    CODE = (STATIC / "prompter.js").read_text(encoding="utf-8")
    REMOTE = (STATIC / "remote.html").read_text(encoding="utf-8")

    @pytest.mark.skipif(NODE is None, reason="Node is not installed here")
    @pytest.mark.parametrize("name", ["prompter.js", "prompter-screens.js"])
    def test_the_code_parses(self, name):
        r = subprocess.run([NODE, "--check", str(STATIC / name)], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr

    @pytest.mark.parametrize("name", ["prompter.js", "glide.js", "pace.js", "camera-access.js"])
    def test_nothing_an_older_ipad_cannot_read(self, name):
        """Old iPads are what people have in a prompter: one ?. and Safari 13 runs none of the page."""
        code = re.sub(r"/\*.*?\*/|(?m:^\s*//.*$)", "", (STATIC / name).read_text(encoding="utf-8"), flags=re.S)
        assert not re.search(r"\?\.[A-Za-z_(\[]|\?\?|\|\|=|&&=|\.replaceAll\(|\.at\(-", code)

    def test_the_film_has_sound_is_not_muted_and_does_not_loop_by_itself(self):
        """Safari lets the screen sleep during a film that is muted, silent by having no sound track, or set to loop."""
        tag = re.search(r"<video[^>]*>", self.PAGE).group(0)
        assert "playsinline" in tag and " muted" not in tag and " loop" not in tag
        assert b"mp4a" in (STATIC / "keep-awake.mp4").read_bytes()

    def test_during_a_read_the_settings_open_only_when_held(self):
        assert "if (!prompting) openBar($('bar').hidden);" in self.CODE
        assert "if (prompting) press = setTimeout(" in self.CODE

    def test_the_remote_offers_it_but_not_during_a_read(self):
        assert "'Phone or tablet as prompter', 'Voice tracking'" in self.REMOTE
        more = self.REMOTE[self.REMOTE.index("function phoneSheet(on)"):]
        assert re.search(r"state\.prompting \? '' : row\('check', 'Sound check'\) \+ row\('screen', 'Use this device as the prompter'\)", more)
