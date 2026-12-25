"""
"Show me how" (practice.py): the practice for someone who has never used the prompter. It must teach every step, follow the
voice, and leave no trace: no recording, no setting, nothing of the script that is loaded.
"""

import asyncio
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import aiohttp
import pytest
from aiohttp import web

import autocue
import autocue.main as main_mod
import autocue.practice as practice_mod
import autocue.server as server_mod
from autocue.judge import Heard
from autocue.main import AutocueApp
from autocue.practice import LESSON, NO_MIC, NO_MODEL, NOT_HEARD, Practice
from autocue.server import WebServer, render_script_with_word_indices

from .test_remote_tabs import browser

STATIC = Path(autocue.__file__).parent / "static"
WORDS = [w for line in LESSON["lines"] for w in line.split()]


class Voice:
    """A listener that hears what the test says."""

    def __init__(self, _model):
        self.on_words, self.fed, self.stopped = None, [], False

    def feed(self, chunk, at=None):
        self.fed.append(chunk)

    def stop(self):
        self.stopped = True

    def says(self, *words):
        now = time.monotonic()
        self.on_words([Heard(w.strip(",.").lower(), now + i * 0.01, now + i * 0.01 + 0.005, 1.0) for i, w in enumerate(words)], False)


class Desk:
    """A server with a config of its own, and everything it told the screens."""

    def __init__(self, tmp_path, monkeypatch):
        self.config: dict = {}
        self.saves = 0

        def save(config):
            self.config = json.loads(json.dumps(config))
            self.saves += 1
            return True
        for module in (practice_mod, server_mod):
            monkeypatch.setattr(module, "load_config", lambda: json.loads(json.dumps(self.config)))
            monkeypatch.setattr(module, "save_config", save)
        self.media = tmp_path / "media"
        self.media.mkdir()
        self.server = WebServer(takes_dir=str(tmp_path / "takes"), media_dir=str(self.media), samples_dir=str(tmp_path / "samples"),
                                scripts_folder=str(tmp_path / "scripts"))
        self.saves, self.config = 0, {}
        self.sent: list[dict] = []

        async def tell(message):
            self.sent.append(message)
        self.server.broadcast = tell  # type: ignore[method-assign]
        self.server.level = lambda: {"missing": False}  # type: ignore[method-assign]
        self.practice: Practice = self.server.practice
        self.practice.load, self.practice.listen = lambda: "model", Voice

    async def press(self, *buttons):
        for button in buttons:
            assert await self.practice.do(button) == ""

    async def to(self, what):
        """On to the step that waits for this button."""
        await self.press("show", "lesson")
        while (self.practice.now or {}).get("do") != what:
            await self.press("menu", "next")

    async def until(self, true, seconds=3.0):
        for _ in range(int(seconds / 0.02)):
            if true():
                return
            await asyncio.sleep(0.02)
        raise AssertionError(self.practice.state())


@pytest.fixture
async def desk(tmp_path, monkeypatch):
    it = Desk(tmp_path, monkeypatch)
    yield it
    await it.practice.close()


class TestTheWords:
    def test_every_step_says_what_to_do(self):
        """Each has words, and either a button with its name on a touch screen or a stretch to read."""
        for step in LESSON["steps"]:
            assert step["title"] and step["say"] and step["screen"] in ("front", "scripts", "read")
            assert ("do" in step and step["touch"]) or step["wait"]

    def test_the_words_are_numbered_as_the_follower_numbers_them(self):
        """The screens count the words by their spaces, and the follower by the rendered script."""
        assert render_script_with_word_indices("\n\n".join(LESSON["lines"]))[1] == len(WORDS)

    def test_they_go_with_the_program(self):
        """A file that is not in the package is missing from an install."""
        assert '"practice.json"' in (Path(__file__).parents[1] / "pyproject.toml").read_text(encoding="utf-8")

    def test_the_look_uses_only_names_the_theme_has(self):
        """No typed-in colour, and no name that is not there."""
        css = (STATIC / "show-me.css").read_text(encoding="utf-8")
        theme = (STATIC / "gg" / "gg-theme.css").read_text(encoding="utf-8")
        assert set(re.findall(r"--gg-[\w-]+", css)) <= set(re.findall(r"(--gg-[\w-]+):", theme))
        assert not re.search(r":[^;{}]*#[0-9a-fA-F]{3,8}\b|rgba?\(", css)


