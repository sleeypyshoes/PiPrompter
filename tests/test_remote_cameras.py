"""
Multicam in a Cameras tab of the phone remote (2026-12-21): its own page in a frame, with Start,
Stop and Freestyle always in reach, loaded only while somebody is looking at it.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

PAGE = (Path(__file__).parents[1] / "src" / "autocue" / "static" / "remote.html").read_text(encoding="utf-8")
NODE = shutil.which("node")


def between(start, end):
    i = PAGE.index(start)
    return PAGE[i:PAGE.index(end, i)]


CAMS = between("    const mcam = {", "    $('start-btn').addEventListener")

# Just enough of a page for the tab's own script to run: every element is a plain object
STAGE = r"""
const els = {}, posted = [], sent = [], handlers = {};
const make = id => ({ id, hidden: true, textContent: '', innerHTML: '', className: '', attrs: {}, options: [], selectedIndex: -1,
    classList: { toggle() {}, contains: () => false }, on: {},
    addEventListener(t, f) { this.on[t] = f; }, click() { if (this.on.click) this.on.click({}); },
    firstElementChild: {}, getAttribute(a) { return this.attrs[a]; }, setAttribute(a, v) { this.attrs[a] = v; },
    hasAttribute(a) { return a in this.attrs; }, removeAttribute(a) { delete this.attrs[a]; },
    set src(v) { this.attrs.src = v; }, get src() { return this.attrs.src; },
    contentWindow: { postMessage: (m, to) => posted.push([m, to]) } });
const $ = id => els[id] = els[id] || make(id);
const PHONE = { matches: true };
let look = { visible: true, tab: true }, answer = {}, reach = true, asked = 0;
const shown = () => look.tab;
const document = { documentElement: { dataset: {} }, fullscreenEnabled: true, fullscreenElement: null, get visibilityState() { return look.visible ? 'visible' : 'hidden'; }, body: make('body'),
    addEventListener() {}, querySelector: () => make('nav') };
const window = { addEventListener: (t, f) => { handlers[t] = f; } };
const addEventListener = () => {}, matchMedia = () => ({ matches: false });
let location = { protocol: 'http:', hostname: '192.168.1.50' };
const setInterval = () => 0;
const fetch = async url => { if (url === '/multicam') { asked++; return { ok: true, json: async () => answer }; }
    if (!reach) throw new Error('no'); return {}; };
