"""
A page on another site, open in a browser on the same network, must not be
able to post to the prompter or open its socket. Requests with no Origin
(curl, the computer's Autocue Edit window) go through as before.
"""

import aiohttp
import pytest
from aiohttp import web

import autocue.server as server_mod
from autocue.server import WebServer


@pytest.fixture
async def site(tmp_path, monkeypatch):
    """The real server, routes and all, on a real port."""
    monkeypatch.setattr(server_mod, "load_config", lambda: {})
    monkeypatch.setattr(server_mod, "save_config", lambda config: True)
    monkeypatch.chdir(tmp_path)
    server = WebServer(takes_dir=str(tmp_path / "takes"), samples_dir=str(tmp_path / "samples"),
                       scripts_folder=str(tmp_path / "scripts"))
    runner = web.AppRunner(server.app)
    await runner.setup()
    listener = web.TCPSite(runner, "127.0.0.1", 0)
    await listener.start()
    port = listener._server.sockets[0].getsockname()[1]
    async with aiohttp.ClientSession() as session:
        yield server, f"http://127.0.0.1:{port}", session
    await runner.cleanup()


class TestPostsFromOtherSites:
    async def test_a_post_from_another_site_is_refused(self, site):
        """This was accepted: a text/plain post needs no permission from the browser."""
        server, base, session = site
        before = server.script_text
        async with session.post(base + "/script", data='{"text": "Taken over"}', headers={
                "Origin": "http://evil.example", "Content-Type": "text/plain"}) as r:
            assert r.status == 403 and "another site" in (await r.json())["error"]
        assert server.script_text == before

    async def test_the_prompters_own_pages_post_as_before(self, site):
        server, base, session = site
        async with session.post(base + "/script", data='{"text": "Our own script"}', headers={
                "Origin": base, "Content-Type": "text/plain"}) as r:
            assert r.status == 200
        assert "Our own script" in server.script_text

    async def test_no_origin_at_all_is_let_through(self, site):
        """curl, the Autocue Edit window and the camera send none."""
        server, base, session = site
        async with session.post(base + "/script", data='{"text": "From the computer"}',
                                headers={"Content-Type": "text/plain"}) as r:
            assert r.status == 200
        assert "From the computer" in server.script_text

    async def test_the_socket_cannot_be_opened_from_another_site(self, site):
        server, base, session = site
        with pytest.raises(aiohttp.WSServerHandshakeError) as refused:
            await session.ws_connect(base + "/ws", origin="http://evil.example")
        assert refused.value.status == 403 and not server.websockets
        ws = await session.ws_connect(base + "/ws", origin=base)
        assert (await ws.receive_json())["type"] == "recorder_state"
        await ws.close()

    async def test_reading_is_not_refused(self, site):
        """Only what changes something: a picture or a page fetched from elsewhere does no harm."""
        server, base, session = site
        async with session.get(base + "/remote", headers={"Origin": "http://evil.example"}) as r:
            assert r.status == 200

    async def test_an_origin_that_is_no_site_is_refused(self, site):
        """A sandboxed page says "null"."""
        server, base, session = site
        async with session.post(base + "/script", data="x", headers={"Origin": "null"}) as r:
            assert r.status == 403

    async def test_behind_the_internet_entrance_the_public_name_counts(self, site):
        """Funnel passes the request on to this machine: the name the visitor asked for is the one compared."""
        server, base, session = site
        said = {"data": '{"text": "Through the entrance"}', "headers": {
            "Origin": "https://prompter.example.ts.net", "X-Forwarded-Host": "prompter.example.ts.net", "Content-Type": "text/plain"}}
        async with session.post(base + "/script", **said) as r:
            assert r.status == 401      # the right site, but passed on from elsewhere: not this machine's own screen
        server.camera_access.on = False
        async with session.post(base + "/script", **said) as r:
            assert r.status == 200


class TestComparingSites:
    def test_the_port_a_scheme_implies_makes_no_difference(self):
        assert server_mod._site("Prompter.Local:80", "http") == "prompter.local"
        assert server_mod._site("prompter.local:443", "https") == "prompter.local"
        assert server_mod._site("prompter.local:8000", "http") == "prompter.local:8000"
        assert server_mod._site("prompter.local:443", "http") == "prompter.local:443"
