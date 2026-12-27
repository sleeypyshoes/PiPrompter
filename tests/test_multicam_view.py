"""The multicam viewer shown on the prompter's screen (HANDOVER-multicam.md, 2026-12-21).

The engine is a program of its own; the prompter asks it how it stands (``multicam_link``,
``GET /multicam``) and shows its page full screen (``camsShow`` in index.html), opened from the
ready screen's Camera row and the menu, closed with B, View or the Prompter button.
"""

from pathlib import Path

import pytest
from aiohttp import web

from autocue import multicam_link

STATIC = Path(__file__).parents[1] / "src" / "autocue" / "static"
SRC = Path(__file__).parents[1] / "src" / "autocue"


def page() -> str:
    return (STATIC / "index.html").read_text(encoding="utf-8")


def between(text: str, start: str, end: str) -> str:
    i = text.index(start)
    return text[i:text.index(end, i)]


class TestWhereTheEngineIs:
    def test_the_default_is_port_8080_on_this_machine(self):
        """No multicam section in the settings file: the engine on this Pi."""
        assert multicam_link.url_of(None) == "http://127.0.0.1:8080"
        assert multicam_link.url_of({}) == "http://127.0.0.1:8080"

    def test_a_url_in_the_settings_is_used_without_its_last_slash(self):
        assert multicam_link.url_of({"url": "http://10.43.0.1:9090/"}) == "http://10.43.0.1:9090"

    def test_anything_but_a_web_address_falls_back(self):
        assert multicam_link.url_of({"url": "file:///etc/passwd"}) == "http://127.0.0.1:8080"

    def test_the_port_for_the_page(self):
        assert multicam_link.port_of("http://127.0.0.1:8080") == 8080
        assert multicam_link.port_of("http://cams.local") == 80


class TestACamera:
    def test_what_a_screen_needs_from_the_engines_state(self):
        cam = {"id": "relay1", "name": "A7 III", "state": {
            "connected": True, "recording": False, "battery": 62, "storage": {"minutes": 48},
            "battery_time": {"minutes": 95, "state": "native"}}}
        assert multicam_link.camera_of(cam) == {
            "id": "relay1", "name": "A7 III", "connected": True, "recording": False,
            "battery": 62, "batteryMinutes": 95, "cardMinutes": 48, "error": "", "rotation": 0, "enabled": True, "driver": ""}
        assert multicam_link.camera_of({**cam, "enabled": False})["enabled"] is False

    def test_a_camera_with_little_to_say(self):
        out = multicam_link.camera_of({"id": "sim0"})
        assert out["name"] == "sim0" and out["connected"] is False and out["cardMinutes"] is None


