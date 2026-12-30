"""The Xbox controller read from Windows itself (winpad.py), so that it works while another window is in front (30 Dec)."""

import asyncio
import ctypes

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from autocue import winpad

from .test_controller_second_screen import END, START
from .test_remote_tabs import browser
from .test_text_fits import seen


class Controller:
    """XInput with one controller in its second place."""

    def __init__(self, buttons=0, left=0, sticks=(0, 0, 0, 0)):
        self.buttons, self.left, self.sticks, self.there, self.asked = buttons, left, sticks, True, []

    def __call__(self, place, state):
        self.asked.append(place)
        if place != 1 or not self.there:
            return 1167         # ERROR_DEVICE_NOT_CONNECTED
        s = state._obj
        s.buttons, s.left = self.buttons, self.left
        s.lx, s.ly, s.rx, s.ry = self.sticks
        return 0


class TestReadingIt:
    def test_the_shape_windows_fills_in(self):
        """XINPUT_STATE is 16 bytes, the buttons after the packet number."""
        assert ctypes.sizeof(winpad._State) == 16 and winpad._State.buttons.offset == 4 and winpad._State.lx.offset == 8

    @pytest.mark.parametrize("bit, button", [(0x1000, 0), (0x2000, 1), (0x4000, 2), (0x8000, 3), (0x100, 4), (0x200, 5), (0x20, 8), (0x10, 9),
                                             (0x40, 10), (0x80, 11), (0x1, 12), (0x2, 13), (0x4, 14), (0x8, 15)])
    def test_each_button_is_where_a_browser_has_it(self, bit, button):
        (pad,) = winpad.Pads(Controller(bit)).read()
        assert pad["index"] == 1 and [i for i, v in enumerate(pad["buttons"]) if v] == [button]

    def test_triggers_and_sticks(self):
        """A trigger from 0 to 1. A stick pushed up is -1, as in a browser."""
        (pad,) = winpad.Pads(Controller(left=255, sticks=(-32768, 32767, 0, -32768))).read()
        assert pad["buttons"][6] == 1 and pad["axes"] == [-1.0, -1.0, 0.0, 1.0]

    def test_empty_places_are_not_asked_each_time(self):
        """They are slow to answer."""
        c = Controller()
        pads = winpad.Pads(c)
        pads.read()
        pads.read()
        assert c.asked == [0, 1, 2, 3, 1]

    def test_elsewhere_there_is_none(self, monkeypatch):
        monkeypatch.setattr(winpad.sys, "platform", "linux")
        assert winpad.Pads().get is None and winpad.Pads().read() == []

    def test_one_that_cannot_be_asked_is_let_go(self):
        """The page then has the browser's, as before."""
        def broken(_place, _state):
            raise OSError("access violation")
        pads = winpad.Pads(broken)
        assert pads.read() == [] and pads.get is None and pads.read() == []

    @pytest.mark.skipif(winpad.sys.platform != "win32", reason="Windows itself is asked")
    def test_windows_itself_answers(self):
        """No controller on a machine that builds the program, but every place is asked without harm."""
        pads = winpad.Pads()
        assert pads.get is not None and pads.read() == [] and pads.get is not None and len(pads.empty) == 4


class TestItsSocket:
    async def test_a_press_a_release_and_unplugged(self):
        c = Controller()
        app = web.Application()
        app.router.add_get("/pad", lambda r: winpad.serve(r, ("127.0.0.1",), winpad.Pads(c)))
        async with TestClient(TestServer(app)) as client, client.ws_connect("/pad") as ws:
            async def told():
                return (await asyncio.wait_for(ws.receive_json(), 3))["pads"]
            assert not any((await told())[0]["buttons"])
            c.buttons = 0x1000
            assert (await told())[0]["buttons"][0] == 1
            c.there = False
            assert await told() == []

    async def test_not_from_elsewhere_and_not_without_xinput(self, monkeypatch):
        monkeypatch.setattr(winpad.sys, "platform", "linux")
        app = web.Application()
        app.router.add_get("/pad", lambda r: winpad.serve(r, ("127.0.0.1",)))
        app.router.add_get("/away", lambda r: winpad.serve(r, ("localhost",), winpad.Pads(Controller())))
        app.router.add_get("/off", lambda r: winpad.serve(r, ("127.0.0.1",), winpad.Pads(Controller()), on=False))
        async with TestClient(TestServer(app)) as client:
            assert (await client.get("/off")).status == 404         # the off switch
            assert (await client.get("/pad")).status == 404 and (await client.get("/away")).status == 403


@pytest.mark.skipif(not browser(), reason="no browser to look with")
class TestThePrompterUsesIt:
    async def test_with_nothing_from_the_browser(self, tmp_path, monkeypatch):
        """The browser says there is no controller, as it does behind another window. Out of full screen it isn't read."""
        c = Controller()
        monkeypatch.setattr(winpad.Pads, "_windows", staticmethod(lambda: c))
        monkeypatch.setenv("DISPLAY", ":99")
        does = """const real = navigator.getGamepads; out.push(winPadOn()); full = true; await wait(1500); out.push(winPadOn(), navigator.getGamepads().length);
          turn(); turn(); padNav.lastUse = 0; padNav.el = null; await fetch('/press'); await wait(300); turn(); out.push(!!padNav.lastUse, !!padNav.el);
          full = false; await wait(900); out.push(winPadOn(), winPad.ws === null);"""
        start = START.replace("navigator.getGamepads = () => [{", "const unused = () => [{")
        from autocue import server as srv
        made = srv.WebServer.__init__

        def init(self, *a, **k):
            made(self, *a, **k)

            async def press(_request):
                c.buttons = 0x2       # the D-pad, down
                return web.Response()
            self.app.router.add_get("/press", press)
        monkeypatch.setattr(srv.WebServer, "__init__", init)
        got = await seen(tmp_path, monkeypatch, "/", 1920, 1080, start + does + END,
                         "--user-agent=Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/140.0.0.0")
        assert got == [False, True, 1, True, True, False, True]

    async def test_a_press_is_never_two(self, tmp_path, monkeypatch):
        """Held while Windows' takes over from the browser's, and while it goes again (off, or unplugged): one press, and no more."""
        does = """let count = 0; out.push('start'); full = true;
          const real = padMenuButton; padMenuButton = i => { count++; };
          const windows = down => { winPad.pads = [{ index: 0, mapping: 'standard', axes: [0, 0, 0, 0], buttons: Array.from({ length: 16 }, (_, i) => ({ pressed: down && i === 9, value: 0 })) }]; winPad.at = performance.now(); };
          const stand = navigator.getGamepads; navigator.getGamepads = () => winPadOn() ? winPad.pads : stand();     // as the page has it, over the test's own
          turn(); held.add(9); turn(); turn(); out.push(count);
          windows(true); turn(); turn(); turn(); out.push(count);
          windows(false); turn(); turn(); out.push(count);
          windows(true); turn(); turn(); out.push(count);
          winPad.pads = []; turn(); turn(); turn(); out.push(count);
          held.clear(); turn(); held.add(9); turn(); turn(); out.push(count);"""
        monkeypatch.setenv("DISPLAY", ":99")
        got = await seen(tmp_path, monkeypatch, "/", 1920, 1080, START + does + END)
        assert got == ["start", 1, 1, 1, 2, 2, 3]
