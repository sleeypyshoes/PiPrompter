"""
Tests for the PIN-protected entrance used over the internet (Tailscale
Funnel): requests through the public port need the PIN, the normal port
does not, and wrong PINs are limited.
"""

import socket

import aiohttp
import pytest
from aiohttp import web

from autocue.remote_access import COOKIE, PER_VISITOR, PinGate, load_key, make_gate


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
async def sites():
    """An app on a normal port and a public port, gated by PIN 246810."""
    clock = Clock()
    public, normal = free_port(), free_port()
    gate = PinGate(public, "246810", b"k" * 32, clock=clock)
    app = web.Application(middlewares=[gate.middleware])

    async def page(request):
        return web.Response(text="remote page")

    app.router.add_get("/remote", page)
    app.router.add_get("/wifi", page)
    app.router.add_get("/gg/{name:.*}", page)
    app.router.add_post("/gg/{name:.*}", page)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", normal).start()
    await web.TCPSite(runner, "127.0.0.1", public).start()
    async with aiohttp.ClientSession() as session:
        yield {"gate": gate, "clock": clock, "session": session,
               "public": f"http://127.0.0.1:{public}", "normal": f"http://127.0.0.1:{normal}"}
    await runner.cleanup()


class TestPinGate:
    async def test_normal_port_needs_no_pin(self, sites):
        """Home network, Tailscale and the kiosk use the normal port freely."""
        async with sites["session"].get(sites["normal"] + "/remote") as r:
            assert r.status == 200
            assert await r.text() == "remote page"

    async def test_public_port_asks_for_pin(self, sites):
        """Opening the remote through the public port leads to the PIN page."""
        async with sites["session"].get(sites["public"] + "/remote", allow_redirects=False) as r:
            assert r.status == 302
            assert r.headers["Location"] == "/pin"
        async with sites["session"].get(sites["public"] + "/pin") as r:
            assert r.status == 200
            assert 'name="pin"' in await r.text()

    async def test_api_without_pin_refused(self, sites):
        """Other paths (Wi-Fi settings, WebSocket) answer 401 without the PIN."""
        async with sites["session"].get(sites["public"] + "/wifi") as r:
            assert r.status == 401

    async def test_the_pin_page_can_load_its_look_and_nothing_else(self, sites):
        """The PIN page is drawn with the theme's own files. Nothing else opens without the PIN, however it is spelled."""
        from yarl import URL
        async with sites["session"].get(sites["public"] + "/pin") as r:
            page = await r.text()
        assert '<b>PiPrompter</b><span>by <i class="gg-wordmark"' in page and "http" not in page
        for name in ("gg-theme.css", "gg-inter-latin-400-normal.woff2", "gg-wordmark.svg"):
            async with sites["session"].get(sites["public"] + "/gg/" + name) as r:
                assert r.status == 200, name
        for path in ("/gg/", "/gg/gg-LICENSE-Inter.txt", "/gg/index.html", "/gg/x/gg-theme.css", "/gg/gg-theme.css/..%2f..%2fwifi",
                     "/gg/%2e%2e/wifi", "/gg/..%2fgg-theme.css", "/gg/gg-theme.css%00", "/gg/gg-theme.css?x=1", "/fonts/gg-theme.css", "/static/gg/gg-theme.css"):
            async with sites["session"].get(URL(sites["public"] + path, encoded=True), allow_redirects=False) as r:
                assert r.status == 401, path
        async with sites["session"].post(sites["public"] + "/gg/gg-theme.css") as r:
            assert r.status == 401

    async def test_right_pin_gives_cookie(self, sites):
        """The right PIN sets a secure session cookie that opens the remote."""
        async with sites["session"].post(sites["public"] + "/pin", data={"pin": "246810"},
                                         allow_redirects=False) as r:
            assert r.status == 302
            cookie = r.cookies[COOKIE]
            assert cookie["secure"] and cookie["httponly"]
        headers = {"Cookie": f"{COOKIE}={cookie.value}"}
        async with sites["session"].get(sites["public"] + "/wifi", headers=headers) as r:
            assert r.status == 200

    async def test_wrong_pin(self, sites):
        """A wrong PIN shows the page again with a message and no cookie."""
        async with sites["session"].post(sites["public"] + "/pin", data={"pin": "111111"}) as r:
            assert r.status == 403
            assert "Wrong PIN" in await r.text()
            assert COOKIE not in r.cookies

    async def test_forged_cookie_refused(self, sites):
        """A made-up cookie does not get in."""
        headers = {"Cookie": f"{COOKIE}=abc"}
        async with sites["session"].get(sites["public"] + "/wifi", headers=headers) as r:
            assert r.status == 401

    async def test_too_many_wrong_pins_locks(self, sites):
        """After 5 wrong PINs even the right one is refused for a while."""
        url = sites["public"] + "/pin"
        for _ in range(PER_VISITOR[0]):
            async with sites["session"].post(url, data={"pin": "000000"}) as r:
                assert r.status == 403
        async with sites["session"].post(url, data={"pin": "246810"}) as r:
            assert r.status == 429
        sites["clock"].now += PER_VISITOR[1] + 1
        async with sites["session"].post(url, data={"pin": "246810"},
                                         allow_redirects=False) as r:
            assert r.status == 302


class TestSetup:
    def test_off_by_default(self, tmp_path):
        """No port: no gate."""
        assert make_gate(None, tmp_path / "key") is None
        assert make_gate({"port": None, "pin": None}, tmp_path / "key") is None

    def test_port_without_pin_is_an_error(self, tmp_path):
        """A public port with no PIN would leave the remote open: refuse."""
        with pytest.raises(ValueError):
            make_gate({"port": 8001, "pin": None}, tmp_path / "key")

    def test_key_kept_between_runs(self, tmp_path):
        """The signing key is saved, so sessions survive a restart."""
        assert load_key(tmp_path / "key") == load_key(tmp_path / "key")

    def test_changing_pin_signs_out(self):
        """The cookie depends on the PIN."""
        assert PinGate(1, "123456", b"k" * 32).token != PinGate(1, "654321", b"k" * 32).token
