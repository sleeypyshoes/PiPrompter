"""
Phones and computers let in to the cameras by a person, instead of with multicam's PIN (23 Dec 2026: "I
wouldn't want to always have a screen on the Pi"). Against a stand-in that follows multicam's docs/prompter.md.
"""

import asyncio
import json
import re
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import aiohttp
import pytest
from aiohttp import web

import autocue.camera_access as access_mod
import autocue.server as server_mod
from autocue.camera_access import COOKIE, OLD_COOKIE, CameraAccess, clean_name, hash_of
from autocue.remote_access import PinGate
from autocue.server import WebServer

STATIC = Path(__file__).parents[1] / "src" / "autocue" / "static"
GLASS, REMOTE = ((STATIC / n).read_text(encoding="utf-8") for n in ("index.html", "remote.html"))
NODE = shutil.which("node")
KEY = "ab" * 32
PIN = "4711"


class Multicam:
    """What multicam promises, and what it was asked."""

    def __init__(self):
        self.grants, self.removed, self.codes, self.logins, self.deleted, self.status = [], set(), 0, 0, [], 200
        self.on = True

    async def grant(self, request):
        assert not {"X-Forwarded-For", "X-Real-IP", "Forwarded", "X-Forwarded-Host"} & set(request.headers)
        if self.status != 200:
            return web.json_response({"ok": False}, status=self.status)
        if not self.on:
            return web.json_response({"ok": False}, status=409)
        if request.headers.get("X-Multicam-Host-Key") != KEY:
            return web.json_response({"ok": False, "error": "Wrong key"}, status=403)
        d = await request.json()
        self.grants.append(d)
        assert re.fullmatch(r"[A-Za-z0-9_.:-]{1,64}", d["device_id"]) and d["device_name"] and d["via"] in ("wifi", "internet", "kiosk")
        if d["via"] == "internet" and d.get("internet_auth") is not True:
            return web.json_response({"ok": False}, status=403)
        if d["device_id"] in self.removed and d.get("approved_again") is not True:
            return web.json_response({"ok": False, "removed": True}, status=403)
        self.removed.discard(d["device_id"])
        self.codes += 1
        return web.json_response({"ok": True, "code": f"code-{self.codes}", "expires_in": 60})

    async def login(self, request):
        self.logins += 1
        good = self.on and (await request.json())["pin"] == PIN
        return web.json_response({"ok": good, **({} if good else {"error": "That PIN isn't right"})}, status=200 if good else 403)

    async def lan(self, request):
        return web.json_response({"ok": True, "enabled": self.on, "pin": PIN if self.on else None})

    async def delete(self, request):
        self.deleted.append(request.match_info["id"])
        self.removed.add(request.match_info["id"])
        return web.json_response({"ok": True})


@pytest.fixture
async def rig(tmp_path, monkeypatch):
    """The real server on two ports, the internet entrance being the second; `other` is a device that isn't its own screen."""
    monkeypatch.setattr(server_mod, "load_config", lambda: {})
    monkeypatch.setattr(server_mod, "save_config", lambda config: True)
    monkeypatch.setattr(access_mod.Path, "home", lambda: tmp_path)
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".config/multicam").mkdir(parents=True)
    (tmp_path / ".config/multicam/host.key").write_text(KEY + "\n")
    multicam, app = Multicam(), web.Application()
    app.router.add_post("/api/auth/grant", multicam.grant)
    app.router.add_post("/api/login", multicam.login)
    app.router.add_get("/api/lan", multicam.lan)
    app.router.add_delete("/api/lan/devices/{id}", multicam.delete)
    server = WebServer(takes_dir=str(tmp_path / "takes"), samples_dir=str(tmp_path / "samples"), scripts_folder=str(tmp_path / "scripts"))
    server.gate = PinGate(0, "246810", b"k" * 32)
    server.app.middlewares.append(server.gate.middleware)
    runners, ports = [], []
    for a, n in ((app, 1), (server.app, 2)):
        runner = web.AppRunner(a)
        await runner.setup()
        runners.append(runner)
        for _ in range(n):
            site = web.TCPSite(runner, "127.0.0.1", 0)
            await site.start()
            ports.append(site._server.sockets[0].getsockname()[1])
    server.multicam_url = f"http://127.0.0.1:{ports[0]}"
    server.gate.port = ports[2]
    sessions = []

    class Device:
        """A browser. Not `own`: it came by the prompter's name on the network, so it isn't its own screen."""

        def __init__(self, own=False, port=ports[1], cookies=None):
            self.base, self.own, self.host = f"http://127.0.0.1:{port}", own, f"127.0.0.1:{port}" if own else f"prompter.test:{port}"
            self.http = aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar())
            self.cookies = dict(cookies or {})
            sessions.append(self.http)

        @property
        def headers(self):
            return {"Host": self.host, "Origin": f"http://{self.host}", "Cookie": "; ".join(f"{k}={v}" for k, v in self.cookies.items())}

        async def open(self):
            async with self.http.get(self.base + "/remote", headers=self.headers, allow_redirects=False) as r:
                self.set = r.cookies.get(COOKIE)
                if self.set:
                    self.cookies[COOKIE] = self.set.value
                return self

        async def do(self, what, status=200, headers=None, **more):
            async with self.http.post(self.base + "/camera-access", json={"do": what, **more}, headers={**self.headers, **(headers or {})}) as r:
                text = await r.text()
                assert r.status == status, (r.status, text)
                return json.loads(text)

        async def look(self):
            async with self.http.get(self.base + "/camera-access", headers=self.headers) as r:
                return await r.json()

        async def screen(self):
            ws = await self.http.ws_connect(self.base + "/ws", headers=self.headers)
            while (await ws.receive_json(timeout=5))["type"] != "init":
                pass
            return ws

    yield SimpleNamespace(server=server, access=server.camera_access, multicam=multicam, Device=Device, public=ports[2], home=tmp_path)
    for s in sessions:
        await s.close()
    await server.camera_access.stop()
    for runner in runners:
        await runner.cleanup()


async def cards(ws, wait=2.0):
    """The next `camera_access` message, or None."""
    try:
        async with asyncio.timeout(wait) if hasattr(asyncio, "timeout") else contextless(wait):
            while True:
                m = await ws.receive_json()
                if m["type"] == "camera_access":
                    return m["asks"]
    except (asyncio.TimeoutError, TimeoutError):
        return None


def contextless(wait):
    pytest.skip("needs Python 3.11")