class TestTheFirstTime:
    async def test_it_opens_by_itself_once(self, desk):
        """The first start-up ever offers it. Skip, and the next one does not."""
        await desk.practice.greet()
        assert desk.practice.screen == "welcome"
        await desk.press("skip")
        assert desk.practice.screen == "" and desk.config == {"show_me": {"seen": True}}
        await desk.practice.greet()
        assert desk.practice.screen == ""

    async def test_a_prompter_already_in_use_is_not_interrupted(self, desk):
        """One that has recorded before this version came is nobody's first time."""
        (desk.media / "session_20261224_120000.json").write_text("{}", encoding="utf-8")
        await desk.practice.greet()
        assert desk.practice.screen == "" and desk.saves == 0

    async def test_a_hire_kit_greets_every_time(self, desk):
        """The owner's last question: it opens at every start-up, whatever has been recorded."""
        await desk.press("show", "setup")
        desk.practice.question = 4
        assert await desk.practice.do("greet", 1) == ""
        assert desk.practice.state()["greet"]
        await desk.practice.end()
        await desk.practice.greet()
        assert desk.practice.screen == "welcome"


class TestTheLesson:
    async def test_from_the_welcome_to_the_end_by_voice(self, desk):
        """Every step in turn, with the words following what is said."""
        practice = desk.practice
        await desk.press("show", "lesson", "script", "pick", "start", "record")
        assert practice.rec and practice.screen == "read"
        await desk.until(lambda: practice.listener is not None)
        voice = practice.listener
        for end in range(4, practice.starts[3] + 1, 4):
            voice.says(*WORDS[:end])
            await asyncio.sleep(0.12)
        voice.says(*WORDS[:practice.starts[3]])
        await desk.until(lambda: practice.now.get("do") == "again")
        at = practice.word
        await desk.press("again")
        assert practice.word < at and practice.word in practice.starts
        line = practice.word
        await asyncio.sleep(0.05)
        await desk.until(lambda: practice.follower.clock() - practice.follower._from > 0.05)
        voice.says(*WORDS[line:practice.until])
        await desk.until(lambda: practice.now.get("do") == "bigger")
        await desk.press("bigger")
        assert practice.size == 1
        await desk.press("stop")
        assert practice.screen == "done" and practice.step == -1
        assert voice.stopped or await asyncio.sleep(0.1) or voice.stopped
        await desk.press("home")
        assert practice.state()["screen"] == "" and not practice.state()["resume"]

    async def test_another_button_never_loses_the_step(self, desk):
        """It is told that comes later; Stop too early asks, and carries on."""
        await desk.press("show", "lesson", "mic")
        assert desk.practice.step == 0 and "comes later" in desk.practice.tip
        await desk.press("stop")
        assert desk.practice.menu
        await desk.press("carry")
        assert desk.practice.step == 0 and not desk.practice.menu

    async def test_a_press_that_came_twice_is_not_told_off(self, desk):
        """A and A again before the screen had changed."""
        await desk.press("show", "lesson", "script", "script", "pick", "pick")
        assert desk.practice.now["do"] == "start" and desk.practice.tip == ""

    async def test_every_step_can_be_skipped_and_gone_back_to(self, desk):
        """There and back again, never landing on a stretch that only waits."""
        await desk.press("show", "lesson")
        seen = [desk.practice.now["do"]]
        while seen[-1] != "stop":
            await desk.press("menu", "next")
            seen.append(desk.practice.now["do"])
        assert seen == [s["do"] for s in LESSON["steps"] if "do" in s]
        for button in reversed(seen[:-1]):
            await desk.press("menu", "prev")
            assert desk.practice.now["do"] == button

    async def test_leaving_halfway_carries_on_from_there(self, desk):
        """The front page's button says so, until the prompter is started again."""
        await desk.to("again")
        await desk.press("menu", "leave")
        assert desk.practice.state()["resume"] and desk.practice.screen == ""
        await desk.press("show")
        assert desk.practice.now["do"] == "again"

    async def test_with_no_microphone_the_words_move_by_themselves(self, desk):
        """It says so, and can still be finished."""
        desk.server.level = lambda: {"missing": True}
        await desk.press("show", "lesson", "script", "pick", "start")
        await desk.until(lambda: desk.practice.steady)
        await desk.press("record")
        assert desk.practice.tip == NO_MIC
        await desk.until(lambda: desk.practice.word >= 2)

    async def test_with_no_speech_model_too(self, desk):
        """A model that will not load ends nothing."""
        def missing():
            raise FileNotFoundError("no model")
        desk.practice.load = missing
        await desk.press("show", "lesson", "script", "pick", "start", "record")
        await desk.until(lambda: desk.practice.steady)
        assert desk.practice.tip == NO_MODEL

    async def test_a_voice_that_is_not_heard_is_asked_about(self, desk, monkeypatch):
        """And the words can be set to move by themselves instead."""
        monkeypatch.setattr(practice_mod, "QUIET", 0.2)
        await desk.press("show", "lesson", "script", "pick", "start", "record")
        await desk.until(lambda: desk.practice.tip == NOT_HEARD)
        assert desk.practice.state()["deaf"]
        await desk.press("steady")
        await desk.until(lambda: desk.practice.word >= 1)

    async def test_walked_away_from_it_shuts(self, desk, monkeypatch):
        """The microphone is not left open for the rest of the day."""
        await desk.to("record")
        monkeypatch.setattr(practice_mod, "LEFT", 0.05)
        await desk.until(lambda: desk.practice.screen == "")
        assert not desk.practice.hearing


