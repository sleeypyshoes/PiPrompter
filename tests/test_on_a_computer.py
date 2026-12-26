"""
PiPrompter on the Windows PC or Mac the edit is made on. "When you run everything on Windows, it still has the send to
computer function and all that stuff" (26 Dec 2026): what only a Pi can do is not offered there, and stays on a Pi.
"""

import re

import aiohttp
import pytest
from aiohttp import web

from autocue import server as server_mod
from autocue import storage, suite
from tests.test_menu_pages import between, page
from tests.test_remote_tabs import PAGE as REMOTE
from tests.test_remote_tabs import SETTINGS, browser, look

KINDS = [("pi", False), ("linux", False), ("windows", True), ("mac", True)]
NOT_THERE = {"USB Webcam", "Card reader", "Send to computer", "Battery", "Wi-Fi"}


@pytest.fixture
async def on(tmp_path, monkeypatch):
    """The real server on the kind of machine asked for: its address, and itself."""
    runners = []
    monkeypatch.setattr(server_mod, "load_config", lambda: {})
    monkeypatch.setattr(server_mod, "save_config", lambda config: True)
    monkeypatch.chdir(tmp_path)

    async def start(kind):
        monkeypatch.setattr(suite, "machine_kind", lambda: kind)
        server = server_mod.WebServer(takes_dir=str(tmp_path / "takes"), samples_dir=str(tmp_path / "samples"),
                                      scripts_folder=str(tmp_path / "scripts"))
        runner = web.AppRunner(server.app)
        await runner.setup()
        runners.append(runner)
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        return f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}", server
    yield start
    for runner in runners:
        await runner.cleanup()


class TestWhatThePagesAreTold:
    @pytest.mark.parametrize("kind, computer", KINDS)
    async def test_both_pages_know_whether_they_run_on_a_computer(self, on, kind, computer):
        """Said in the page itself, so nothing shows for a moment and then goes."""
        base, _server = await on(kind)
        async with aiohttp.ClientSession() as session:
            for path in ("/", "/remote"):
                async with session.get(base + path) as r:
                    assert ('<html data-on="computer" lang="en"' in await r.text()) is computer, path

    @pytest.mark.parametrize("kind, computer", KINDS)
    def test_where_sessions_are_kept_is_not_called_the_pis_card(self, monkeypatch, kind, computer):
        monkeypatch.setattr(suite, "machine_kind", lambda: kind)
        assert storage.own_card() == ("The computer's own drive" if computer else "The Pi's own card")


class TestSendingToAComputer:
    async def offered(self, base):
        async with aiohttp.ClientSession() as session, session.get(base + "/handover/settings") as r:
            return (await r.json())["offer"]

    @pytest.mark.parametrize("kind, computer", KINDS)
    async def test_it_is_offered_on_a_pi_and_not_on_a_computer(self, on, kind, computer):
        base, _server = await on(kind)
        assert await self.offered(base) is not computer

    async def test_another_computer_that_asks_brings_it_back(self, on):
        """Sending from one computer to another still works: it shows once there is somewhere to send to."""
        base, server = await on("windows")
        server.computers = {"THIS-PC": {"name": "THIS-PC", "fetched": {}, "busy": 0.0, "seen": 1.0, "address": "127.0.0.1"}}
        assert await self.offered(base) is False                # itself is nowhere to send to
        server.computers["EDIT-PC"] = {"name": "EDIT-PC", "fetched": {}, "busy": 0.0, "seen": 2.0, "address": "192.168.1.30"}
        assert await self.offered(base) is True

    async def test_it_shows_even_if_it_was_turned_off(self, on):
        """A computer that asks is told no, and the setting to change is there to be found."""
        base, server = await on("mac")
        server._handover = {"on": False, "to": "", "clips": True, "proxies": True}
        async with aiohttp.ClientSession() as session, session.get(base + "/handover?name=EDIT-MAC") as r:
            assert (await r.json())["off"] is True
        server.computers["EDIT-MAC"]["address"] = "192.168.1.31"
        assert await self.offered(base) is True

    async def test_one_chosen_before_keeps_it(self, on):
        base, server = await on("windows")
        server._handover = {"on": True, "to": "EDIT-PC", "clips": True, "proxies": True}
        assert await self.offered(base) is True


class TestThePromptersMenu:
    def test_the_computers_parts_show_only_when_offered(self):
        html = page()
        assert "if (h && h.offer) {" in between(html, "            delivery(d) {", "            cleaning(d) {")
        assert "pcShown: !!h && h.offer" in html and 'document.getElementById("sb-ft-r-pc").hidden = !n.pcShown;' in html

    def test_wifi_and_power_are_the_pis(self):
        html = page()
        assert '<button type="button" class="pi-only" data-menu="network">Network</button>' in html
        assert re.search(r'<div class="settings-section pi-only" data-group="system">\s*<div class="settings-title">Power</div>', html)


@pytest.mark.skipif(not browser(), reason="no browser to open the remote in")
class TestTheRemoteInABrowser:
    async def test_the_pis_own_sections_are_gone_and_the_rest_are_all_there(self):
        seen = await look(400, 860, html=REMOTE.replace("<html ", '<html data-on="computer" ', 1))
        assert {name: secs for name, _loose, secs in seen["settings"]} == {
            name: [s for s in secs if s not in NOT_THERE] for name, secs in SETTINGS.items()}