class TestAPersonSaysYes:
    async def test_asked_allowed_and_given_a_code(self, rig):
        phone, glass = await rig.Device().open(), rig.Device(own=True)
        assert (await phone.do("grant"))["me"] == "new" and not rig.multicam.grants
        assert (await phone.look())["shut"] is True
        asked = await phone.do("ask", name="iPhone")
        assert asked["me"] == "waiting" and 10 <= asked["number"] <= 99 and "asks" not in asked and "devices" not in asked
        [card] = (await glass.look())["asks"]
        assert card["name"] == "iPhone" and card["number"] == asked["number"]
        await glass.do("allow", id=card["id"])
        assert (await phone.look())["me"] == "allowed"
        assert await phone.do("grant") == {"me": "allowed", "code": "code-1"}
        [sent] = rig.multicam.grants
        assert sent["device_name"] == "iPhone" and sent["via"] == "wifi" and "internet_auth" not in sent

    async def test_an_allowed_device_may_allow_and_no_other(self, rig):
        first, second, third = [await rig.Device().open() for _ in range(3)]
        await first.do("pin", pin=PIN, name="iPhone")
        rig.access.asks.one = (99, 600)
        await second.do("ask", name="Mac")
        [card] = (await first.look())["asks"]
        for stranger in (second, third, rig.Device()):
            for what in ("allow", "decline", "remove"):
                await stranger.do(what, status=403, id=card["id"])
        assert (await second.look())["me"] == "waiting"
        await first.do("allow", id=card["id"])
        assert (await second.look())["me"] == "allowed"

    async def test_asking_first_never_lets_anyone_in(self, rig):
        phone = await rig.Device().open()
        await phone.do("ask", name="iPhone")
        [card] = rig.access.asking
        await phone.do("allow", status=403, id=card["id"])
        assert not rig.access.devices and (await phone.do("grant"))["me"] == "waiting"

    async def test_not_now_and_no_asking_again_at_once(self, rig):
        phone, glass = await rig.Device().open(), rig.Device(own=True)
        await phone.do("ask", name="iPhone")
        await glass.do("decline", id=rig.access.asking[0]["id"])
        assert (await phone.look())["me"] == "no"
        assert "Not now" in (await phone.do("ask", status=429, name="iPhone"))["error"]

    async def test_a_late_press_does_nothing(self, rig):
        phone, glass = await rig.Device().open(), rig.Device(own=True)
        await phone.do("ask", name="iPhone")
        gone = rig.access.asking[0]["id"]
        await phone.do("cancel")
        assert "run out" in (await glass.do("allow", status=410, id=gone))["error"] and not rig.access.devices


class TestThisComputerAlone:
    """A new Windows or Mac copy answers its own computer only, until somebody at it lets the others in (network: others)."""

    async def test_another_device_is_told_how_and_gets_nothing(self, rig):
        rig.access.others = False
        phone, glass = rig.Device(), rig.Device(own=True)
        for page in ("/", "/remote", "/prompter"):
            async with phone.http.get(phone.base + page, headers=phone.headers) as r:
                assert r.status == 403 and "Let phones connect" in await r.text() and COOKIE not in r.cookies
        for path in ("/api/ping", "/listen.wav", "/camera-access", "/storage", "/static/remote.html"):
            async with phone.http.get(phone.base + path, headers=phone.headers) as r:
                assert r.status == 403 and (await r.json())["here_alone"] is True, path
        await phone.do("ask", status=403, name="iPhone")
        await phone.do("pin", status=403, pin=PIN)
        with pytest.raises(aiohttp.WSServerHandshakeError):
            await phone.screen()
        assert (await glass.look())["others"] is False and not rig.access.asking
        async with glass.http.get(glass.base + "/", headers=glass.headers) as r:
            assert r.status == 200

    async def test_the_switch_is_this_computers_own_and_is_kept(self, rig):
        phone, glass = await rig.Device().open(), rig.Device(own=True)
        assert "others" not in await phone.look() and (await glass.look())["others"] is True
        await phone.do("others", status=403, on=False)
        await glass.do("others", status=400, on="no")
        assert (await glass.do("others", on=False))["others"] is False
        assert access_mod.load_config()["network"] == {"others": False}
        assert CameraAccess(rig.server, rig.access.path).others is False       # and after a restart
        await phone.do("others", status=403, on=True)
        assert (await glass.do("others", on=True))["others"] is True
        assert access_mod.load_config()["network"] == {"others": True} and (await phone.look())["me"] == "new"

    async def test_turning_it_off_ends_what_another_device_has_open(self, rig):
        phone, glass = await rig.Device().open(), rig.Device(own=True)
        await phone.do("ask", name="iPad")
        await glass.do("allow", id=(await glass.look())["asks"][0]["id"])
        theirs, ours = await phone.screen(), await glass.screen()
        await glass.do("others", on=False)
        assert (await theirs.receive(timeout=5)).type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSING,
                                                           aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR)
        assert not ours.closed and (await phone.do("grant", status=403))["here_alone"] is True      # let in before, and waiting all the same
        await ours.close()

    async def test_the_internet_entrance_keeps_its_own_door(self, rig):
        rig.access.others = False
        away = rig.Device(port=rig.public)
        async with away.http.get(away.base + "/remote", headers=away.headers, allow_redirects=False) as r:
            assert "answers its own computer only" not in await r.text()

    def test_the_front_page_has_the_button_and_settings_the_switch(self):
        assert "do: 'others', on: true" in GLASS and "words: 'Let them in'" in GLASS
        assert "mxBtn('ca-others', a.others ? 'Turn off' : 'Turn on'" in GLASS and "do: 'others', on: arg === 'on'" in GLASS
        assert "'others'" not in REMOTE          # a phone's remote never has it


class TestTheVeryFirst:
    async def test_the_pin_once(self, rig):
        phone = await rig.Device().open()
        assert (await phone.do("pin", pin=PIN, name="iPhone"))["me"] == "allowed"
        assert (await phone.do("grant"))["code"] and rig.multicam.logins == 1

    async def test_wrong_ones_are_few_whoever_types_them(self, rig):
        phone = await rig.Device().open()
        for _ in range(5):
            await phone.do("pin", status=403, pin="0000")
        assert "Too many" in (await (await rig.Device().open()).do("pin", status=429, pin=PIN))["error"]
        assert rig.multicam.logins == 5 and not rig.access.devices

    async def test_many_at_once_dont_slip_by(self, rig):
        phone = await rig.Device().open()

        async def one():
            async with phone.http.post(phone.base + "/camera-access", json={"do": "pin", "pin": "0000"}, headers=phone.headers) as r:
                return r.status
        got = await asyncio.gather(*(one() for _ in range(12)))
        assert got.count(403) == 5 and got.count(429) == 7

    @pytest.mark.parametrize("pin", ["", "12", "123456789", "12a4", "../x"])
    async def test_what_is_no_pin_isnt_passed_on(self, rig, pin):
        await (await rig.Device().open()).do("pin", status=400, pin=pin)
        assert not rig.multicam.logins



