"""
The ready screen's Footage pane can turn uploads to Google Drive off and on,
without going into the settings. Off keeps every Drive setting as it was,
so on again picks up where it left off.
"""

from pathlib import Path

import aiohttp
import pytest
from aiohttp import web

import autocue.server as server_mod
from autocue.server import WebServer

PAGE = Path(__file__).parent.parent / "src" / "autocue" / "static" / "index.html"


def page() -> str:
    return PAGE.read_text(encoding="utf-8")


def between(text: str, start: str, end: str) -> str:
    at = text.index(start)
    return text[at:text.index(end, at + len(start))]


class TestTheDriveButtonOnTheReadyScreen:
    def test_the_footage_pane_has_the_button(self):
        pane = between(page(), '<div id="sb-footage" hidden>', '<div id="sb-scripts" hidden>')
        assert 'id="sb-ft-drive" onclick="footageDo(\'drive\')"' in pane

    def test_it_says_whether_uploads_are_on(self):
        render = between(page(), "function renderFootage()", "async function footageDo(")
        assert 'btn("sb-ft-drive", "Upload to Google Drive: " + (n.drive ? "On" : "Off"), n.driveShown);' in render

    def test_it_is_shown_once_drive_is_set_up_or_chosen(self):
        """Not before a sign-in: turning on a Drive nobody has signed in to would only fail."""
        now = between(page(), "function footageNow()", "function renderFootage()")
        assert "driveShown: !!v && (v.destination === \"drive\" || !!v.signedIn)" in now

    def test_pressing_it_switches_where_recordings_go(self):
        act = between(page(), "async function footageDo(", "function standbyFootage(")
        assert 'else if (what === "drive") await mxPost("delivery", "/delivery", { destination: n.drive ? "none" : "drive" });' in act
        assert 'await mxLoad("delivery");' in act

    def test_send_is_not_offered_while_uploads_are_off(self):
        render = between(page(), "function renderFootage()", "async function footageDo(")
        assert 'idle(n.deliver) && n.drive === true, waits(n.deliver));' in render

    def test_the_ready_screen_keeps_it_fresh(self):
        load = between(page(), "async function footageLoad()", "setInterval(footageLoad, 3000);")
        assert 'await mxLoad("delivery");' in load


@pytest.fixture
async def site(tmp_path, monkeypatch):
    """The real server with a settings file kept in memory."""
    kept: dict = {"delivery": {"destination": "drive", "folder": "Clients/Acme", "auto": True, "emails": ["a@b.co"]}}
    monkeypatch.setattr(server_mod, "load_config", lambda: {k: dict(v) for k, v in kept.items()})

    def save(config):
        kept.clear()
        kept.update(config)
        return True

    monkeypatch.setattr(server_mod, "save_config", save)
    monkeypatch.chdir(tmp_path)
    server = WebServer(takes_dir=str(tmp_path / "takes"), samples_dir=str(tmp_path / "samples"),
                       scripts_folder=str(tmp_path / "scripts"))
    server.delivery.configure(kept["delivery"])
    runner = web.AppRunner(server.app)
    await runner.setup()
    listener = web.TCPSite(runner, "127.0.0.1", 0)
    await listener.start()
    port = listener._server.sockets[0].getsockname()[1]
    async with aiohttp.ClientSession() as session:
        yield server, f"http://127.0.0.1:{port}", session, kept
    await runner.cleanup()


class TestOffAndOnAgain:
    async def test_off_stops_sending_and_on_picks_up_the_same_settings(self, site):
        server, url, session, kept = site
        assert "deliver" in server.pipeline.auto
        async with session.post(url + "/delivery", json={"destination": "none"}) as r:
            assert r.status == 200
            assert (await r.json())["destination"] == "none"
        assert "deliver" not in server.pipeline.auto
        assert kept["delivery"]["folder"] == "Clients/Acme"
        async with session.post(url + "/delivery", json={"destination": "drive"}) as r:
            state = await r.json()
        assert state["destination"] == "drive" and state["folder"] == "Clients/Acme"
        assert state["emails"] == ["a@b.co"] and state["auto"] is True
        assert "deliver" in server.pipeline.auto