class TestItLeavesNoTrace:
    async def test_nothing_is_changed_or_kept(self, desk):
        """The whole lesson, and all that is different afterwards is that it was seen."""
        server = desk.server

        def everything():
            return json.dumps([server.script_text, server.settings, server.take_log.position, server.line_check.stamp, server.is_prompting,
                               server.start_prompting_requested, server.jump_requested, sorted(str(p) for p in desk.media.rglob("*")),
                               server.pipeline.jobs, server.mover.state()], default=str)
        before = everything()
        await desk.to("again")
        await desk.press("again", "on", "back", "record", "record", "bigger", "menu", "next", "menu", "next", "stop", "home")
        assert everything() == before
        assert desk.config == {"show_me": {"seen": True}}
        assert {m["type"] for m in desk.sent} == {"practice"}

    async def test_a_real_start_ends_it(self, desk):
        """From the remote, say: the read comes first, and the practice's listener is gone."""
        await desk.to("record")
        await desk.until(lambda: desk.practice.listener is not None)
        await desk.server._on_start_prompting_message(None, {})
        assert desk.practice.screen == "" and desk.practice.listener is None
        assert await desk.practice.do("show") == "Stop the prompter first" and desk.practice.screen == ""

    async def test_the_microphone_is_only_heard_on_the_script(self, desk):
        """And goes to the recogniser alone."""
        await desk.press("show", "lesson")
        desk.practice.feed(b"\0\0")
        assert not desk.practice.hearing and desk.practice.listener is None
        await desk.press("script", "pick", "start")
        await desk.until(lambda: desk.practice.listener is not None)
        desk.practice.feed(b"\1\1", 1.0)
        assert desk.practice.listener.fed == [b"\1\1"]


class TestSettingUp:
    async def test_the_glass_turns_the_menus_too(self, desk):
        """They are read in the same glass. Saved, and undone by the other answer."""
        await desk.press("show", "setup")
        assert await desk.practice.do("glass", 1) == ""
        assert desk.config["display"]["mirrorHorizontal"] and desk.config["display"]["mirrorMenus"]
        assert desk.practice.state()["glass"]
        await desk.practice.do("glass", 0)
        assert not desk.config["display"]["mirrorHorizontal"]

    async def test_there_and_back(self, desk):
        """Five questions, then the welcome again, with Show me how next."""
        await desk.press("show", "setup", "next", "back", *["next"] * len(LESSON["setup"]))
        assert desk.practice.screen == "welcome"


class TestTheMainLoop:
    async def test_the_sound_reaches_the_practice(self, tmp_path, monkeypatch):
        """The microphone is opened as for the level meter, and shut again after."""
        monkeypatch.setattr(main_mod, "load_config", lambda: {})
        app = AutocueApp(takes_dir=str(tmp_path / "takes"))
        app.server = WebServer(takes_dir=str(tmp_path / "takes"), samples_dir=str(tmp_path / "samples"))
        heard = []

        class Mic:
            rate = want_rate = sample_rate = 16000
            last_chunk_time = 5.0

            def set_gain(self, _db):
                pass

            def get_chunk(self, _wait):
                return b"\1\0" * 160

            def stop(self):
                heard.append("shut")
        app.audio, app._meter_audio = Mic(), True
        monkeypatch.setattr(app, "_mic_setting", lambda _name: 16000)
        app.server.practice.feed = lambda chunk, at: heard.append((len(chunk), at))
        app.server._keep_mic_open()
        await app._meter_tick()
        app.server.meter_until = 0.0
        await app._meter_tick()
        assert heard == [(320, 5.0), "shut"] and app.audio is None

    def test_only_a_model_that_can_follow_is_loaded(self, tmp_path, monkeypatch):
        """Another kind of recogniser: the words move by themselves."""
        app = AutocueApp(takes_dir=str(tmp_path / "takes"))
        app.transcription_config = {"provider": "sherpa", "model_id": "x"}
        assert app._practice_model() is None