class TestStudioPassesAnAskOn:
    """Studio on this machine passes on the devices that ask it, so that Allow is on the prompter's screen too."""

    async def test_each_counts_for_itself(self, rig):
        """Two devices that asked Studio both show, though both come from this machine."""
        for key, name, where in (("a", "iPad", "192.168.1.7"), ("b", "iPhone", "192.168.1.8")):
            await rig.Device(own=True, cookies={COOKIE: key * 43}).do("ask", name=name, **{"from": where})
        assert [a["name"] for a in rig.access.asking] == ["iPad", "iPhone"]
        await rig.Device(own=True, cookies={COOKIE: "c" * 43}).do("ask", status=429, name="Again", **{"from": "192.168.1.7"})

    async def test_only_this_machine_may_say_who_asked(self, rig):
        """A device can't get round one at a time by giving another address."""
        await (await rig.Device().open()).do("ask", name="One", **{"from": "192.168.1.7"})
        await (await rig.Device().open()).do("ask", status=429, name="Two", **{"from": "192.168.1.8"})


class TestItRunsOut:
    @pytest.fixture
    def access(self, tmp_path):
        self.now = 1000.0
        server = SimpleNamespace(is_prompting=False, free=SimpleNamespace(on=False), gate=None, multicam_url="")
        made = CameraAccess(server, tmp_path / "list.json", clock=lambda: self.now)
        made._ask("m" * 64, "iPhone", "10.0.0.2")
        return made

    def pass_(self, access, seconds, looks=True):
        for _ in range(int(seconds / 5)):
            self.now += 5
            if looks:
                for a in access.asking:
                    a["looked"] = self.now
            access._sweep(5)

    def test_after_two_minutes(self, access):
        self.pass_(access, 115)
        assert access.asking
        self.pass_(access, 10)
        assert not access.asking

    def test_gone_once_it_is_let_in_elsewhere(self, access, monkeypatch):
        """Someone pressed Allow in Studio, or the device typed the PIN: the card goes."""
        monkeypatch.setattr(access, "device", lambda mark: {"id": "x"} if mark == "m" * 64 else None)
        self.pass_(access, 5)
        assert not access.asking

    def test_when_the_device_has_gone(self, access):
        self.pass_(access, 30, looks=False)
        assert not access.asking

    def test_not_during_a_read_but_not_for_ever(self, access):
        access.server.is_prompting = True
        self.pass_(access, 900)
        assert access.asking and access.cards()["asks"] == []
        self.pass_(access, 1000)
        assert not access.asking

    def test_a_flood_makes_three_requests_at_most(self, access):
        said = [access._ask(f"{n:064x}", "x", f"10.0.1.{n}") for n in range(200)]
        assert len(access.asking) == access_mod.ASKING_MOST and sum(not s for s in said) == access_mod.ASKING_MOST - 1

    def test_one_address_with_new_cookies_gets_one(self, access):
        assert access._ask("a" * 64, "x", "10.0.0.9") == "" and access._ask("b" * 64, "x", "10.0.0.9") != ""
        for n in range(20):                         # over and over, each withdrawn
            access.asking.clear()
            access._ask(f"{n:064x}", "x", "10.0.0.9")
        assert len(access.asks.seen["10.0.0.9"]) == access_mod.ASKS[0]


class TestTheCards:
    async def test_only_to_screens_that_may_answer(self, rig):
        phone, stranger = await rig.Device().open(), rig.Device(port=rig.public, cookies={"autocue_pin": rig.server.gate.token})
        glass, other = await rig.Device(own=True).screen(), await stranger.screen()        # signed in over the internet: not let in to the cameras
        await phone.do("ask", name="iPhone")
        assert [c["name"] for c in await cards(glass)] == ["iPhone"]
        assert await cards(other, 0.8) is None

    async def test_none_during_a_read_and_shown_after(self, rig):
        phone, glass = await rig.Device().open(), await rig.Device(own=True).screen()
        rig.server.is_prompting = True
        await phone.do("ask", name="iPhone")
        assert await cards(glass, 1.2) is None and (await phone.look())["reading"] is True
        rig.server.is_prompting = False
        assert [c["name"] for c in await cards(glass)] == ["iPhone"]
        rig.server.is_prompting = True              # one begins with the card up
        assert await cards(glass) == []

    async def test_a_screen_that_joins_is_told(self, rig):
        await (await rig.Device().open()).do("ask", name="iPhone")
        assert len(await cards(await rig.Device(own=True).screen())) == 1


class TestRemoved:
    async def test_out_here_and_in_multicam_at_once(self, rig):
        phone, glass = await rig.Device().open(), rig.Device(own=True)
        await phone.do("pin", pin=PIN)
        await phone.do("grant")
        [d] = (await glass.look())["devices"]
        assert (await glass.do("remove", id=d["id"]))["ended"] is True and rig.multicam.deleted == [d["id"]]
        assert (await phone.do("grant"))["me"] == "new" and len(rig.multicam.grants) == 1

    async def test_it_says_so_if_multicam_didnt_answer(self, rig):
        phone, glass = await rig.Device().open(), rig.Device(own=True)
        await phone.do("pin", pin=PIN)
        rig.server.multicam_url = "http://127.0.0.1:1"
        out = await glass.do("remove", id=rig.access.devices[0]["id"])
        assert out["ended"] is False and out["devices"] == []

    async def test_removed_in_multicam_needs_a_person_again(self, rig):
        phone, glass = await rig.Device().open(), rig.Device(own=True)
        await phone.do("pin", pin=PIN)
        await phone.do("grant")
        rig.multicam.removed.add(rig.access.devices[0]["id"])
        assert (await phone.do("grant"))["me"] == "new" and not rig.access.devices
        assert "approved_again" not in rig.multicam.grants[-1]
        assert (await phone.do("grant"))["me"] == "new" and len(rig.multicam.grants) == 2       # not asked for again by itself
        await phone.do("ask", name="iPhone")
        await glass.do("allow", id=rig.access.asking[0]["id"])
        assert (await phone.do("grant"))["code"] and rig.multicam.grants[-1]["approved_again"] is True
        await phone.do("grant")
        assert "approved_again" not in rig.multicam.grants[-1]


