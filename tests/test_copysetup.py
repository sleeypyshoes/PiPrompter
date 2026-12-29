"""Copy my setup (copysetup.py): what goes along to another of the person's devices, with its keys, and what stays."""

import json

import pytest
from aiohttp.test_utils import TestClient, TestServer

from autocue import config as settings
from autocue import copysetup, director, online
from autocue.cloud import Drive
from autocue.server import WebServer

HERE = {"Host": "127.0.0.1"}
CLAUDE, SPEECH, AUPHONIC = "sk-ant-" + "c" * 30, "a" * 32, "u" * 32
CLIENT = {"id": "mine.apps.googleusercontent.com", "secret": "GOCSPX-" + "s" * 20}


def device(tmp_path, name):
    """A prompter with sign-in files of its own."""
    home = tmp_path / name
    home.mkdir()
    web_server = WebServer(takes_dir=str(home / "takes"), samples_dir=str(home / "samples"))
    web_server.delivery.config, web_server.delivery.client = home / "rclone.conf", home / "client"
    web_server.online.key_file, web_server.enhancing.service.key_file = home / "speech", home / "auphonic"
    web_server.line_check.director.key_file = home / "claude"
    web_server.home = home
    return web_server


@pytest.fixture
def two(tmp_path, monkeypatch):
    """The device that is set up and a new one, each with a settings file of its own (`at` says whose is used)."""
    at = {"file": tmp_path / "pi.yaml"}
    monkeypatch.setattr(settings, "get_config_path", lambda: at["file"])
    pi = device(tmp_path, "pi")
    at["file"] = tmp_path / "pc.yaml"
    pc = device(tmp_path, "pc")

    def use(which):
        at["file"] = tmp_path / f"{which}.yaml"
    use("pi")
    return pi, pc, use


def sign_in(web_server):
    web_server.delivery.save_client(CLIENT["id"], CLIENT["secret"])
    web_server.delivery._write_config(CLIENT, {"access_token": "pass-of-the-hour", "refresh_token": "kept-for-good", "expires_in": 3600})
    online.save_key(SPEECH, web_server.online.key_file)
    online.save_key(AUPHONIC, web_server.enhancing.service.key_file)
    director.save_key(CLAUDE, web_server.line_check.director.key_file)


class TestCopying:
    async def test_after_filming_and_the_accounts_come_along(self, two):
        """Verify a new device sends to the same Drive, signed in, and has every key."""
        pi, pc, use = two
        sign_in(pi)
        pi.delivery.configure({"destination": "drive", "folder": "Shoots", "emails": ["a@b.uk"]})
        config = settings.load_config()
        config["online"] = {"enabled": True, "region": "eu", "names": ["Suhail"]}
        settings.save_config(config)
        said = json.loads(json.dumps(copysetup.give(pi)))
        use("pc")
        await copysetup.take(pc, said)
        assert pc.delivery.settings["destination"] == "drive" and pc.delivery.settings["folder"] == "Shoots"
        assert pc.delivery.signed_in() and Drive(pc.delivery.config, pc.delivery.client)._refresh() == "kept-for-good"
        assert online.load_key(pc.online.key_file) == SPEECH and pc.online.settings["region"] == "eu" and pc.online.settings["enabled"]
        assert online.load_key(pc.enhancing.service.key_file) == AUPHONIC and director.load_key(pc.line_check.director.key_file) == CLAUDE
        assert settings.load_config()["delivery"]["folder"] == "Shoots" and settings.load_config()["online"].get("names") != ["Suhail"]
        assert copysetup.give(pc) == said, "what came is what would go on to a third"

    def test_the_pass_of_the_hour_stays(self, two):
        """Verify that Google's short pass isn't copied, so what is copied is the same each time it is asked for."""
        pi, _, _ = two
        sign_in(pi)
        said = copysetup.give(pi)
        pi.delivery._write_config(CLIENT, {"access_token": "another-pass", "refresh_token": "kept-for-good", "expires_in": 3600})
        assert copysetup.give(pi) == said and "pass" not in json.dumps(said["accounts"]["drive"])

    async def test_without_accounts_no_key_is_in_it(self, two):
        """Verify that leaving the accounts out leaves every key out, and that those on the other device stay."""
        pi, pc, use = two
        sign_in(pi)
        said = copysetup.give(pi, accounts=False)
        assert "accounts" not in said and not any(k in json.dumps(said) for k in (CLAUDE, SPEECH, AUPHONIC, "kept-for-good", CLIENT["secret"]))
        sign_in(pc)
        use("pc")
        await copysetup.take(pc, said)
        assert pc.delivery.signed_in() and director.key_saved(pc.line_check.director.key_file)

    async def test_what_is_about_this_device_stays(self, two):
        """Verify that the computer it sends to and the cameras' Wi-Fi inbox are left as they are."""
        pi, pc, use = two
        use("pc")
        settings.save_config({**settings.load_config(), "handover": {"on": True, "to": "edit-pc"}, "footage": {"ftp": True, "card": False}})
        use("pi")
        settings.save_config({**settings.load_config(), "handover": {"on": False, "to": "laptop"}, "footage": {"ftp": False, "card": True}})
        said = copysetup.give(pi)
        use("pc")
        await copysetup.take(pc, said)
        now = settings.load_config()
        assert now["handover"]["to"] == "edit-pc" and now["handover"]["on"] is False
        assert now["footage"]["ftp"] is True and now["footage"]["card"] is True

    async def test_old_shoots_do_not_start_by_themselves(self, two):
        """Verify that when the copy turns something automatic on, it counts from now."""
        pi, pc, use = two
        use("pc")
        pc.footage.configure({"auto": False})
        pc.footage.since = 5.0
        await copysetup.take(pc, copysetup.give(pi))
        assert settings.load_config()["footage"]["since"] > 1e9


