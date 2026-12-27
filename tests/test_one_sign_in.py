"""
One sign-in for the suite's apps on a computer (autocue/signin.py), as the prompter uses it: what another app let in
or removed counts here, what was let in before the list was shared stays in, and nothing more than that gets in.
The file itself is the same as multicam's, which tests it too (tests/test_signin.py there).
"""

import asyncio
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import autocue.camera_access as access_mod
from autocue import multicam_link
from autocue.camera_access import OLD_COOKIE, CameraAccess
from autocue.signin import COOKIE, DEVICES, PIN, SignIns, hash_of, new_token
from autocue.suite import shared_folder

from .test_camera_access import rig  # noqa: F401 - the real server on two ports

SERVER = SimpleNamespace(gate=None, multicam_url="")


def shared():
    """The list as another app of the suite has it."""
    return SignIns(shared_folder())


async def status(device, path="/api/suite"):
    async with device.http.get(device.base + path, headers=device.headers, allow_redirects=False) as r:
        return r.status


class TestLetInByAnother:
    async def test_in_here_too_and_out_at_once_when_it_removes(self, rig, monkeypatch):  # noqa: F811
        """A device multicam let in needs nothing more here. Once multicam removes it, its open socket ends as well."""
        monkeypatch.setattr(access_mod, "LOOKS", 0.05)
        token = new_token()
        phone = rig.Device(cookies={COOKIE: token})
        assert await status(phone) == 401
        row = shared().add(hash_of(token), "iPad", "pin")
        assert await status(phone) == 200 and (await phone.look())["devices"][0]["name"] == "iPad"
        ws = await phone.screen()
        shared().remove(row["id"])
        async with asyncio.timeout(5):
            while not ws.closed:
                await ws.receive()
        assert await status(phone) == 401

    async def test_allowed_here_is_on_the_shared_list(self, rig):  # noqa: F811
        """Allow on the prompter's screen puts the device on the list the others read, by its hash only."""
        phone, glass = await rig.Device().open(), rig.Device(own=True)
        await phone.do("ask", name="Pixel")
        await glass.do("allow", id=rig.access.asking[0]["id"])
        row = shared().find(phone.cookies[COOKIE])
        assert row["name"] == "Pixel" and row["via"] == "allowed" and phone.cookies[COOKIE] not in (shared_folder() / DEVICES).read_text(encoding="utf-8")

    async def test_the_internet_entrance_stays_shut(self, rig):  # noqa: F811
        """Being let in at home opens nothing there: it has its own PIN, and the shared one isn't it."""
        shared().set_pin("0427")
        token = new_token()
        shared().add(hash_of(token), "iPad", "pin")
        away = rig.Device(port=rig.public, cookies={COOKIE: token})
        for path in ("/api/suite", "/remote", "/", "/ws", "/cams", "/camera-access"):
            assert await status(away, path) in (302, 401), path
        async with away.http.get(away.base + "/remote", headers=away.headers, allow_redirects=False) as r:
            assert r.headers["Location"] == "/pin"
        async with away.http.post(away.base + "/pin", data={"pin": "0427"}, headers=away.headers) as r:
            assert r.status == 403


class TestThePin:
    async def test_the_shared_one_is_asked_of_nobody_else(self, rig):  # noqa: F811
        """With a shared PIN multicam isn't asked, so it can't take the prompter's question for a device of its own."""
        shared().set_pin("0427")
        phone = await rig.Device().open()
        assert "isn't right" in (await phone.do("pin", status=403, pin="1111"))["error"]
        assert (await phone.do("pin", pin="0427"))["me"] == "allowed"
        assert rig.multicam.logins == 0 and shared().find(phone.cookies[COOKIE])["via"] == "pin"

    async def test_wrong_ones_are_limited(self, rig):  # noqa: F811
        """After five even the right one waits."""
        shared().set_pin("0427")
        phone = await rig.Device().open()
        for _ in range(access_mod.PIN_TRIES[0]):
            await phone.do("pin", status=403, pin="1111")
        await phone.do("pin", status=429, pin="0427")

    async def test_a_damaged_one_lets_nobody_in(self, rig):  # noqa: F811
        """No falling back to an older PIN that somebody may have changed on purpose."""
        shared().set_pin("0427")
        (shared_folder() / PIN).write_text("{", encoding="utf-8")
        phone = await rig.Device().open()
        await phone.do("pin", status=409, pin="0427")
        assert rig.multicam.logins == 0

    async def test_changing_it_signs_out(self, rig):  # noqa: F811
        """A PIN changed in multicam puts every remote out."""
        shared().set_pin("0427")
        phone = await rig.Device().open()
        await phone.do("pin", pin="0427")
        shared().set_pin("0428")
        assert await status(phone) == 401