async def engine(handlers: dict) -> tuple[web.AppRunner, str]:
    """A stand-in for the multicam engine on a free port of this machine."""
    app = web.Application()
    for path, reply in handlers.items():
        async def handler(_request, reply=reply):
            return web.json_response(reply)
        app.router.add_get(path, handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    return runner, f"http://127.0.0.1:{port}"


class TestAskingTheEngine:
    @pytest.mark.asyncio
    async def test_running_with_its_cameras(self):
        runner, url = await engine({
            "/api/ping": {"app": "multicam-viewer", "version": "0.9.7"},
            "/api/state": {"cameras": [{"id": "relay1", "name": "A7 III", "state": {"connected": True}},
                                       {"id": "nano", "name": "Osmo Nano", "state": {"connected": False}}]}})
        try:
            out = await multicam_link.status(url)
        finally:
            await runner.cleanup()
        assert out["up"] is True and out["version"] == "0.9.7" and out["problem"] == ""
        assert [(c["name"], c["connected"]) for c in out["cameras"]] == [("A7 III", True), ("Osmo Nano", False)]

    @pytest.mark.asyncio
    async def test_not_running_says_so_and_does_not_raise(self):
        runner, url = await engine({})
        await runner.cleanup()                       # nothing listens there now
        out = await multicam_link.status(url, timeout=1.0)
        assert out["up"] is False and out["problem"] == "The multicam engine isn't running"

    @pytest.mark.asyncio
    async def test_something_else_on_the_port(self):
        runner, url = await engine({"/api/ping": {"app": "something-else"}})
        try:
            out = await multicam_link.status(url)
        finally:
            await runner.cleanup()
        assert out["up"] is False and "not the multicam engine" in out["problem"]


class TestTheServer:
    def test_the_route(self):
        code = (SRC / "server.py").read_text(encoding="utf-8")
        assert "self.app.router.add_get('/multicam', self._handle_multicam)" in code
        assert 'self.multicam_url = multicam_link.url_of(load_config().get("multicam"))' in code
        assert "multicam_link.status(self.multicam_url)" in code


class TestThePage:
    def test_the_view_holds_the_engines_page_full_screen(self):
        html = page()
        view = between(html, '<div id="cams-view" hidden>', '<div id="osk" hidden>')
        # The two halves of the system, one switch (21 Dec): Prompter and Multicam
        assert 'id="cams-back" onclick="camsShow(false)">Prompter</button>' in view
        assert 'id="cams-side-multicam" onclick="camsShow(true)">Multicam</button>' in view
        assert '<iframe id="cams-frame"' in view and 'id="cams-down"' in view
        assert "#cams-view { position: fixed; inset: 0; z-index: 9000;" in html

    def test_it_opens_from_the_camera_row_and_the_menu(self):
        html = page()
        assert 'id="sb-side-multicam" onclick="camsShow(true)">Multicam</button>' in html
        assert "mxBtn('cams-open', 'Show the cameras')" in html
        assert "'cams-open': () => { if (prompterActive()) { toast('Stop the read first', 'warning'); return; } menuBack(); camsShow(true); }," in html

    def test_it_points_at_the_engine_where_the_setting_says(self):
        show = between(page(), "async function camsShow(open) {", "function standbyCheck(open) {")
        assert "fetch('/multicam', { cache: 'no-store' })" in show
        assert "frame.src = `${engineBase(st)}/?view=glass`;" in show

    def test_an_engine_on_this_machine_is_reached_where_the_page_came_from(self):
        base = between(page(), "function engineBase(st) {", "async function peekNext() {")
        assert "['127.0.0.1', 'localhost', '[::1]', '::1'].includes(u.hostname)" in base
        assert "`${location.protocol}//${location.hostname}:${st.port}`" in base
        assert "`${u.protocol}//${u.host}`" in base

    def test_the_peek_uses_the_same_address(self):
        peek = between(page(), "async function peekNext() {", "function peekOff() {")
        assert "peek.base = engineBase(st);" in peek
        assert "const src = `${peek.base}/stream/" in peek
        assert "location.hostname" not in peek

    def test_closing_empties_the_frame_so_nothing_draws_behind_the_prompter(self):
        show = between(page(), "async function camsShow(open) {", "function standbyCheck(open) {")
        assert "frame.removeAttribute('src');" in show

    def test_an_engine_that_is_not_running_is_said_plainly(self):
        show = between(page(), "async function camsShow(open) {", "function standbyCheck(open) {")
        assert "down.textContent = (st && st.problem) || \"The multicam engine isn't running\";" in show

    def test_b_and_view_come_back_and_a_read_closes_it(self):
        html = page()
        assert "if (i === 8) { camsShow(false); return; }" in html and "if (i === 1) { if (!offKeep() && !toastClose()) camsShow(false); return; }" in html
        assert "if (cams.open) return document.getElementById('cams-bar');" in html
        assert "if (data.prompting) camsShow(false);" in html
        assert "if (prompterActive()) { toast('Stop the read first', 'warning'); return; }" in html

    def test_mirrored_like_the_text_unless_chosen_otherwise(self):
        html = page()
        apply = between(html, "function camsMirrorApply() {", "function camsMirrorNext() {")
        assert "const h = m === 'on' || (m === 'text' && !!s.mirrorHorizontal), v = m === 'text' && !!s.mirrorVertical;" in apply
        assert "const CAMS_MIRROR = ['text', 'on', 'off'];" in html
        assert "#cams-frame.mh { transform: scaleX(-1); }" in html


class TestTheControllerInsideMulticam:
    """multicam's pad.js (branch prompter-controller) draws its own highlight; the prompter sends it the moves."""

    def test_moves_go_in_as_messages_to_the_frame_only(self):
        html = page()
        assert "w.postMessage({ type: 'multicam-pad', action, amount }, '*');" in html
        assert "if (!cams.open || e.source !== camsFrame().contentWindow || !d) return;" in html
        assert "if (d.type !== 'multicam-pad') return;" in html

    def test_buttons_inside_the_frame(self):
        html = page()
        assert "const CAMS_PAD = { 0: 'a', 1: 'b', 2: 'x', 3: 'y', 4: 'lb', 5: 'rb', 6: 'lt', 7: 'rt', 9: 'menu', 10: 'ls', 11: 'rs' };" in html
        assert "if (cams.inFrame) { if (CAMS_PAD[i]) camsPad(CAMS_PAD[i]); return; }" in html

    def test_directions_and_the_right_stick_go_in_while_inside(self):
        html = page()
        assert "if (scope && scope.id === 'cams-bar' && (cams.inFrame || (dir === 'down' && cams.ready))) {" in html
        assert "if (cams.inFrame) { if (Math.abs(scrollY) > 0.2) camsPad('scroll', scrollY * 18); }" in html

    def test_ready_goes_in_up_at_the_top_reaches_the_bar_and_b_with_nothing_open_comes_back(self):
        html = page()
        listener = between(html, "window.addEventListener('message', e => {", "async function camsShow(open) {")
        assert "camsEnter();" in listener
        assert "else if (d.edge === 'up') camsLeave();" in listener
        assert "else if (d.back || d.action === 'toast-close') { if (!offKeep() && !toastClose()) camsShow(false); }" in listener

    def test_an_older_multicam_is_said_plainly(self):
        assert "this multicam can't take the controller yet" in page()


class TestFreestyleOnTheScreens:
    """The shoot's controls: the camera view on the prompter, and the producer's panel on the remote."""

    def test_the_camera_view_has_record_mark_and_captions(self):
        view = between(page(), '<div id="cams-view" hidden>', '<div id="osk" hidden>')
        for part in ('id="cams-rec" onclick="freeToggle()"', 'id="cams-mark" onclick="freeMark()"',
                     'id="cams-cc" onclick="freeCaptions()"', '<div id="cams-captions"'):
            assert part in view

    def test_a_shoot_opens_the_camera_view_not_the_reading_view(self):
        html = page()
        assert "if (data.freestyle) {" in html and "if (data.prompting) camsShow(true);" in html

    def test_the_controller_in_the_camera_view(self):
        """Menu records or stops, X marks, the right stick pressed shows or hides the captions."""
        html = page()
        assert "if (i === 9) { freeToggle(); return; }" in html
        assert "if (i === 2 && free.on) { freeMark(); return; }" in html
        assert "if (i === 11) { freeCaptions(); return; }" in html

    def test_multicam_has_its_own_button_and_key(self):
        """The left stick pressed (or M) goes to multicam and back, from anywhere but a read."""
        html = page()
        assert "10: 'multicam', 11: 'peek'" in html
        assert "multicam: ['m']" in html
        assert "const PAD_ADDED = { 2: { 11: 'peek' }, 3: { 10: 'multicam' } };" in html
        assert "controls.pad[i] === 'multicam') { camsShow(!cams.open); return; }" in html

    def test_the_remote_can_run_a_shoot_and_mark_from_the_captions(self):
        remote = (STATIC / "remote.html").read_text(encoding="utf-8")
        assert 'id="free-btn"' in remote and 'id="free-mark"' in remote and 'id="free-captions"' in remote
        assert "send({ type: 'freestyle_mark', at: Number(ph.dataset.end) });" in remote