class TestWhatIsKept:
    async def test_only_the_hash_and_for_this_user_only(self, rig):
        phone = await rig.Device().open()
        await phone.do("pin", pin=PIN, name="iPhone")
        kept = (rig.home / ".autocue-camera-devices.json").read_text(encoding="utf-8")
        key = phone.cookies[COOKIE]
        assert hash_of(key) in kept and key not in kept and PIN not in kept and KEY not in kept
        assert CameraAccess(rig.server, rig.access.path).device(hash_of(key))["name"] == "iPhone"

    async def test_the_cookie_cannot_be_read_by_a_page_and_stays_the_same(self, rig):
        phone = await rig.Device().open()
        first = phone.set
        assert first["httponly"] and first["samesite"] == "Lax" and len(first.value) == 43
        await phone.open()
        assert phone.set.value == first.value

    async def test_nothing_secret_is_printed(self, rig, capsys):
        phone = await rig.Device().open()
        await phone.do("pin", status=403, pin="9876")
        await phone.do("pin", pin=PIN)
        code = (await phone.do("grant"))["code"]
        rig.multicam.status = 429
        rig.server.multicam_url = "http://127.0.0.1:1"
        await phone.do("grant")
        said = "".join(capsys.readouterr())
        assert "gave no code" in said
        for secret in (KEY, code, PIN, "9876", phone.cookies[COOKIE]):
            assert secret not in said

    @pytest.mark.parametrize("text", ["", "{", "[]", '{"devices": [{"id": 1}]}', '{"devices": 5}'])
    def test_a_spoilt_list_lets_nobody_in(self, tmp_path, text):
        (tmp_path / "list.json").write_text(text)
        assert CameraAccess(SimpleNamespace(gate=None), tmp_path / "list.json").devices == []

    def test_names_are_one_short_line_of_plain_characters(self):
        assert clean_name("  My\n\x00 \u202ephone\u200b ") == "My phone"
        assert len(clean_name("x" * 5000)) == access_mod.NAME_MOST and clean_name(None) == clean_name("\u200b") == "A device"
        assert clean_name("<b>Pixel</b>") == "<b>Pixel</b>"       # drawn as text


class TestNoOtherWayIn:
    async def test_another_site_is_refused(self, rig):
        phone = await rig.Device().open()
        await phone.do("pin", pin=PIN)
        for origin in ("http://evil.example", "null"):
            for what in ("grant", "ask", "remove", "allow"):
                assert "another site" in (await phone.do(what, status=403, headers={"Origin": origin}))["error"]
        async with phone.http.post(phone.base + "/camera-access", data='{"do": "grant"}', headers={**phone.headers, "Content-Type": "text/plain"}) as r:
            assert r.status == 400

    async def test_its_own_screen_is_not_taken_on_trust(self, rig):
        """A name pointed at this machine, or anything passed on by a proxy, isn't the prompter's own screen."""
        glass = rig.Device(own=True)
        assert "devices" in await glass.look()
        for more in ({"X-Forwarded-For": "1.2.3.4"}, {"Host": "evil.example", "Origin": "http://evil.example"}):
            async with glass.http.get(glass.base + "/camera-access", headers={**glass.headers, **more}) as r:
                assert "devices" not in await r.json()

    async def test_through_the_internet_only_once_signed_in_there(self, rig):
        away = rig.Device(own=True, port=rig.public)
        await away.do("grant", status=401)
        await away.do("ask", status=401)
        away.cookies["autocue_pin"] = rig.server.gate.token
        assert "devices" not in await (await away.open()).look() and away.set["secure"]
        await away.do("pin", pin=PIN, name="Away")
        assert (await away.do("grant"))["code"]
        assert rig.multicam.grants[-1]["via"] == "internet" and rig.multicam.grants[-1]["internet_auth"] is True

    async def test_the_key_goes_to_this_computer_only(self, rig):
        phone = await rig.Device().open()
        await phone.do("pin", pin=PIN)
        rig.server.multicam_url = "http://192.0.2.1:8080"
        assert await phone.do("grant") == {"off": True}

    async def test_a_picture_only_for_those_let_in(self, rig, monkeypatch):
        async def still(_id):
            return b"jpeg", 0.1, True
        monkeypatch.setattr(rig.server.cameras_page, "still", still)
        phone = await rig.Device().open()

        async def see(device):
            async with device.http.get(device.base + "/cameras-page/picture/a.jpg", headers=device.headers) as r:
                return r.status
        assert await see(phone) == 401 and await see(rig.Device(own=True)) == 200
        rig.access.on = False                   # the door open to everyone: the pictures still aren't
        assert await see(phone) == 403
        await phone.do("pin", pin=PIN)
        assert await see(phone) == 200