class TestTakingOff:
    async def test_the_accounts_are_signed_out_and_their_keys_deleted(self, two):
        """Verify that a device that is hired out has no key left in any file, and is otherwise as it was."""
        pi, _, _ = two
        sign_in(pi)
        pi.delivery.configure({"destination": "drive"})
        await copysetup.take(pi, {"version": 1, "accounts": dict.fromkeys(copysetup.ACCOUNTS)})
        assert [p.name for p in pi.home.iterdir() if p.is_file()] == []
        assert not pi.delivery.signed_in() and not pi.online.settings["enabled"] and pi.delivery.settings["destination"] == "drive"


class TestNonsense:
    @pytest.mark.parametrize("bad", [
        {}, {"version": 2}, {"version": 1, "after": []}, {"version": 1, "accounts": {"claude": "x"}},
        {"version": 1, "accounts": {"claude": {"key": "not one of theirs, at all"}}}, {"version": 1, "accounts": {"assemblyai": {"key": SPEECH, "region": "mars"}}},
        {"version": 1, "accounts": {"drive": {"id": CLIENT["id"]}}},
        {"version": 1, "accounts": {"auphonic": {"key": AUPHONIC}, "drive": {**CLIENT, "refresh": "x\n[other]\ntype = local"}}}])
    async def test_nothing_is_changed(self, two, bad):
        """Verify that what makes no sense is refused before any of it is put in."""
        pi, _, _ = two
        sign_in(pi)
        before = copysetup.give(pi)
        with pytest.raises(ValueError):
            await copysetup.take(pi, bad)
        assert copysetup.give(pi) == before


class TestWhoMayAsk:
    async def test_only_studio_on_this_computer(self, two):
        """Verify that no page and no other name gets a key, and that Studio does."""
        pi, _, _ = two
        sign_in(pi)
        async with TestClient(TestServer(pi.app, host="127.0.0.1")) as client:
            for headers in ({"Origin": "http://127.0.0.1:8070"}, {"Host": "evil.example"}):
                for what in ("give", "take"):
                    r = await client.post(f"/copy-setup/{what}", json={"accounts": True}, headers=headers)
                    assert r.status in (401, 403) and CLAUDE not in await r.text()
            r = await client.post("/copy-setup/give", json={"accounts": True}, headers=HERE)
            assert r.status == 200 and (await r.json())["accounts"]["claude"]["key"] == CLAUDE
            assert "accounts" not in await (await client.post("/copy-setup/give", json={}, headers=HERE)).json()
            assert (await client.post("/copy-setup/take", json={"version": 9}, headers=HERE)).status == 400
            assert (await client.post("/copy-setup/take", json=[], headers=HERE)).status == 400