const send = m => { sent.push(m); return true; }, flash = () => {}, escapeHtml = t => t, freeStart = way => sent.push('start ' + way);
let free = { on: false, phase: 'idle', started: 0 }, state = { prompting: false, paused: false }, rec = { cameras: [] };
const NOW = { up: true, api: 3, version: '0.13.0', url: 'http://127.0.0.1:8080', port: 8080 };
const says = data => handlers.message({ data, source: $('cam-frame').contentWindow, origin: mcam.origin });
"""


def run(body):
    if not NODE:
        pytest.skip("needs node")
    js = STAGE + CAMS + "\n(async () => {" + body + "\n})().then(r => console.log(JSON.stringify(r)));"
    done = subprocess.run([NODE, "-"], input=js, capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


class TestLoadedOnlyWhileLookedAt:
    def test_the_page_starts_with_an_empty_frame(self):
        assert '<iframe id="cam-frame" title="Cameras" hidden></iframe>' in PAGE
        assert 'data-tab="cams"' in PAGE and 'id="tab-cams"' in PAGE and 'id="cams-wide"' in PAGE

    def test_reached_at_the_address_this_page_came_from(self):
        assert run("answer = NOW; await camsCheck(); return $('cam-frame').src;") == "http://192.168.1.50:8080/?view=remote"

    def test_an_engine_on_another_machine_keeps_its_own_address(self):
        out = run("answer = { ...NOW, url: 'http://192.168.1.9:8080' }; await camsCheck(); return $('cam-frame').src;")
        assert out == "http://192.168.1.9:8080/?view=remote"

    @pytest.mark.parametrize("away", ["look.tab = false", "look.visible = false"])
    def test_emptied_when_the_tab_or_the_phone_is_left(self, away):
        out = run(f"answer = NOW; await camsCheck(); {away}; await camsCheck();"
                  "return [$('cam-frame').hasAttribute('src'), $('cam-frame').hidden, mcam.origin];")
        assert out == [False, True, ""]

    def test_nothing_is_asked_while_the_tab_is_closed(self):
        assert run("look.tab = false; answer = NOW; await camsCheck(); return asked;") == 0

    def test_left_while_it_was_still_asking(self):
        out = run("answer = NOW; const p = camsCheck(); look.tab = false; await p; return $('cam-frame').hasAttribute('src');")
        assert out is False


class TestSaysWhyThereAreNoPictures:
    @pytest.mark.parametrize("setup, words", [
        ("answer = { ...NOW, up: false, problem: \"The multicam engine isn't running\" }", "isn't running"),
        ("answer = { ...NOW, api: 2, version: '0.12.0' }", "0.13 or later"),
        ("answer = NOW; reach = false", "same Wi-Fi"),
    ])
    def test_in_words_with_nothing_loaded_and_freestyle_still_there(self, setup, words):
        why, loaded, free_hidden = run(
            setup + "; await camsCheck(); camsBar(); return [$('cam-why').textContent, $('cam-frame').hasAttribute('src'), $('cam-free').hidden];")
        assert words in why and loaded is False and free_hidden is False


class TestOneRecordButton:
    READY = "answer = NOW; await camsCheck(); says({ type: 'multicam-pad', ready: true, recordButton: true });"

    def test_ours_goes_when_multicam_has_one(self):
        assert run(self.READY + "return $('cam-free').hidden;") is True
        assert run("answer = NOW; await camsCheck(); says({ type: 'multicam-pad', ready: true }); return $('cam-free').hidden;") is False

    def test_a_press_starts_at_once_and_a_highlight_does_nothing(self):
        out = run(self.READY + "says({ type: 'multicam-pad', action: 'record' }); const a = sent.length;"
                  "says({ type: 'multicam-pad', action: 'record', press: true }); return [a, sent];")
        assert out == [0, ["start new|"]]

    @pytest.mark.parametrize("going, stop", [
        ("free.on = true", "stop_freestyle"), ("state.prompting = true", "stop_prompting"),
        ("rec.cameras = [{ recording: true }]", "stop_cameras")])
    def test_a_press_stops_what_is_running(self, going, stop):
        out = run(self.READY + f"{going}; says({{ type: 'multicam-pad', action: 'record', press: true }}); return sent;")
        assert out == [{"type": stop}]

    def test_multicam_is_told_how_things_stand_once_per_change(self):
        out = run(self.READY + "camsBar(); free.on = true; free.started = 1700000000; camsBar(); camsBar(); return posted;")
        to = "http://192.168.1.50:8080"
        assert out == [[{"type": "multicam-host", "toasts": True, "recordFloat": False}, to],
                       [{"type": "multicam-host", "clean": True}, to],
                       [{"type": "multicam-record-state", "state": "idle"}, to],
                       [{"type": "multicam-record-state", "state": "recording", "started_at": 1700000000000}, to]]

    def test_its_page_wears_the_prompters_theme_and_is_told_once_per_change(self):
        out = run("document.documentElement.dataset = { ggTheme: 'midnight' }; answer = NOW; await camsCheck();"
                  "camsTheme(); says({ type: 'multicam-pad', ready: true, theme: true }); camsTheme();"
                  "document.documentElement.dataset.ggTheme = 'light'; camsTheme(); camsTheme();"
                  "says({ type: 'multicam-pad', ready: true, theme: true });"
                  "return posted.map(p => p[0]).filter(m => m.type === 'multicam-host');")
        clean = {"type": "multicam-host", "clean": True}
        assert out == [{"type": "multicam-host", "toasts": True, "recordFloat": False}, {"type": "multicam-host", "theme": "midnight"}, clean,
                       {"type": "multicam-host", "theme": "light"}, {"type": "multicam-host", "toasts": True, "recordFloat": False},
                       {"type": "multicam-host", "theme": "light"}, clean]

    def test_an_older_multicam_is_not_told_the_theme(self):
        out = run("document.documentElement.dataset = { ggTheme: 'midnight' };" + self.READY +
                  "camsTheme(); return posted.map(p => p[0]).filter(m => 'theme' in m);")
        assert out == []

    def test_only_the_frame_is_listened_to(self):
        out = run(self.READY + "const m = { type: 'multicam-pad', action: 'record', press: true };"
                  "handlers.message({ data: m, source: {}, origin: mcam.origin });"
                  "handlers.message({ data: m, source: $('cam-frame').contentWindow, origin: 'http://evil.example' });"
                  "return sent;")
        assert out == []

    def test_there_is_one_full_screen_button_the_remotes(self):
        """multicam draws its own only where its frame may go full screen (allow) or once told how things stand."""
        assert "multicam-fullscreen-state" not in run(self.READY + "return posted.map(p => p[0].type);")
        assert "multicam-fullscreen-state'" not in PAGE and 'allow="fullscreen"' not in PAGE

    def test_its_mark_button_marks_the_shoot(self):
        out = run(self.READY + "free.on = true; says({ type: 'multicam-pad', mark: true, at: '2026-12-21T23:00:00Z' }); return sent;")
        assert out == [{"type": "freestyle_mark", "ts": 1797894000000}]


class TestTheCleanView:
    """Its controls are put away and brought back from the line over the pictures; multicam keeps which, and says it."""

    READY = "answer = NOW; await camsCheck(); says({ type: 'multicam-clean', on: true }); says({ type: 'multicam-pad', ready: true, recordButton: true });"
    BAR = "return [$('clean-btn').hidden, $('clean-btn').attrs['aria-pressed'], $('clean-rec').hidden];"

    def test_one_that_never_says_has_no_button_and_keeps_its_own(self):
        assert run("answer = NOW; await camsCheck(); says({ type: 'multicam-pad', ready: true, recordButton: true });"
                   "return [$('clean-btn').hidden, $('clean-rec').hidden, $('cam-free').hidden];") == [True, True, True]

    def test_ours_stays_unless_it_shows_one_with_its_controls_hidden(self):
        assert run(self.READY + "return $('cam-free').hidden;") is False
        first = self.READY.replace("recordButton: true", "recordButton: true, recordInClean: true")
        assert run(first + "return $('cam-free').hidden;") is False         # from before it was told to leave it to us
        its = self.READY + "says({ type: 'multicam-record-in-clean', on: true });"
        assert run(its + "return $('cam-free').hidden;") is True
        assert run(its + "says({ type: 'multicam-clean', on: false }); return $('cam-free').hidden;") is False
        assert run(its + "says({ type: 'multicam-record-in-clean', on: false }); return $('cam-free').hidden;") is False

    def test_it_is_told_at_every_ready_to_leave_record_to_us(self):
        hosts = run(self.READY + "says({ type: 'multicam-pad', ready: true, recordButton: true }); return posted.map(p => p[0]).filter(m => 'recordFloat' in m);")
        assert hosts == [{"type": "multicam-host", "toasts": True, "recordFloat": False}] * 2

    def test_the_two_that_start_something_say_so_in_words_on_a_phone(self):
        assert "#nav-go::after { content: attr(data-said);" in PAGE
        assert 'body.cams-open nav button[data-view="free"] { font-size: 11px;' in PAGE
        assert run(self.READY + "free.on = true; camsBar(); return $('nav-go').attrs['data-said'];") == "Stop"

    def test_only_its_answer_is_shown(self):
        assert run(self.READY + self.BAR) == [False, "false", True]
        pressed = self.READY + "posted.length = 0; $('clean-btn').click();"
        assert run(pressed + "return posted;") == [[{"type": "multicam-set-clean", "on": False}, "http://192.168.1.50:8080"]]
        assert run(pressed + self.BAR) == [False, "false", True]
        assert run(pressed + "says({ type: 'multicam-clean', on: false });" + self.BAR) == [False, "true", False]
        assert run(pressed + "says({ type: 'multicam-controls', on: true });" + self.BAR) == [False, "false", True]

    def test_forgotten_with_the_frame(self):
        assert run(self.READY + "look.tab = false; await camsCheck();" + self.BAR)[0] is True

    def test_its_record_button_is_ours_then(self):
        """multicam puts its own away once it is told whose the button is."""
        assert run(self.READY + "PHONE.matches = false; camsBar(); return [$('cam-free').hidden, $('clean-rec').hidden];") == [False, True]
        assert run(self.READY + "says({ type: 'multicam-clean', on: false }); $('clean-rec').click(); return sent;") == ["start new|"]

    @pytest.mark.parametrize("going, said", [("", "Start"), ("free.on = true;", "Stop"), ("state.prompting = true;", "Stop"),
                                             ("rec.cameras = [{ recording: true }];", "Stop")])
    def test_stop_is_there_while_anything_runs(self, going, said):
        assert run(self.READY + going + "camsBar(); return $('nav-go').attrs['aria-label'];") == said

    def test_the_icons_have_names(self):
        nav = between("<nav>", "</nav>")
        for name in ("Read", "Freestyle", "Start", "Cameras", "Review"):
            assert f'aria-label="{name}"' in nav

    def test_kept_clear_of_a_camera_hole(self):
        assert '<meta name="piprompter-app" content="cutout">' in PAGE and "viewport-fit=cover" in PAGE
        for side in ("top", "right", "bottom", "left"):
            assert PAGE.count(f"env(safe-area-inset-{side})") == 1 and f"--safe-{side}: var(--app-{side}, env(safe-area-inset-{side}))" in PAGE
        assert "body.in-app.cams-open #ph-status { max-width: calc(50vw - 46px); }" in PAGE


def test_multicams_pin_is_never_handled_here():
    """It asks in its own page; the remote neither stores it nor passes it on."""
    assert "lan_pin" not in PAGE and "api/login" not in PAGE and "/api/lan" not in PAGE


class TestOpenedOverTheInternet:
    """A secure page cannot show multicam's plain one, so the tab says where to go instead (asked for on 2026-12-22)."""

    def tab(self, address, then="return [$('cam-why').hidden, $('cam-why').innerHTML, $('cam-frame').hasAttribute('src'), looked];"):
        stage = STAGE.replace("if (url === '/multicam')", f"if (url === '/remote-address') {{ looked.push(url); return {{ ok: true, json: async () => ({json.dumps(address)}) }}; }}\n    if (url === '/multicam')")
        js = stage + "const looked = [];\n" + CAMS + "\n(async () => { answer = NOW; location = { protocol: 'https:', hostname: 'x.example' }; await camsCheck();" + then + \
            "\n})().then(r => console.log(JSON.stringify(r)));"
        if not NODE:
            pytest.skip("needs node")
        done = subprocess.run([NODE, "-"], input=js, capture_output=True, text=True, encoding="utf-8", timeout=60)
        assert done.returncode == 0, done.stderr
        return json.loads(done.stdout)

    def test_it_links_to_the_same_tab_on_the_prompters_own_network(self):
        hidden, html, framed, _ = self.tab({"url": "http://10.0.0.5:8000/remote", "network": "Studio"})
        assert not hidden and not framed
        assert 'href="http://10.0.0.5:8000/remote#tab=cams"' in html and "“Studio”" in html and "First put this phone on" in html

    def test_without_an_address_or_a_name_it_still_says_what_to_do(self):
        assert "href" not in self.tab({"url": ""})[1] and "same Wi-Fi as the prompter" in self.tab({"url": ""})[1]
        assert "href" not in self.tab({"url": "javascript:alert(1)//remote"})[1]

    def test_the_prompter_is_not_asked_again_every_few_seconds(self):
        assert self.tab({"url": "http://10.0.0.5:8000/remote"}, "await camsCheck(); await camsCheck(); return looked.length;") == 1

    def test_a_local_page_is_never_told_this(self):
        for host in ("autocue.local", "10.42.0.1", "192.168.1.50"):
            said = run(f"answer = NOW; location = {{ protocol: 'http:', hostname: '{host}' }}; await camsCheck(); return [$('cam-why').hidden, $('cam-frame').src];")
            assert said == [True, f"http://{host}:8080/?view=remote"]