class TestTheDoor:
    """One Allow for the cameras and the prompter: until then nothing at all on port 8000 answers but the page that asks."""

    async def test_every_page_request_and_socket(self, rig):
        phone = await rig.Device().open()
        ways = {(r.method, r.resource.canonical) for r in rig.server.app.router.routes()}
        assert len(ways) > 110
        let = ("/api/ping", "/camera-access", "/camera-access.js", "/gg/{name}", "/phone/join")
        for method, path in sorted(ways):
            if path in let:
                continue
            path = re.sub(r"\{[^}]*\}", "1", path)
            async with phone.http.request(method, phone.base + path, headers=phone.headers) as r:
                if method in ("GET", "HEAD") and path in ("/", "/remote", "/edit", "/prompter", "/tv", "/cams"):
                    assert r.status == 200 and (method == "HEAD" or "Ask to come in" in await r.text()), path
                else:
                    assert r.status == 401, (method, path, r.status)
        with pytest.raises(aiohttp.WSServerHandshakeError):
            await phone.http.ws_connect(phone.base + "/ws", headers=phone.headers)

    async def test_ways_of_writing_an_address_that_would_slip_by(self, rig):
        phone = await rig.Device().open()
        from yarl import URL
        for path in ("/gg/../settings", "/gg/%2e%2e/settings", "//settings", "/settings/", "/camera-access/../settings", "/gg/gg-a.css/../../settings",
                     "/camera-access%2f..%2fsettings", "/gg/gg-a.css%0a", "/%73ettings"):
            async with phone.http.get(URL(phone.base + path, encoded=True), headers=phone.headers, allow_redirects=False) as r:
                assert r.status in (401, 404) and "fontSize" not in await r.text(), path

    async def test_let_in_and_everything_opens(self, rig):
        phone = await rig.Device().open()
        await phone.do("pin", pin=PIN)
        ws = await phone.screen()
        for path in ("/", "/remote", "/edit", "/settings", "/recordings"):
            async with phone.http.get(phone.base + path, headers=phone.headers) as r:
                assert r.status == 200 and "Ask to come in" not in await r.text()
                assert (COOKIE in r.cookies) is (path in ("/", "/remote", "/edit"))      # kept fresh
        await ws.close()

    async def test_the_prompters_own_screen_needs_nothing(self, rig):
        glass = rig.Device(own=True)
        for path in ("/", "/remote", "/settings"):
            async with glass.http.get(glass.base + path, headers=glass.headers) as r:
                assert r.status == 200 and COOKIE not in r.cookies

    async def test_removed_is_cut_off_there_and_then(self, rig):
        phone, tablet, glass = await rig.Device().open(), await rig.Device().open(), rig.Device(own=True)
        await phone.do("pin", pin=PIN, name="Phone")
        await tablet.do("pin", pin=PIN, name="Tablet")
        one, other = await phone.screen(), await tablet.screen()
        await glass.do("remove", id=next(d["id"] for d in rig.access.devices if d["name"] == "Phone"))
        while (await one.receive(timeout=5)).type not in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.ERROR):
            pass
        assert not other.closed and len(rig.access.open) == 1
        with pytest.raises(aiohttp.WSServerHandshakeError):
            await phone.http.ws_connect(phone.base + "/ws", headers=phone.headers)

    async def test_a_device_may_remove_itself_and_hear_so(self, rig):
        phone = await rig.Device().open()
        await phone.do("pin", pin=PIN)
        assert (await phone.do("remove", id=rig.access.devices[0]["id"]))["me"] == "new"

    async def test_the_internet_entrance_keeps_its_own_pin(self, rig):
        away = rig.Device(port=rig.public)
        async with away.http.get(away.base + "/settings", headers=away.headers) as r:
            assert r.status == 401 and "PIN needed" in await r.text()
        away.cookies["autocue_pin"] = rig.server.gate.token
        await (await away.screen()).close()

    async def test_switched_off_and_on_from_the_pi_only(self, rig, monkeypatch):
        monkeypatch.setattr(access_mod.socket, "gethostname", lambda: "prompter.test")
        saved = []
        monkeypatch.setattr(access_mod, "save_config", lambda c: saved.append(c["device_access"]) or True)
        phone, stranger, glass = await rig.Device().open(), await rig.Device().open(), rig.Device(own=True)
        await phone.do("pin", pin=PIN)
        away = rig.Device(own=True, port=rig.public, cookies={"autocue_pin": rig.server.gate.token})
        for who in (phone, stranger, away):
            for what in ("door", "code", "let"):
                if (who, what) != (phone, "door"):          # one that was let in may turn it (test_one_sign_in.py)
                    await who.do(what, status=403, on=False, hash="0" * 64)
        await glass.do("door", on=False)
        ws = await stranger.screen()
        assert (await stranger.look())["shut"] is False and "devices" not in await stranger.look()
        await glass.do("door", on=True)
        while (await ws.receive(timeout=5)).type not in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.ERROR):
            pass
        assert not saved and (await stranger.look())["shut"] is True       # the suite's switch, not the prompter's own settings

    async def test_off_in_the_settings_file(self, rig, monkeypatch, tmp_path):
        for said, on in (({"on": False}, False), ({"on": True}, True), ({}, True), (None, True)):
            monkeypatch.setattr(access_mod, "load_config", lambda said=said: {"device_access": said})
            assert CameraAccess(SimpleNamespace(gate=None), tmp_path / "x.json").on is on

    async def test_a_code_over_ssh_works_once_with_no_multicam(self, rig):
        rig.server.multicam_url = "http://127.0.0.1:1"
        phone, second, glass = await rig.Device().open(), await rig.Device().open(), rig.Device(own=True)
        code = (await glass.do("code"))["code"]
        assert re.fullmatch(r"\d{6}", code)
        assert (await phone.do("pin", pin=code))["me"] == "allowed"
        await second.do("pin", status=502, pin=code)
        code = (await glass.do("code"))["code"]
        rig.access.code = (code, rig.access.clock() - 1)
        await second.do("pin", status=502, pin=code)

    async def test_over_ssh(self, rig, monkeypatch, capsys):
        port = rig.Device(own=True).base.rpartition(":")[2]
        monkeypatch.setattr(access_mod, "load_config", lambda: {"port": int(port)})
        saved = []
        monkeypatch.setattr(access_mod, "save_config", lambda c: saved.append(c["device_access"]) or True)

        async def run(*what):
            assert await asyncio.to_thread(access_mod.main, list(what)) == 0
            return capsys.readouterr().out
        assert "Anyone on the network" in await run("off") and rig.access.guarded() is False
        assert "must be let in" in await run("on") and rig.access.guarded() is True
        assert rig.access.code is None and (await run("code"))[:6] == rig.access.code[0]
        await (await rig.Device().open()).do("pin", pin=rig.access.signins.pin(), name="iPhone")
        assert "iPhone, since" in await run("list")
        monkeypatch.setattr(access_mod, "load_config", lambda: {"port": 1})
        assert "from its next start" in await run("off") and not saved and rig.access.guarded() is False

    async def test_autocue_edit_asks_and_is_let_in(self, rig, monkeypatch, tmp_path):
        from autocue.conform import pull
        monkeypatch.setattr(pull, "KEY_FILE", tmp_path / "key")
        monkeypatch.setattr(pull, "_have_asked", set())
        monkeypatch.setattr(CameraAccess, "own_screen", lambda self, request: False)      # it comes from another computer
        pi = rig.Device().base
        assert await asyncio.to_thread(pull.answers, pi) is True          # found, though it isn't in
        said = await asyncio.to_thread(pull.asked, pi)
        [a] = rig.access.asking
        assert said["shut"] and str(a["number"]) in said["why"] and a["name"] == clean_name(pull.NAME)
        rig.access.asking.clear()
        assert "Press Fetch" in (await asyncio.to_thread(pull.asked, pi))["why"] and not rig.access.asking     # not for ever by itself
        with pytest.raises(pull.NothingReady, match="number is"):
            await asyncio.to_thread(pull.pull, pi, tmp_path / "edits")
        rig.access._allow(rig.access.asking[0]["mark"], "PC")
        said = await asyncio.to_thread(pull.asked, pi)
        assert "shut" not in said and said["sessions"] == []
        assert pull.device_cookie(pi) != pull.device_cookie("http://192.168.1.9:8000") and len(pull.device_cookie(pi)) == len(OLD_COOKIE) + 44