class TestMovingOver:
    ROW = {"id": "pp-1", "hash": hash_of("k" * 43), "name": "iPhone", "added": 1.7e9, "seen": 1.7e9, "again": False}

    def older(self, tmp_path, *rows):
        path = tmp_path / "list.json"
        path.write_text(json.dumps({"devices": list(rows)}), encoding="utf-8")
        return path

    def test_devices_stay_in_and_phone_cameras_stay_here(self, tmp_path):
        """A phone camera's key only follows the script here. Another app would take it for a whole device, so it isn't shared."""
        path = self.older(tmp_path, self.ROW, {**self.ROW, "id": "pp-2", "hash": hash_of("c" * 43), "camera": "phone-1"})
        access = CameraAccess(SERVER, path)
        assert access.device(self.ROW["hash"])["name"] == "iPhone" and [d["id"] for d in shared().rows()] == ["pp-1"]
        assert [d["id"] for d in access.phones] == ["pp-2"] and access.device(hash_of("c" * 43)) is None
        # what an older version reads, should it be put back
        kept = json.loads(path.read_text(encoding="utf-8"))["devices"]
        assert [set(d) >= {"id", "hash", "name", "added", "seen"} for d in kept] == [True, True]
        if os.name == "posix":
            assert path.stat().st_mode & 0o777 == 0o600

    def test_only_once(self, tmp_path):
        """A shared list that goes missing afterwards lets nobody in, and isn't filled from the old one."""
        path = self.older(tmp_path, self.ROW)
        CameraAccess(SERVER, path)
        (shared_folder() / DEVICES).unlink()
        again = CameraAccess(SERVER, path)
        assert again.device(self.ROW["hash"]) is None and not (shared_folder() / DEVICES).exists()
        with pytest.raises(OSError):
            again._allow("a" * 64, "Other")
        again._allow("a" * 64, "Other", here=True)          # a person at the computer itself puts it right
        assert again.device("a" * 64)

    async def test_the_old_cookie_becomes_the_shared_one(self, rig):  # noqa: F811
        """The same key under the suite's name, so nobody is asked to come in again."""
        key = new_token()
        shared().add(hash_of(key), "iPhone", "allowed")
        phone = rig.Device(cookies={OLD_COOKIE: key})
        assert await status(phone) == 200
        await phone.open()
        assert phone.cookies[COOKIE] == key

    async def test_one_multicam_let_in_before_is_known_by_that_cookie(self, rig):  # noqa: F811
        """And a stranger can't pick what its cookie is called."""
        shared().add(hash_of("g.abc"), "iPhone", "allowed")
        assert await status(rig.Device(cookies={"multicam_pin": "g.abc"})) == 200
        assert await status(rig.Device(cookies={"multicam_pin": "g.abd"})) == 401

    def test_two_sign_ins_of_one_device_show_once(self, tmp_path):
        """Multicam had a cookie of its own for the same phone: one line in the list, and Remove takes both."""
        access = CameraAccess(SimpleNamespace(gate=None, multicam_url="", is_prompting=False, free=SimpleNamespace(on=False)), self.older(tmp_path, self.ROW))
        now = round(time.time() * 1000)
        shared().move_in([{"id": "pp-1", "name": "iPhone", "token_sha256": hash_of("g.abc"), "via": "allowed", "added": now, "seen": now}])
        access.own_screen = lambda request: True
        out = access.state(SimpleNamespace(cookies={}))
        assert len(access.devices) == 2 and [d["id"] for d in out["devices"]] == ["pp-1"]
        assert access.signins.remove("pp-1") and not access.devices


