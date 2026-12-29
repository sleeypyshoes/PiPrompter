"""
The quick screen fixes from the hardening review: what the prompter says
while it gets ready, when the clock starts, the side margin, the remote's
buttons on a phone, and the two pages sent squeezed.
"""

import gzip
import re
from pathlib import Path

import aiohttp
import pytest
import yaml
from aiohttp import web

import autocue.server as server_mod
from autocue.config import DEFAULT_CONFIG
from autocue.server import WebServer

ROOT = Path(__file__).parent.parent
STATIC = ROOT / "src" / "autocue" / "static"


def page(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8")


def between(text: str, start: str, end: str) -> str:
    """The part of a page from one marker up to the next."""
    at = text.index(start)
    return text[at:text.index(end, at + len(start))]


@pytest.fixture
async def site(tmp_path, monkeypatch):
    """The real server, routes and all, on a real port."""
    monkeypatch.setattr(server_mod, "load_config", lambda: {})
    monkeypatch.setattr(server_mod, "save_config", lambda config: True)
    monkeypatch.setattr(server_mod.suite, "machine_kind", lambda: "pi")       # wherever the tests are run
    monkeypatch.chdir(tmp_path)
    server = WebServer(takes_dir=str(tmp_path / "takes"), samples_dir=str(tmp_path / "samples"),
                       scripts_folder=str(tmp_path / "scripts"))
    runner = web.AppRunner(server.app)
    await runner.setup()
    listener = web.TCPSite(runner, "127.0.0.1", 0)
    await listener.start()
    port = listener._server.sockets[0].getsockname()[1]
    async with aiohttp.ClientSession(auto_decompress=False) as session:
        yield server, f"http://127.0.0.1:{port}", session
    await runner.cleanup()


class TestGettingReadyToListen:
    """Prompter 1 and 2: plain words while the model loads, and no clock until the read can be heard."""

    def test_the_loading_screen_says_what_is_happening_and_names_no_model(self):
        index = page("index.html")
        overlay = between(index, '<div id="loading-overlay">', "<script>")
        assert "Getting ready to listen" in overlay
        assert "Loading Model" not in index and "loading-model-name" not in index
        loading = between(index, "function handleModelLoadingStatus(data) {", "// Settings change handlers")
        assert "console.log('Speech model:'" in loading                      # still there to be found, in the log

    def test_the_clock_does_not_start_when_the_text_comes_up(self):
        """It ran from the press of Start, through the seconds the model takes to load."""
        index = page("index.html")
        activate = between(index, "function activatePrompterMode(at = 0) {", "function exitPrompter() {")
        assert "if (listening && !isPaused) startTimer();" in activate
        assert "\n            startTimer();" not in activate

    def test_on_air_and_the_clock_start_when_the_prompter_says_it_is_listening(self):
        index = page("index.html")
        assert "case 'listening':\n                    if (free.on) break;" in index      # a freestyle shoot has no reading view
        assert "                    setListening(true, data.microphone !== false);" in index
        listen = between(index, "function setListening(on, microphone = true) {", "function handleMessage(data) {")
        assert "if (began && prompterActive() && !isPaused) startTimer();" in listen
        status = between(index, "function statusNow() {", "function setListening(")
        assert "isPaused ? 'Paused' : !listening ? 'Getting ready' : micOk ? 'On Air' : 'No microphone'" in status
        idle = between(index, "function serverIdle() {", "// Said when the connection to the prompter is lost")
        assert "listening = false;" in idle

    def test_a_page_opened_in_the_middle_of_a_read_is_told_too(self):
        index = page("index.html")
        init = between(index, "case 'init':", "case 'line_check_state':")
        assert "else setListening(!!data.listening, data.microphone !== false);" in init

    def test_nothing_else_puts_on_air_up_or_runs_the_clock_early(self):
        index = page("index.html")
        assert index.count("'On Air'") == 1                                  # only where the status is worked out
        assert "if (!isPaused && listening) {" in between(index, "function resetDisplay() {", "// Timer functions")
        assert "else if (listening) resumeTimer();" in between(index, "function setPaused(paused) {", "// ----")

    async def test_the_server_says_whether_it_is_listening_when_a_page_connects(self, site):
        server, base, session = site
        ws = await session.ws_connect(base + "/ws")
        for _ in range(10):
            message = await ws.receive_json()
            if message["type"] == "init":
                break
        assert message["type"] == "init" and message["listening"] is False and message["microphone"] is False
        await ws.close()

    async def test_listening_started_is_told_to_every_screen_and_stop_ends_it(self, site):
        server, base, session = site
        sent = []

        async def capture(message):
            sent.append(message)
        server.broadcast = capture
        server.audio_idle = lambda: False
        await server.listening_started()
        assert server.is_listening and sent[-1] == {"type": "listening", "microphone": True}
        await server.stop_prompting()
        assert not server.is_listening


class TestStartWithNoMicrophone:
    """Prompter 3: said once, and Start says what it will do."""

    def test_the_ready_screen_says_it_once_in_the_microphone_row(self):
        index = page("index.html")
        ready = between(index, "function renderStandby() {", "function standbyShow(on) {")
        assert "'No mic. Scroll by hand'" in ready and "'Not plugged in'" in ready       # the row
        assert "'No microphone'" not in ready                                # and not the heading as well
        assert "const kicker = hasScript || ptFree() ? (audio ? 'Ready: sound only' : 'Ready') : 'No script';" in ready

    def test_start_says_it_will_run_with_manual_scroll(self):
        index = page("index.html")
        ready = between(index, "function renderStandby() {", "function standbyShow(on) {")
        assert "No mic. Scroll by hand" in ready      # said on the tile, so Start stays short
        assert "document.getElementById('sb-start').disabled = !hasScript && !ptFree();" in ready   # and still can be pressed

    def test_the_reader_is_told_how_to_move_the_text(self):
        index = page("index.html")
        listen = between(index, "function setListening(on, microphone = true) {", "function handleMessage(data) {")
        assert "toast('No microphone: scroll with the triggers, or from the remote'" in listen


class TestSideMargin:
    """Prompter 4: the text's width can be set, as the picture is wider than the glass."""

    def test_it_is_a_display_setting_with_todays_width_as_the_default(self):
        assert DEFAULT_CONFIG["display"]["sideMargin"] == 10
        shipped = yaml.safe_load((ROOT / ".autocue.default.yaml").read_text(encoding="utf-8"))
        assert shipped["display"]["sideMargin"] == 10

    def test_the_default_leaves_ten_millimetres_clear_inside_the_glass(self):
        """The picture is about 310 mm wide and the glass 300 mm, so 5 mm of picture is lost each side."""
        margin = 310 * DEFAULT_CONFIG["display"]["sideMargin"] / 100
        assert margin - (310 - 300) / 2 >= 10

    def test_the_prompter_has_it_under_text_and_uses_it(self):
        index = page("index.html")
        row = between(index, 'id="setting-sideMargin"', ">")
        assert 'type="number"' in index[index.index('id="setting-sideMargin"') - 60:index.index('id="setting-sideMargin"')]
        assert 'min="0"' in row and 'max="30"' in row
        section = index[index.rindex('<div class="settings-section"', 0, index.index('id="setting-sideMargin"')):
                        index.index('id="setting-sideMargin"')]
        assert 'data-group="text"' in section
        assert "padding: 0 var(--side-margin, 10vw);" in between(index, "#prompter-container {", "}")
        apply = between(index, "function applySettings(s) {", "function clampEyeLine(value) {")
        assert "root.style.setProperty('--side-margin', clampMargin(s.sideMargin) + 'vw');" in apply
        assert "sideMargin: clampMargin(document.getElementById('setting-sideMargin').value)," in between(
            index, "function getSettings() {", "function saveConfig() {")

    def test_a_settings_file_without_it_reads_as_the_default(self):
        """The Pi's own file was written before the setting existed."""
        index = page("index.html")
        clamp = between(index, "function clampMargin(value) {", "function getSettings() {")
        assert "if (value === undefined || value === null || value === '' || !Number.isFinite(n)) return 10;" in clamp
        assert "return Math.min(30, Math.max(0, n));" in clamp

    def test_the_remote_has_it_under_text(self):
        remote = page("remote.html")
        text = between(remote, '<div class="section-title">Text</div>', '<div class="section-title">Layout</div>')
        assert 'data-setting="sideMargin" min="0" max="30" step="1"' in text and 'id="v-sideMargin"' in text
        assert "sideMargin: '%'" in remote

    async def test_it_is_passed_on_and_saved_like_the_other_settings(self, site, monkeypatch):
        server, base, session = site
        saved = {}
        monkeypatch.setattr(server_mod, "save_config", lambda config: saved.update(config) or True)
        ws = await session.ws_connect(base + "/ws")
        await ws.send_json({"type": "settings", "settings": {"sideMargin": 6}})
        for _ in range(20):
            message = await ws.receive_json()
            if message["type"] == "settings_updated":
                break
        assert message["settings"]["sideMargin"] == 6
        await ws.send_json({"type": "save_config"})
        for _ in range(20):
            if (await ws.receive_json())["type"] == "config_saved":
                break
        assert saved["display"]["sideMargin"] == 6
        await ws.close()


class TestTheRemoteOnAPhone:
    """Remote 6 to 10."""

    PHONE = "@media (max-width: 1119px) {"

    def phone(self) -> str:
        remote = page("remote.html")
        return between(remote, "/* ======================================================== phone layout", "/* ======================================================= laptop layout")

    def test_the_small_buttons_are_big_enough_to_press(self):
        """Said, Script, Plain text and Edit text were 25 px tall, and the settings' groups 36 px."""
        phone = self.phone()
        assert self.PHONE in phone
        assert re.search(r"#view-bar button \{[^}]*min-height: 44px;", phone)
        assert re.search(r"#set-nav button \{[^}]*min-height: 46px;", page("remote.html"))

    def test_the_two_line_buttons_say_which_way_they_go(self):
        """Both were labelled Sentence."""
        remote = page("remote.html")
        assert '<button class="ctl" id="prev-btn" type="button"><span class="ico">▲</span>Back a line</button>' in remote
        assert '<button class="ctl" id="next-btn" type="button"><span class="ico">▼</span>Next line</button>' in remote
        assert ">Sentence<" not in remote

    def test_a_dropdown_gets_the_full_width_under_its_label(self):
        """Beside its label a long choice was cut off."""
        phone = self.phone()
        assert ".row { flex-wrap: wrap; }" in phone
        assert ".row > select:not([style]) { flex: 1 1 100%; min-width: 0; max-width: 100%; }" in phone

    def test_the_script_starts_at_the_top(self):
        """A third of the phone's screen was empty above the first line."""
        phone = self.phone()
        assert re.search(r"#preview::before \{ height: 56px; \}", phone)
        remote = page("remote.html")
        assert '#preview::before { content: ""; display: block; height: 35%; }' in remote     # the laptop keeps its eye-line

    def test_the_hint_stops_short_of_the_said_and_script_switch(self):
        """At 1440 wide it ran about 30 px under the switch."""
        remote = page("remote.html")
        hint = between(remote, "    #hint {\n", "}")
        for needle in ("flex: 1;", "min-width: 0;", "white-space: nowrap;", "overflow: hidden;", "text-overflow: ellipsis;"):
            assert needle in hint, needle
        assert "position: absolute" not in hint
        # One row holds both, so the hint has only what the buttons leave
        row = between(remote, '<div id="over-bar">', '<div id="edit-bar">')
        assert row.index('<div id="hint">') < row.index('<div id="view-bar">')
        assert "display: flex;" in between(remote, "    #over-bar {\n", "}")
        assert "flex: none;" in between(remote, "    #view-bar {", "}")


class TestThePagesAreSentSqueezed:
    """Server 11: a quarter of the size, which a phone on the hotspot feels."""

    @pytest.mark.parametrize("path, name", [("/", "index.html"), ("/remote", "remote.html")])
    async def test_a_browser_that_takes_gzip_gets_it(self, site, path, name):
        server, base, session = site
        raw = (STATIC / name).read_bytes()
        async with session.get(base + path, headers={"Accept-Encoding": "gzip, deflate"}) as r:
            body = await r.read()
            assert r.status == 200 and r.headers["Content-Encoding"] == "gzip"
            assert r.headers["Content-Type"].startswith("text/html") and "Accept-Encoding" in r.headers["Vary"]
        assert gzip.decompress(body) == raw
        assert len(body) < len(raw) / 3

    @pytest.mark.parametrize("path, name", [("/", "index.html"), ("/remote", "remote.html")])
    async def test_one_that_does_not_gets_the_page_as_it_is(self, site, path, name):
        server, base, session = site
        async with session.get(base + path, headers={"Accept-Encoding": "identity"}) as r:
            assert r.status == 200 and "Content-Encoding" not in r.headers
            assert await r.read() == (STATIC / name).read_bytes()

    async def test_the_squeezing_is_done_once_and_again_when_the_page_changes(self, site, monkeypatch, tmp_path):
        server, base, session = site
        calls = []
        real = gzip.compress
        monkeypatch.setattr(server_mod.gzip, "compress", lambda data, *a, **k: (calls.append(1), real(data, *a, **k))[1])
        for _ in range(3):
            async with session.get(base + "/remote", headers={"Accept-Encoding": "gzip"}) as r:
                await r.read()
        assert len(calls) == 1
        kept = server._pages[("remote.html", False)]
        server._pages[("remote.html", False)] = (kept[0] - 1, kept[1], kept[2])       # as if the file had been changed
        async with session.get(base + "/remote", headers={"Accept-Encoding": "gzip"}) as r:
            await r.read()
        assert len(calls) == 2


class TestTheReadingFonts:
    """Prompter 5: kept on the prompter itself. It is often on a hotspot with no internet."""

    FONTS = STATIC / "fonts"

    @staticmethod
    def offered(html: str, marker: str) -> list[str]:
        """The font choices of one settings screen, as their CSS values."""
        menu = html[html.index(marker):]
        menu = menu[:menu.index("</select>")]
        return re.findall(r"<option value='([^']+)'", menu)

    def test_nothing_is_fetched_from_the_internet(self):
        for name in ("index.html", "remote.html", "edit.html"):
            html = page(name)
            assert "fonts.googleapis.com" not in html and "fonts.gstatic.com" not in html, name

    def test_both_settings_screens_offer_the_same_fonts(self):
        on_prompter = self.offered(page("index.html"), 'id="setting-fontFamily"')
        on_remote = self.offered(page("remote.html"), 'data-setting="fontFamily"')
        assert on_prompter == on_remote and len(on_prompter) >= 4

    def test_every_named_font_offered_is_on_the_prompter(self):
        """Crimson Pro and Playfair Display were offered and never loaded."""
        index = page("index.html")
        named = [re.match(r'"([^"]+)"', choice).group(1)
                 for choice in self.offered(index, 'id="setting-fontFamily"') if choice.startswith('"')]
        assert named == ["Merriweather", "Crimson Pro", "Playfair Display"]
        for family in named:
            for weight in (400, 700):
                file = f"{family.lower().replace(' ', '-')}-{weight}.woff2"
                face = (f'@font-face {{ font-family: "{family}"; font-weight: {weight}; font-display: swap; '
                        f'src: url("/fonts/{file}") format("woff2"); }}')
                assert face in index, face
                assert (self.FONTS / file).read_bytes()[:4] == b"wOF2", file

    def test_the_fonts_say_where_they_came_from(self):
        note = (self.FONTS / "LICENCE.txt").read_text(encoding="utf-8")
        for family in ("Merriweather", "Crimson Pro", "Playfair Display"):
            assert family in note
        assert "SIL Open Font License" in note

    def test_the_chosen_font_is_fetched_before_the_text_comes_up(self):
        """Otherwise the first lines are laid out in the stand-in font and jump when the real one arrives."""
        apply = between(page("index.html"), "function applySettings(s) {", "function clampEyeLine(value) {")
        assert "document.fonts.load('1em ' + s.fontFamily)" in apply and "document.fonts.load('700 1em ' + s.fontFamily)" in apply

    async def test_the_server_hands_them_out(self, site):
        server, base, session = site
        async with session.get(base + "/fonts/merriweather-400.woff2") as r:
            assert r.status == 200 and r.headers["Content-Type"] == "font/woff2"
            assert "max-age" in r.headers["Cache-Control"]
            assert await r.read() == (self.FONTS / "merriweather-400.woff2").read_bytes()

    @pytest.mark.parametrize("name", ["nothing-400.woff2", "LICENCE.txt", "..%2Fremote.html", "%2e%2e%2fserver.py"])
    async def test_and_nothing_else_from_that_folder_or_outside_it(self, site, name):
        server, base, session = site
        async with session.get(base + "/fonts/" + name) as r:
            assert r.status == 404


class TestTheShippedSettings:
    def test_the_speech_model_is_the_british_one(self):
        """Server 12: the file still named the American model."""
        shipped = yaml.safe_load((ROOT / ".autocue.default.yaml").read_text(encoding="utf-8"))
        assert shipped["transcription"]["model_id"] == "vosk-en-gb-small"
        from autocue.providers.vosk_provider import VoskProvider
        assert any(m.id == "vosk-en-gb-small" for m in VoskProvider.get_available_models())
