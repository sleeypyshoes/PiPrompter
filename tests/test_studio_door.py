"""
GORILLAGEAR Studio as the one front door (25 Dec 2026): with it running, the code on the ready screen opens Studio and
each page has a Home button back to it. Without it, everything is as it was.
"""

import json
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from yarl import URL

from autocue import server as srv
from autocue import suite
from autocue.remote_access import PinGate


def ask(host="10.0.0.5:8000", remote="10.0.0.9", port=8000, method="GET", **query):
    return SimpleNamespace(transport=SimpleNamespace(get_extra_info=lambda what: ("127.0.0.1", port)), method=method,
                           url=URL(f"http://{host}/"), remote=remote, query=query)


@pytest.fixture
def server(tmp_path, monkeypatch):
    from autocue import config
    monkeypatch.setenv("GORILLAGEAR_STUDIO_DIR", str(tmp_path / "studio"))
    monkeypatch.setattr(config, "get_config_path", lambda: tmp_path / "autocue.yaml")
    made = srv.WebServer(port=8000, samples_dir=str(tmp_path / "samples"), takes_dir=str(tmp_path / "takes"))
    monkeypatch.setattr(made, "_remote_url", lambda request: "http://10.0.0.5:8000/remote")
    monkeypatch.setattr(srv.shutil, "which", lambda name: None)
    return made


@pytest.fixture
async def studio(tmp_path, monkeypatch):
    """Something that answers as Studio does, and what it is told to do."""
    monkeypatch.setenv("GORILLAGEAR_STUDIO_DIR", str(tmp_path / "studio"))
    found = SimpleNamespace(said={"id": "hub", "open": True}, screen=True, shown=0)

    async def ping(_request):
        return web.json_response(found.said)

    async def show(_request):
        found.shown += 1
        return web.json_response({}, status=200 if found.screen else 409)
    app = web.Application()
    app.router.add_get("/api/ping", ping)
    app.router.add_post("/api/window/show", show)
    async with TestServer(app, host="127.0.0.1") as running:
        found.port = running.port
        note = tmp_path / "studio" / "running" / "hub.json"
        note.parent.mkdir(parents=True)
        note.write_text(json.dumps({"port": running.port, "pid": 1}), encoding="utf-8")
        yield found


async def told(server, request):
    return json.loads((await server._handle_studio(request)).text)


class TestTheCode:
    async def test_it_opens_studio(self, server, studio, monkeypatch):
        """The address and the code are Studio's while it is running and open to other devices."""
        monkeypatch.setattr(srv, "qr_svg", lambda text, border: text)
        said = json.loads((await server._handle_remote_address(ask())).text)
        assert said["door"] == f"http://10.0.0.5:{studio.port}/" and said["url"].endswith("/remote")
        assert (await server._handle_remote_qr(ask())).text == said["door"]

    async def test_a_setting_still_opens_in_the_remote(self, server, studio, monkeypatch):
        """'On a phone' names one setting of the remote, which Studio can't open at."""
        monkeypatch.setattr(srv, "qr_svg", lambda text, border: text)
        assert (await server._handle_remote_qr(ask(to="dl-folder"))).text == "http://10.0.0.5:8000/remote#set=dl-folder"

    @pytest.mark.parametrize("why", ["not running", "not open", "too old to say", "another program"])
    async def test_it_never_leads_nowhere(self, server, studio, tmp_path, why):
        """Without a Studio a phone can reach, it is the remote's address, as before."""
        if why == "not running":
            (tmp_path / "studio" / "running" / "hub.json").write_text('{"port": 9, "pid": 1}', encoding="utf-8")
        else:
            studio.said = {"not open": {"id": "hub", "open": False}, "too old to say": {"id": "hub"}, "another program": {"id": "x", "open": True}}[why]
        assert json.loads((await server._handle_remote_address(ask())).text)["door"] == "http://10.0.0.5:8000/remote"

    async def test_the_internet_entrance_is_left_as_it_was(self, server, studio):
        """Port 8001 has a PIN of its own and reaches the prompter only."""
        server.gate = PinGate(8001, "246810", b"k" * 32)
        request = ask("prompter.example", port=8001)
        assert json.loads((await server._handle_remote_address(request)).text)["door"].endswith(":8000/remote")
        assert (await told(server, request))["port"] == 0


class TestTheHomeButton:
    async def test_from_another_device_it_goes_to_studios_address(self, server, studio):
        """A phone or a desktop is given the port. Studio's window on the machine itself isn't touched."""
        assert await told(server, ask(method="POST")) == {"port": studio.port, "shown": False} and not studio.shown

    async def test_no_button_where_studio_would_refuse(self, server, studio):
        """Not open to other devices: only the computer itself has a way back."""
        studio.said["open"] = False
        assert (await told(server, ask()))["port"] == 0
        assert (await told(server, ask("127.0.0.1:8000", "127.0.0.1")))["port"] == studio.port

    async def test_on_the_computer_itself_studios_window_comes_forward(self, server, studio):
        """Only when pressed; with no window to show (a Pi's own screen) the page goes there instead."""
        here = "127.0.0.1:8000", "127.0.0.1"
        assert (await told(server, ask(*here)))["shown"] is False and not studio.shown
        assert (await told(server, ask(*here, method="POST")))["shown"] is True and studio.shown == 1
        studio.screen = False
        assert await told(server, ask(*here, method="POST")) == {"port": studio.port, "shown": False}

    async def test_without_studio_there_is_none(self, server):
        """No note in the shared folder: nothing is asked."""
        assert await suite.studio() == {} and (await told(server, ask()))["port"] == 0