# What a person does, in the page itself. `press` is a real key; `go` waits for the step that wants a button
WALK = """(async () => {
  const wait = ms => new Promise(r => setTimeout(r, ms)), out = [];
  const until = async f => { for (let i = 0; i < 100; i++) { if (f()) return true; await wait(50); } out.push('never: ' + f); return false; };
  const press = key => window.dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true }));
  const want = () => (document.querySelector('#show-me .want') || {}).id, at = () => (document.querySelector('.pad-focus') || {}).id;
  await until(() => document.getElementById('sm-lesson'));
  await until(() => at() === 'sm-lesson');
  press('ArrowRight'); out.push(at()); press('ArrowLeft'); out.push(at());
  for (const [key, next] of [['Enter', 'sm-script'], ['Enter', 'sm-pick'], ['Enter', 'sm-start'], ['Enter', 'sm-record']]) { press(key); await until(() => want() === next); out.push(want()); }
  press(' '); await until(() => document.querySelector('#sm-record').textContent.includes('Pause'));
  press('s'); await until(() => at() === 'sm-carry'); out.push(at());
  document.getElementById('sm-leave').click(); await until(() => document.getElementById('show-me').hidden);
  out.push(document.getElementById('sb-show-me').textContent, prompterActive());
  return JSON.stringify(out);
})()"""
PHONE = """(async () => {
  const wait = ms => new Promise(r => setTimeout(r, ms)), out = [], box = document.getElementById('show-me');
  for (let i = 0; i < 60 && showMe.label() !== 'Show me how'; i++) await wait(50);
  await wait(500); out.push(box.hidden);
  showMe.open(); for (let i = 0; i < 60 && box.hidden; i++) await wait(50);
  out.push(box.querySelector('h2').textContent, box.scrollWidth <= innerWidth);
  return JSON.stringify(out);
})()"""


async def in_a_browser(server, path, script, width, height):
    """A page of the real server in a real browser, and what `script` found there."""
    runner = web.AppRunner(server.app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    folder = tempfile.mkdtemp(prefix="practice-")
    args = [browser(), "--headless=new", "--no-first-run", "--disable-extensions", "--remote-debugging-port=0", f"--user-data-dir={folder}",
            f"--window-size={width},{height}", "about:blank"]
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        args.insert(1, "--no-sandbox")
    shown = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        where = Path(folder) / "DevToolsActivePort"
        for _ in range(150):
            if where.is_file() and where.read_text().strip():
                break
            await asyncio.sleep(0.2)
        async with aiohttp.ClientSession() as s:
            async with s.get(f"http://127.0.0.1:{where.read_text().split()[0]}/json") as r:
                target = next(t for t in await r.json(content_type=None) if t["type"] == "page")
            async with s.ws_connect(target["webSocketDebuggerUrl"], max_msg_size=0) as ws:
                async def ask(method, **params):
                    await ws.send_json({"id": 1, "method": method, "params": params})
                    while True:
                        got = await asyncio.wait_for(ws.receive_json(), 40)
                        if got.get("id") == 1:
                            return got.get("result", {})
                await ask("Page.navigate", url=f"http://127.0.0.1:{port}{path}")
                for _ in range(100):
                    ready = await ask("Runtime.evaluate", expression="document.readyState === 'complete' && typeof showMe === 'object'")
                    if ready.get("result", {}).get("value"):
                        break
                    await asyncio.sleep(0.1)
                got = await ask("Runtime.evaluate", expression=script, awaitPromise=True)
                return json.loads(got["result"]["value"])
    finally:
        shown.terminate()
        shown.wait(10)
        await runner.cleanup()
        shutil.rmtree(folder, ignore_errors=True)


@pytest.mark.skipif(not browser(), reason="no browser to open the prompter in")
class TestInABrowser:
    async def test_the_prompter_by_its_keys(self, desk):
        """The first start: the highlight, each step by a key, the menu, and the way back to the front page."""
        del desk.server.broadcast           # the real one: the page is told by its socket
        await desk.practice.greet()
        assert await in_a_browser(desk.server, "/", WALK, 1280, 720) == [
            "sm-setup", "sm-lesson", "sm-script", "sm-pick", "sm-start", "sm-record", "sm-carry", "Carry on practising", False]

    async def test_the_remote_waits_to_be_asked(self, desk):
        """The welcome is the prompter's: a producer's phone is not covered by it until they ask."""
        del desk.server.broadcast
        await desk.practice.greet()
        assert await in_a_browser(desk.server, "/remote", PHONE, 420, 860) == [True, "New to PiPrompter?", True]