class TestTheRemoteApp:
    """The PiPrompter app (0.1.1) looks with a plain GET every 3 seconds, with no cookie even once let in, before it opens the page."""

    async def plain(self, rig):
        phone = rig.Device()
        async with phone.http.get(phone.base + "/remote", headers={"Host": phone.host}) as r:
            return r, await r.text()

    async def test_the_plain_look_finds_a_prompter_and_nothing_private(self, rig):
        rig.server.script_text = "Secret words"
        rig.server.loaded_script_filename = "Secret film.md"
        allowed = await rig.Device().open()
        await allowed.do("pin", pin=PIN, name="Sam's phone")
        r, page = await self.plain(rig)
        assert r.status == 200 and r.content_type == "text/html" and "Ask to come in" in page
        assert "PiPrompter" in re.search(r"<title>(.*?)</title>", page[:4096])[1]
        assert page == (STATIC / "let-in.html").read_text(encoding="utf-8")         # the file as it is: nothing is ever filled in
        for path in ("/settings", "/recordings", "/multicam", "/ws"):
            async with allowed.http.get(allowed.base + path, headers={"Host": allowed.host}) as r:
                assert r.status == 401 and "Secret" not in await r.text()

    async def test_looking_is_never_asking(self, rig):
        phone = await rig.Device().open()
        for _ in range(30):
            await self.plain(rig)
            await phone.open()
            await phone.look()
        assert not rig.access.asking and not rig.access.asks.all
        async with phone.http.get(phone.base + "/phone/join", headers=phone.headers) as r:
            assert r.status == 405
        assert not rig.access.asking
        await phone.do("ask", name="Pixel")
        assert len(rig.access.asking) == 1

    async def test_the_cookie_outlives_the_app_and_a_removed_one_opens_nothing(self, rig):
        phone = await rig.Device().open()
        assert int(phone.set["max-age"]) >= 365 * 86400 and phone.set["path"] == "/"
        await phone.do("pin", pin=PIN)
        again = await rig.Device(cookies=dict(phone.cookies)).open()                 # the app closed and opened
        assert int(again.set["max-age"]) >= 365 * 86400 and (await again.look())["me"] == "allowed"
        await rig.Device(own=True).do("remove", id=rig.access.devices[0]["id"])
        async with again.http.get(again.base + "/settings", headers=again.headers) as r:
            assert r.status == 401

    async def test_let_in_the_same_address_is_the_remote_with_its_tag(self, rig):
        phone = await rig.Device().open()
        await phone.do("pin", pin=PIN)
        async with phone.http.get(phone.base + "/remote", headers=phone.headers) as r:
            page = await r.text()
        assert '<meta name="piprompter-app"' in page[:4096] and "PiPrompter" in re.search(r"<title>(.*?)</title>", page[:4096])[1]
        asks = (STATIC / "let-in.html").read_text(encoding="utf-8")
        assert "press <b>Add a device</b> on the prompter" in asks                    # where the PIN is, in the words of the button
        assert "if (d.me === 'allowed' || d.shut === false) { location.reload(); return; }" in asks and "setInterval(look, 2000)" in asks


