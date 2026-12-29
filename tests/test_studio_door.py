"""
GORILLAGEAR Studio as the one front door (25 Dec 2026): with it running, the code on the ready screen opens Studio and
each page has a Home button back to it. Without it, everything is as it was.
"""

import asyncio
import json
from pathlib import Path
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


def studio_asks(method="POST", body=None):
    """What Studio asks, from this same computer."""
    made = ask(host="127.0.0.1:8000", remote="127.0.0.1", method=method)
    made.headers = {}

    async def sent():
        return body or {}
    made.json = sent
    return made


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

    async def test_no_button_where_studio_would_refuse(self, server, studio, monkeypatch):
        """Not open to other devices: only the computer itself has a way back."""
        monkeypatch.setattr(suite, "only_screen", lambda: False)
        studio.said["open"] = False
        assert (await told(server, ask()))["port"] == 0
        assert (await told(server, ask("127.0.0.1:8000", "127.0.0.1")))["port"] == studio.port

    async def test_on_the_computer_itself_studios_window_comes_forward(self, server, studio, monkeypatch):
        """Only when pressed; with no window to show (the app on a phone) the page goes there instead."""
        monkeypatch.setattr(suite, "only_screen", lambda: False)
        here = "127.0.0.1:8000", "127.0.0.1"
        assert (await told(server, ask(*here)))["shown"] is False and not studio.shown
        assert (await told(server, ask(*here, method="POST")))["shown"] is True and studio.shown == 1
        studio.screen = False
        assert await told(server, ask(*here, method="POST")) == {"port": studio.port, "shown": False}

    async def test_never_on_the_prompters_own_screen(self, server, studio, monkeypatch):
        """There a controller and the mirroring would stop, with no way back (Suhail, 29 Dec 2026). A phone still has the button."""
        monkeypatch.setattr(suite, "only_screen", lambda: True)
        for method in ("GET", "POST"):
            assert await told(server, ask("127.0.0.1:8000", "127.0.0.1", method=method)) == {"port": 0, "shown": False}
        assert not studio.shown and (await told(server, ask()))["port"] == studio.port

    @pytest.mark.parametrize("platform, env, only", [("linux", {}, True), ("linux", {"DISPLAY": ":0"}, False), ("linux", {"WAYLAND_DISPLAY": "wayland-0"}, False),
                                                     ("linux", {"GORILLAGEAR_OWN_CAMERA": "127.0.0.1:8090"}, False), ("win32", {}, False), ("darwin", {}, False)])
    def test_which_machine_has_only_that_screen(self, monkeypatch, platform, env, only):
        """A Pi without a desktop. Not a computer with one, and not a phone running the suite in its app."""
        monkeypatch.setattr(suite.sys, "platform", platform)
        for name in ("DISPLAY", "WAYLAND_DISPLAY", "GORILLAGEAR_OWN_CAMERA"):
            monkeypatch.delenv(name, raising=False)
        for name, value in env.items():
            monkeypatch.setenv(name, value)
        assert suite.only_screen() is only

    async def test_without_studio_there_is_none(self, server):
        """No note in the shared folder: nothing is asked."""
        assert await suite.studio() == {} and (await told(server, ask()))["port"] == 0