class TestMulticamsCode:
    async def test_it_opens_multicam_once_the_device_is_in(self, rig):  # noqa: F811
        """A stranger is shown the asking page; one that is in goes on to multicam at the address it used."""
        phone = await rig.Device().open()
        async with phone.http.get(phone.base + "/cams", headers=phone.headers, allow_redirects=False) as r:
            assert r.status == 200 and "Ask to come in" in await r.text()
        shared().set_pin("0427")
        await phone.do("pin", pin="0427")
        async with phone.http.get(phone.base + "/cams", headers=phone.headers, allow_redirects=False) as r:
            assert r.status == 302 and r.headers["Location"] == f"http://prompter.test:{multicam_link.port_of(rig.server.multicam_url)}/"

    async def test_from_the_internet_it_is_the_remote(self, rig):  # noqa: F811
        """Only the prompter is reached that way."""
        away = rig.Device(port=rig.public, cookies={"autocue_pin": rig.server.gate.token})
        async with away.http.get(away.base + "/cams", headers=away.headers, allow_redirects=False) as r:
            assert r.status == 302 and r.headers["Location"] == "/remote"

    async def test_the_ping_says_where_to_ask(self, rig):  # noqa: F811
        """Multicam's PIN page offers it, but not where the prompter can only be reached from its own computer."""
        glass = rig.Device(own=True)

        async def ping():
            async with glass.http.get(glass.base + "/api/ping", headers=glass.headers) as r:
                return await r.json()
        rig.server.host = "0.0.0.0"
        assert (await ping())["let_in"] == "/cams"
        rig.server.host = "127.0.0.1"
        assert "let_in" not in await ping()

    def test_one_code_and_the_pin_beside_it(self):
        """The ready screen has one code, for the remote, which has the cameras in it. The PIN is a button beside it, and isn't in the page until pressed."""
        page = (Path(access_mod.__file__).parent / "static" / "index.html").read_text(encoding="utf-8")
        foot = page[page.index('<div id="sb-remote">'):page.index('<div id="sb-review"')]
        assert foot.count('class="sb-code"') == 1
        assert foot.index('id="sb-qr"') < foot.index('<button class="sb-btn" id="sb-pin" onclick="pinButton(true)" hidden>')
        assert "const SHOWN = 60;" in (Path(access_mod.__file__).parent / "static" / "add-device.js").read_text(encoding="utf-8")