class TestAPhoneThatIsACamera:
    """The Multicam Phone app: no page and no cookie. HANDOVER-phone-allow.md is the promise these keep."""

    async def join(self, rig, status=202, camera="phone-1", name="Pixel 9", **more):
        phone = rig.Device()
        async with phone.http.post(phone.base + "/phone/join", json={"camera_id": camera, "name": name, **more}, headers={"Host": phone.host}) as r:
            text = await r.text()
            assert r.status == status, (r.status, text)
            return json.loads(text)

    async def joined(self, rig, **more):
        await self.join(rig, **more)
        await rig.Device(own=True).do("allow", id=rig.access.asking[0]["id"])
        return (await self.join(rig, 200, **more))["key"]

    async def follow(self, rig, key):
        phone = rig.Device()
        return await phone.http.ws_connect(phone.base + "/ws", headers={"Host": phone.host, "Authorization": f"Bearer {key}"})

    async def test_asked_with_the_same_code_on_both_and_given_a_key(self, rig):
        said = await self.join(rig)
        assert said == {"code": str(rig.access.asking[0]["number"]), "waiting": True, "reading": False}
        assert await self.join(rig) == said and len(rig.access.asking) == 1            # over and over: still the one request
        glass = rig.Device(own=True)
        [card] = (await glass.look())["asks"]
        assert card["phone"] is True and str(card["number"]) == said["code"] and card["name"] == "Pixel 9"
        await glass.do("allow", id=card["id"])
        key = (await self.join(rig, 200))["key"]
        assert (await self.join(rig, 200))["key"] == key                                # an answer that was lost
        kept = rig.access.path.read_text(encoding="utf-8")
        assert len(key) == 43 and key not in kept and hash_of(key) in kept
        ws = await self.follow(rig, key)
        assert (await ws.receive_json(timeout=5))["type"] == "init"
        await self.join(rig, 202)                                                       # used: not handed out again
        await ws.close()

    async def test_the_key_goes_to_the_address_that_asked(self, rig, monkeypatch):
        monkeypatch.setattr(CameraAccess, "visitor", lambda self, request: self.said)
        rig.access.said = "10.0.0.2"
        await self.join(rig)
        await rig.Device(own=True).do("allow", id=rig.access.asking[0]["id"])
        rig.access.said = "10.0.0.3"
        assert "key" not in await self.join(rig)                                        # the same camera_id from elsewhere
        rig.access.said = "10.0.0.2"
        assert (await self.join(rig, 200))["key"]

    async def test_not_now_nobody_and_a_flood(self, rig):
        await self.join(rig)
        await rig.Device(own=True).do("decline", id=rig.access.asking[0]["id"])
        assert (await self.join(rig, 403))["declined"] is True
        await self.join(rig, camera="phone-2")
        rig.access.asking[0]["left"] = 0
        rig.access._sweep(0)
        assert (await self.join(rig, 410, camera="phone-2"))["ran_out"] is True and not rig.access.asking      # said once
        await self.join(rig, camera="phone-2")
        await self.join(rig, 429, camera="phone-3")                                     # one at a time from one address

    @pytest.mark.parametrize("camera", ["", None, 5, "a b", "x" * 65, "<b>", "a\n"])
    async def test_what_is_no_camera_id(self, rig, camera):
        await self.join(rig, 400, camera=camera)
        assert not rig.access.asking

    async def test_ws_without_a_key_is_a_plain_401(self, rig):
        cookie = await rig.Device().open()
        await cookie.do("pin", pin=PIN)
        for key in ("", "x", "A" * 43, cookie.cookies[COOKIE]):                         # a browser's cookie is no phone's key
            with pytest.raises(aiohttp.WSServerHandshakeError) as e:
                await self.follow(rig, key)
            assert e.value.status == 401

    async def test_the_key_opens_nothing_else(self, rig):
        key, phone = await self.joined(rig), rig.Device()
        for method, path in sorted({(r.method, r.resource.canonical) for r in rig.server.app.router.routes()}):
            if path in ("/ws", "/phone/join"):
                continue
            async with phone.http.request(method, phone.base + re.sub(r"\{[^}]*\}", "1", path),
                                          headers={"Host": phone.host, "Authorization": f"Bearer {key}"}) as r:
                assert r.status == 403, (method, path, r.status)
        as_cookie = rig.Device(cookies={COOKIE: key})
        assert (await as_cookie.look())["me"] == "new"
        async with as_cookie.http.get(as_cookie.base + "/settings", headers=as_cookie.headers) as r:
            assert r.status == 401

    async def test_it_hears_the_script_and_the_place_and_no_more(self, rig):
        rig.server.script_text, rig.server.script_html = "Hello there", "<p>Hello there</p>"
        ws = await self.follow(rig, await self.joined(rig))
        first = await ws.receive_json(timeout=5)
        assert set(first) == {"type", *access_mod.PHONE_HEARS["init"]} and first["scriptHtml"] == "<p>Hello there</p>"
        await (await rig.Device().open()).do("ask", name="Another")                     # a card: not for a phone camera
        for m in ({"type": "takes", "takes": ["private"]}, {"type": "net", "ssid": "Home"},
                  {"type": "position", "wordIndex": 3, "lineIndex": 1, "transcript": "what was heard"}, {"type": "paused", "paused": True}):
            await rig.server.broadcast(m)
        assert await ws.receive_json(timeout=5) == {"type": "position", "wordIndex": 3, "lineIndex": 1}
        assert await ws.receive_json(timeout=5) == {"type": "paused", "paused": True}
        await ws.close()

    async def test_all_the_app_uses_comes_through_and_its_pings_are_answered(self, rig):
        """What Multicam Phone reads, as its thread gave it on 23 Dec 2026. It sends nothing but a ping every 5 seconds."""
        ws = await self.follow(rig, await self.joined(rig))
        assert {"scriptHtml", "wordIndex", "prompting", "listening", "paused"} <= set(await ws.receive_json(timeout=5))
        for m in ({"type": "script_updated", "scriptHtml": "<p>New</p>", "wordIndex": None}, {"type": "position", "wordIndex": 4},
                  {"type": "jump_to", "wordIndex": 0}, {"type": "reset"}, {"type": "paused", "paused": False}, {"type": "listening", "microphone": True},
                  {"type": "prompting_state", "prompting": True, "paused": False, "wordIndex": 0, "freestyle": True}):
            await rig.server.broadcast(m)
            assert await ws.receive_json(timeout=5) == m
        await ws.close()
        phone, key = rig.Device(), await self.joined(rig)
        async with phone.http.ws_connect(phone.base + "/ws", autoping=False, headers={"Host": phone.host, "Authorization": f"Bearer {key}"}) as ws:
            await ws.receive_json(timeout=5)
            for n in (b"1", b"2", b"3"):
                await ws.ping(n)
                got = await ws.receive(timeout=5)
                assert got.type == aiohttp.WSMsgType.PONG and got.data == n

    async def test_the_socket_first_and_asking_only_after_a_401(self, rig):
        for key in (None, "A" * 43):                # never let in, and removed since
            phone = rig.Device()
            with pytest.raises(aiohttp.WSServerHandshakeError) as e:
                await phone.http.ws_connect(phone.base + "/ws", headers={"Host": phone.host, **({"Authorization": f"Bearer {key}"} if key else {})})
            assert e.value.status == 401 and not rig.access.asking
        ws = await self.follow(rig, await self.joined(rig))
        assert (await ws.receive_json(timeout=5))["type"] == "init"
        await ws.close()

    async def test_it_is_never_listened_to(self, rig, monkeypatch):
        heard = []

        async def handle(ws, data):
            heard.append(data)
        monkeypatch.setattr(rig.server, "_handle_ws_message", handle)
        ws, screen = await self.follow(rig, await self.joined(rig)), await rig.Device(own=True).screen()
        for what in ("script", "start_prompting", "delete_recording", "settings"):
            await ws.send_json({"type": what, "text": "x"})
        await asyncio.sleep(0.2)
        await screen.send_json({"type": "here"})
        await asyncio.sleep(0.2)
        assert heard == [{"type": "here"}]
        await ws.close()

    async def test_removed_is_cut_off_and_must_ask_again(self, rig):
        key, glass = await self.joined(rig), rig.Device(own=True)
        ws = await self.follow(rig, key)
        [d] = (await glass.look())["devices"]
        assert d["phone"] is True and (await glass.do("remove", id=d["id"]))["ended"] is True and not rig.multicam.deleted
        while (await ws.receive(timeout=5)).type not in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.ERROR):
            pass
        with pytest.raises(aiohttp.WSServerHandshakeError) as e:
            await self.follow(rig, key)
        assert e.value.status == 401 and "code" in await self.join(rig)

    async def test_joined_again_the_old_key_stops_and_it_stays_a_phone_after_a_restart(self, rig):
        old = await self.joined(rig)
        await (await self.follow(rig, old)).close()
        new = await self.joined(rig)
        assert new != old and [d["hash"] for d in rig.access.devices] == [hash_of(new)]
        again = CameraAccess(rig.server, rig.access.path)
        assert again.devices[0]["camera"] == "phone-1" and again.device(hash_of(new)) is None

    async def test_not_through_the_internet_nor_from_another_site(self, rig):
        away = rig.Device(port=rig.public, cookies={"autocue_pin": rig.server.gate.token})
        async with away.http.post(away.base + "/phone/join", json={"camera_id": "a"}, headers=away.headers) as r:
            assert r.status == 403
        async with away.http.post(rig.Device().base + "/phone/join", json={"camera_id": "a"}, headers={"Origin": "http://evil.example"}) as r:
            assert r.status == 403
        assert not rig.access.asking