class TestInStudio:
    """The prompter as a section of Studio's own page, with no window of its own."""

    async def test_it_closes_for_studio_but_never_in_the_middle_of_something(self, server):
        """Studio closes it for an update: refused while reading, and while a recording is being sent."""
        closed = []
        server.quit = lambda: closed.append(1)
        server.is_prompting = True
        said = await server._handle_quit(studio_asks())
        assert said.status == 409 and json.loads(said.text)["busy"] == "prompting"
        server.is_prompting = False
        server.pipeline.jobs["20261226-1000"] = {"stamp": "20261226-1000", "stages": {"deliver": {"state": "running"}}}
        assert json.loads((await server._handle_quit(studio_asks("GET"))).text) == {"busy": "uploading"}
        assert (await server._handle_quit(studio_asks())).status == 409
        server.pipeline.jobs.clear()
        server.websockets.add(object())         # a phone is the remote: Studio's window closing doesn't close this
        assert json.loads((await server._handle_quit(studio_asks(body={"gently": True}))).text)["busy"] == "in use"
        assert (await server._handle_quit(studio_asks())).status == 200
        await asyncio.sleep(0.4)
        assert closed == [1]

    async def test_nobody_else_can_close_it(self, server):
        """Not another device, not a web page open on this computer, not a name pointed here."""
        server.quit = lambda: pytest.fail("closed")
        for made, headers in ((ask(remote="10.0.0.9", method="POST"), {}), (ask(host="127.0.0.1:8000", remote="127.0.0.1", method="POST"), {"Origin": "http://evil.example"}),
                              (ask(host="evil.example", remote="127.0.0.1", method="POST"), {})):
            made.headers = headers
            assert (await server._handle_quit(made)).status == 403
            assert (await server._handle_lend(made)).status == 403

    def test_both_pages_know_when_they_are_in_studio(self):
        """The script that says so comes before every other, and what Studio's own menu has is hidden."""
        from pathlib import Path
        static = Path(srv.__file__).parent / "static"
        for page, hidden in (("index.html", "#sb-to-remote"), ("remote.html", "#nav-cams")):
            text = (static / page).read_text(encoding="utf-8")
            assert text.index('src="/in-studio.js"') == text.index("<script") + len("<script ")
            assert any(".in-studio" in line and hidden in line and "display: none" in line for line in text.splitlines())

    def test_web_links_are_handed_to_studios_own_window(self):
        """Only once Studio has said so: in any browser's tab a link opens as usual. Studio's windows.test.mjs presses them."""
        from pathlib import Path
        text = (Path(srv.__file__).parent / "static" / "in-studio.js").read_text(encoding="utf-8")
        assert "let links = false;" in text and "links = e.data.links === true" in text
        assert '"studio-link"' in text and "if (!links || " in text

    def test_studio_may_start_it_with_no_window(self):
        """The manifest says so: Studio's page shows only an app that does."""
        from pathlib import Path
        root = Path(__file__).parent.parent
        assert json.loads((root / "suite-app.json").read_text(encoding="utf-8"))["window"]["none"] is True


class TestSettingsAreShownWhole:
    """In Studio's Settings, this page's own are in a frame exactly as tall as they are."""

    PAGE = (Path(__file__).parent.parent / "src" / "autocue" / "static" / "remote.html").read_text(encoding="utf-8")

    def test_every_section_is_open_from_the_start(self):
        """Opened when an entry is shown, Chrome could leave a section's height at nothing, and Studio then cut the page short."""
        assert "(window.ONLY_SETTINGS || shut[name] ? ' open' : '')" in self.PAGE
        assert ".set-sec:not(.open) > .sec-head').forEach" not in self.PAGE

    def test_the_page_has_no_scrollbar_of_its_own(self):
        """On Windows one takes width away, inside a page that scrolls already."""
        assert "html.only-settings { overflow: hidden auto; scrollbar-width: none; }" in self.PAGE


class TestLendingTheMicrophone:
    """Studio's interview on this machine's screen needs the microphone, which opens for one program only."""

    @pytest.fixture(autouse=True)
    def held(self, server, monkeypatch):
        """Voice control has it all day, and main.py shuts it as soon as nothing wants it."""
        monkeypatch.setattr(server.spoken, "wants_mic", lambda: True)
        server.audio_idle = lambda: not server.meter_wanted()

    async def test_lent_and_given_back(self, server):
        """Free by the time it answers, and the prompter's again at 0."""
        assert server.meter_wanted()
        assert json.loads((await server._handle_lend(studio_asks(body={"seconds": 20}))).text) == {"free": True}
        server._keep_mic_open()     # a meter being watched doesn't take it either
        assert not server.meter_wanted()
        assert json.loads((await server._handle_lend(studio_asks(body={"seconds": 0}))).text) == {"free": False}
        assert server.meter_wanted()

    async def test_it_comes_back_by_itself(self, server):
        """Studio may stop without saying so."""
        await server._handle_lend(studio_asks(body={"seconds": 0.05}))
        assert not server.meter_wanted()
        await asyncio.sleep(0.08)
        assert server.meter_wanted()

    async def test_never_in_a_read(self, server):
        """The read keeps it."""
        server.is_prompting = True
        assert (await server._handle_lend(studio_asks(body={"seconds": 20}))).status == 409
        assert server.meter_wanted()

    @pytest.mark.parametrize("seconds", [None, True, "5", -1, 61])
    async def test_a_time_that_makes_no_sense(self, server, seconds):
        """Refused, and nothing changes."""
        assert (await server._handle_lend(studio_asks(body={"seconds": seconds}))).status == 400
        assert server.meter_wanted()