class TestTheAddress:
    @pytest.fixture
    def server(self, tmp_path, monkeypatch):
        from autocue import config
        from autocue import server as srv
        from autocue.remote_access import PinGate
        monkeypatch.setattr(config, "get_config_path", lambda: tmp_path / "autocue.yaml")
        made = srv.WebServer(port=8000, samples_dir=str(tmp_path / "samples"), takes_dir=str(tmp_path / "takes"))
        made.gate = PinGate(8001, "246810", b"k" * 32)
        return made

    def ask(self, port, host):
        from types import SimpleNamespace

        from yarl import URL
        transport = SimpleNamespace(get_extra_info=lambda what: ("127.0.0.1", port))
        return SimpleNamespace(transport=transport, url=URL(f"http://{host}/remote-address"))

    async def test_it_is_the_local_port_whichever_entrance_asks(self, server, monkeypatch):
        async def name():
            return "Studio"
        monkeypatch.setattr(server.wifi, "name", name)
        for request in (self.ask(8001, "prompter.example"), self.ask(8000, "10.0.0.5:8000")):
            said = json.loads((await server._handle_remote_address(request)).text)
            assert said["network"] == "Studio" and (not said["url"] or said["url"].endswith(":8000/remote"))

    async def test_with_no_way_out_it_is_still_the_address_it_has(self, server, monkeypatch):
        import socket

        from autocue import ftpin
        from autocue import server as srv

        def refuse(self, where):
            raise OSError("Network is unreachable")
        monkeypatch.setattr(srv, "addresses", lambda: ["10.42.0.1"])

        class Shut(socket.socket):
            connect = refuse
        monkeypatch.setattr(ftpin.socket, "socket", Shut)
        assert server._remote_url(self.ask(8000, "10.42.0.1:8000")) == "http://10.42.0.1:8000/remote"


class TestBesideTheScript:
    """29 Dec 2026, tried for real: the cameras could be seen beside the script and nothing done with them."""

    def test_multicam_is_told_that_it_is_beside_a_script(self):
        """It then has live switching and each camera's settings in reach there (multicam 0.50). On its own page it is told that too."""
        out = run("""const on = new Set(['cams-beside']); document.body.classList = { toggle(n, x) { if (x) on.add(n); else on.delete(n); }, contains: n => on.has(n) };
            answer = NOW; await camsCheck(); says({ type: 'multicam-pad', ready: true }); camsPlain(); camsPlain(); on.add('cams-open'); camsPlain();
            return posted.map(p => p[0]).filter(m => 'side' in m).map(m => m.side);""")
        assert out == [True, False]

    def test_room_is_made_for_a_cameras_settings(self):
        out = run("""const on = new Set(); document.body.classList = { toggle(n, x) { if (x) on.add(n); else on.delete(n); }, contains: n => on.has(n) };
            answer = NOW; await camsCheck(); says({ type: 'multicam-settings', on: true }); const a = on.has('cams-set');
            says({ type: 'multicam-settings', on: false }); return [a, on.has('cams-set')];""")
        assert out == [True, False]