class TestMulticamTrustingNobodyHere:
    """multicam's trust_localhost off: the prompter's own requests carry the key, and the Pi's own screen is given a code."""

    async def test_the_pis_own_screen(self, rig):
        assert (await rig.Device(own=True).do("grant"))["code"]
        assert rig.multicam.grants == [{"device_id": "pp-screen", "device_name": "The PiPrompter's screen", "via": "kiosk"}]

    async def test_the_key_goes_with_every_request_of_ours_and_nowhere_else(self, rig, monkeypatch):
        from autocue import multicam_link
        seen = []

        async def any_(request):
            seen.append((request.path, request.headers.get("X-Multicam-Host-Key")))
            if request.path == "/api/ping":
                return web.json_response({"app": "multicam-viewer", "api": 5, "version": "x"})
            if request.path == "/api/takes":
                return web.json_response({"takes": [{"id": "t", "started": {"ts": 1000}, "ended": {"ts": 2000}}]})
            return web.json_response({})
        app = web.Application()
        app.router.add_route("*", "/{x:.*}", any_)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        url = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
        await multicam_link.status(url)
        await multicam_link.take_pictures(url, 0, 5000)
        await multicam_link.record_all(url, True)
        await multicam_link.picture(url, "a7iv")
        from autocue.recorder import Multicam as Recorder

        async def changed():
            pass
        rec = Recorder(url, lambda *a: None, changed)
        task = asyncio.create_task(rec._listen())
        await asyncio.sleep(0.3)
        task.cancel()
        await runner.cleanup()
        assert {p for p, _ in seen} >= {"/api/state", "/api/takes", "/api/takes/t/cameras", "/api/take_pictures", "/api/record_all", "/snapshot/a7iv.jpg", "/ws"}
        assert all((k is None) if p == "/api/ping" else (k == KEY) for p, k in seen)
        assert multicam_link.key_headers("http://192.168.1.5:8080") == {} and multicam_link.key_headers("http://127.0.0.1.evil.example") == {}


class TestAnOlderMulticam:
    @pytest.mark.parametrize("status", [400, 404, 405, 429, 500])
    async def test_its_pin_page_stays(self, rig, status):
        phone = await rig.Device().open()
        await phone.do("pin", pin=PIN)
        rig.multicam.status = status
        assert await phone.do("grant") == {"off": True} and len(rig.access.devices) == 1

    @pytest.mark.parametrize("key", [None, "", "short", "g" * 64])
    async def test_no_key(self, rig, key):
        path = rig.home / ".config/multicam/host.key"
        path.unlink() if key is None else path.write_text(key)
        assert await (await rig.Device().open()).do("grant") == {"off": True}


class TestPhonesTurnedOffInMulticam:
    async def test_no_code_no_pin_and_it_says_so(self, rig):
        phone, second = await rig.Device().open(), await rig.Device().open()
        await phone.do("pin", pin=PIN)
        rig.multicam.on = False
        assert await phone.do("grant") == {"closed": True}
        for _ in range(8):                      # and none of these counts as a wrong PIN
            assert "turned off in multicam" in (await second.do("pin", status=409, pin=PIN))["error"]
        async with phone.http.get(phone.base + "/multicam", headers=phone.headers) as r:
            text = await r.text()
            assert json.loads(text)["phones"] is False
        rig.multicam.on = True
        async with phone.http.get(phone.base + "/multicam", headers=phone.headers) as r:
            text = await r.text()
            assert json.loads(text)["phones"] is True and PIN not in text


class TestThePages:
    def test_a_name_is_never_drawn_as_html(self):
        card = (STATIC / "camera-access.js").read_text(encoding="utf-8")
        assert "innerHTML" not in card and "say.textContent" in card
        assert "dvRow({ name: x.name" in REMOTE and "mxFact(`${x.name} is asking`" in GLASS

    def test_a_code_goes_to_multicams_own_address_only(self):
        at = REMOTE.index("type: 'multicam-grant'")
        assert REMOTE[at:at + 80].startswith("type: 'multicam-grant', code: d.code }, at)")
        assert "?grant=" not in REMOTE and "?grant=" not in GLASS

    def test_the_number_comes_first_on_the_card(self):
        assert "say.textContent = `${a.number}: " in (STATIC / "camera-access.js").read_text(encoding="utf-8")

    def test_both_pages_ask_for_a_code_the_same_way_and_give_it_to_multicams_address(self):
        for page in (GLASS, REMOTE):
            assert page.count("await access.post({ do: 'grant' })") == 1 and "const access = CameraAccess(" in page
        at = GLASS.index("type: 'multicam-grant', code")
        assert GLASS[at:at + 60].startswith("type: 'multicam-grant', code: d.code }, origin)")

    @pytest.mark.skipif(NODE is None, reason="needs node")
    @pytest.mark.parametrize("ua, touch, name", [
        ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X)", 5, "iPhone"), ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)", 5, "iPad"),
        ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)", 0, "Mac"), ("Mozilla/5.0 (Windows NT 10.0; Win64; x64)", 10, "Windows computer"),
        ("Mozilla/5.0 (Linux; Android 10; K) Chrome/130 Mobile Safari", 5, "Android phone"),
        ("Mozilla/5.0 (Linux; Android 14; Pixel 9 Build/UP1A) Mobile", 5, "Pixel 9")])
    def test_what_a_device_calls_itself(self, ua, touch, name):
        js = (STATIC / "camera-access.js").read_text(encoding="utf-8") + \
            f"\nObject.defineProperty(globalThis, 'navigator', {{ value: {{ userAgent: {json.dumps(ua)}, maxTouchPoints: {touch} }} }}); console.log(deviceName());"
        done = subprocess.run([NODE, "-"], input=js, capture_output=True, text=True, encoding="utf-8", timeout=60)
        assert done.stdout.strip() == name, done.stderr


class TestFromAway:
    """Through the internet entrance, with its PIN: what was filmed is never deleted from there (remote_access.AT_HOME_ONLY)."""

    async def test_a_session_is_not_deleted_over_the_internet(self, rig, monkeypatch):
        deleted = []

        async def put(stamp, *_a):
            deleted.append(stamp)
        monkeypatch.setattr(rig.server.bin, "put_recording", put)
        monkeypatch.setattr(rig.server.line_check, "read_recording", lambda stamp: {"name": "x"})
        away = rig.Device(port=rig.public, cookies={"autocue_pin": rig.server.gate.token})
        ws = await away.screen()
        await ws.send_json({"type": "delete_recording", "stamp": "2026-12-25_10-00-00"})
        while (said := await ws.receive_json(timeout=5))["type"] != "recorder_warning":
            pass
        assert "same network" in said["message"] and deleted == []
        await ws.close()
        home = await rig.Device(own=True).screen()
        await home.send_json({"type": "delete_recording", "stamp": "2026-12-25_10-00-00"})
        for _ in range(50):
            if deleted:
                break
            await asyncio.sleep(0.05)
        assert deleted == ["2026-12-25_10-00-00"]
        await home.close()

    async def test_the_wifi_inbox_is_not_emptied_over_the_internet(self, rig):
        away = rig.Device(port=rig.public, cookies={"autocue_pin": rig.server.gate.token})
        async with away.http.post(away.base + "/footage/wifi", json={"do": "clear"}, headers=away.headers) as r:
            assert r.status == 403 and "same network" in (await r.json())["error"]