class TestNoPin:
    """The suite's switch, security.json: anyone on the same network is in."""

    @pytest.fixture(autouse=True)
    def _name(self, monkeypatch):
        """The rig's name for the prompter is one of this computer's own."""
        monkeypatch.setattr(access_mod.socket, "gethostname", lambda: "prompter.test")

    async def test_all_on_the_network_are_in(self, rig):  # noqa: F811
        """Turned off in multicam, it is off here: pages, requests, sockets and the cameras. Others can't frame the page."""
        phone = rig.Device()
        assert await status(phone) == 401 and await status(phone, "/practice") == 401
        shared().need(False)
        assert await status(phone) == 200 and await status(phone, "/practice") == 200 and await status(phone, "/cameras-page/picture/none") != 403
        await (await phone.screen()).close()
        async with phone.http.get(phone.base + "/remote", headers=phone.headers) as r:
            assert "Ask to come in" not in await r.text() and r.headers["Content-Security-Policy"] == "frame-ancestors 'self' http://prompter.test:*"
        async with phone.http.get(phone.base + "/cams", headers=phone.headers, allow_redirects=False) as r:
            assert r.status == 302

    async def test_but_not_the_internet_nor_another_name(self, rig):  # noqa: F811
        """The internet entrance keeps its own PIN. A website that points its name here, and a request passed on, stay out."""
        shared().need(False)
        away = rig.Device(port=rig.public)
        for path in ("/api/suite", "/ws", "/remote", "/practice", "/camera-access"):
            assert await status(away, path) in (302, 401), path
        phone = rig.Device()
        async with phone.http.get(phone.base + "/api/suite", headers={**phone.headers, "X-Forwarded-For": "1.2.3.4"}) as r:
            assert r.status == 401
        phone.host = "evil.example"
        assert await status(phone) == 401

    async def test_who_may_turn_it(self, rig):  # noqa: F811
        """The own screen and a device that was let in. Not one that is only on the network, nor one from the internet."""
        shared().set_pin("0427")
        phone, stranger, away, glass = await rig.Device().open(), await rig.Device().open(), rig.Device(), rig.Device(own=True)
        await phone.do("pin", pin="0427")
        away.cookies[COOKIE] = new_token()
        shared().add(hash_of(away.cookies[COOKIE]), "Away", "internet")
        await stranger.do("door", status=403, on=False)
        await away.do("door", status=403, on=False)
        public = rig.Device(port=rig.public, cookies={**phone.cookies, "autocue_pin": rig.server.gate.token})
        await public.do("door", status=403, on=False)
        assert (await phone.look())["pin"] == "0427" and "pin" not in await away.look()
        assert (await phone.do("door", on=False))["on"] is False and not shared().needed()
        said = await stranger.look()
        assert said["open"] and not said["shut"] and not {"devices", "pin", "turn"} & set(said)
        for what in ("allow", "remove", "door"):
            await stranger.do(what, status=403, on=True, id="x")
        await glass.do("door", status=400, on="yes")
        assert (await glass.do("door", on=True))["on"] is True and await status(stranger) == 401 and await status(phone) == 200

    async def test_on_again_in_another_app_ends_open_sockets(self, rig, monkeypatch):  # noqa: F811
        """Of those that were never let in."""
        monkeypatch.setattr(access_mod, "LOOKS", 0.05)
        shared().set_pin("0427")
        phone = await rig.Device().open()
        await phone.do("pin", pin="0427")
        shared().need(False)
        ws, kept = await rig.Device().screen(), await phone.screen()
        shared().need(True)
        async with asyncio.timeout(5):
            while not ws.closed:
                await ws.receive()
        assert not kept.closed

    async def test_the_older_setting_still_counts(self, rig, monkeypatch):  # noqa: F811
        """`device_access` off opened the PiPrompter alone. On, it is put right."""
        saved = []
        monkeypatch.setattr(access_mod, "save_config", lambda c: saved.append(c["device_access"]) or True)
        rig.access.on = False
        assert await status(rig.Device()) == 200 and shared().needed()
        await rig.Device(own=True).do("door", on=True)
        assert await status(rig.Device()) == 401 and saved == [{"on": True}]

    def test_a_new_computer_starts_open_and_an_update_does_not(self, tmp_path, monkeypatch):
        """Anything an earlier version left keeps it as it was."""
        monkeypatch.setattr(access_mod.Path, "home", lambda: tmp_path)
        monkeypatch.chdir(tmp_path)
        (tmp_path / ".autocue.yaml").write_text("port: 8000\n")
        access_mod.begin()
        assert shared().needed()
        (tmp_path / ".autocue.yaml").unlink()
        access_mod.begin()
        assert not shared().needed()

    def test_the_remotes_buttons_ask_twice(self):
        """Remove and Turn off are armed first. The remote called a function that isn't there, so Remove did nothing."""
        page = (Path(access_mod.__file__).parent / "static" / "remote.html").read_text(encoding="utf-8")
        assert "function armed(key, redraw)" in page and "!armed('cam:'" in page and "!armed('door'" in page and " arm(" not in page and "!arm(" not in page
