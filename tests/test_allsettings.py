"""Every setting in one list, for an AI (allsettings.py): each can be read, changed through the screens' own routes, and refused in words."""

import re
from pathlib import Path

import pytest

from autocue import allsettings
from tests.test_recorder import Request, body
from tests.test_recorder import server as server  # noqa: F401 - the fixture


@pytest.fixture(autouse=True)
def kept(server, monkeypatch):  # noqa: F811
    """The settings file is the pretend one here too, with what a real one always has."""
    server.saved.update(tracking={}, display={})
    monkeypatch.setattr(allsettings, "load_config", lambda: server.saved)


REMOTE = (Path(__file__).parent.parent / "src" / "autocue" / "static" / "remote.html").read_text(encoding="utf-8")


async def change(server, id_, value):
    answer = await server.assist._handle_settings_save(Request({"id": id_, "value": value}))
    return answer.status, body(answer)


def another(setting, now):
    """A value it isn't at."""
    if setting.may is bool:
        return not now
    if isinstance(setting.may, tuple):
        return setting.may[0] if now != setting.may[0] else setting.may[1]
    if isinstance(setting.may, dict):
        return next(v for v in setting.may if v not in (now, "custom"))
    return {"colour": "#123456"}.get(setting.may, "Shed")


class TestEverySetting:
    async def test_the_list(self, server):  # noqa: F811
        """Each has a name, what it does, how it stands and what it may be; ids are used once; no key is in it."""
        got = body(await server.assist._handle_settings(None))
        ids = [x["id"] for x in got["settings"]]
        assert len(ids) == len(set(ids)) > 60 and "PIN" not in str(ids) and "set_microphone" in got["not_here"]
        for x in got["settings"]:
            assert x["name"] and x["does"] and x["where"] and ("kind" in x or "choices" in x or "from" in x), x
        said = next(x for x in got["settings"] if x["id"] == "what_was_said")
        assert said["value"] is False and "What was said" in said["does"]

    @pytest.mark.parametrize("setting", [x for x in allsettings.SETTINGS if x.id not in ("sound_profile", "share_with", "accurate_here")], ids=lambda x: x.id)
    async def test_each_can_be_changed(self, server, setting, monkeypatch):  # noqa: F811
        """It says the new value afterwards, and what it was."""
        monkeypatch.setattr(allsettings.suite, "on_computer", lambda: False)
        was = setting.read(server)
        to = another(setting, was)
        status, got = await change(server, setting.id, to)
        assert status == 200 and got["value"] == to and got["was"] == was, got

    async def test_what_it_may_not_be(self, server):  # noqa: F811
        """Refused in words, and nothing is changed."""
        for id_, value, why in (("text_size", 500, "from 24 to 120"), ("mirror", "yes", "true or false"), ("text_colour", "red", "#ffffff"), ("records", "film", "video"),
                                ("bit_depth", True, "32"), ("nothing", 1, "no setting"), ("sound_profile", "Moon", "No profile"), ("drive_folder", "", "some words")):
            status, got = await change(server, id_, value)
            assert status == 409 and why in got["error"], got

    async def test_who_it_is_shared_with(self, server):  # noqa: F811
        """Emails as one line of words, and nobody."""
        assert (await change(server, "share_with", "a@example.com, b@example.com"))[1]["value"] == "a@example.com, b@example.com"
        assert server.saved["delivery"]["emails"] == ["a@example.com", "b@example.com"]
        assert (await change(server, "share_with", "nobody"))[1]["value"] == "nobody"

    async def test_not_in_the_middle_of_a_read(self, server):  # noqa: F811
        """What the screens refuse then is refused here too, in the same words."""
        server.is_prompting = True
        status, got = await change(server, "records", "audio")
        assert status == 409 and "Stop the prompter first" in got["error"]

    def test_what_can_send_something_out_says_so(self):
        """Studio asks first for these, with an AI that has to ask."""
        assert {x.id for x in allsettings.SETTINGS if x.sends} == {"after_filming", "send_to", "share_with", "they_may", "online_transcripts", "tidy_by_itself", "better_sound_online"}

    def test_the_look_is_all_there(self):
        """Every setting of the look that the remote has is in the list."""
        listed = Path(allsettings.__file__).read_text(encoding="utf-8")
        for key in set(re.findall(r'data-setting="(\w+)"', REMOTE)) - {"theme"}:      # that is Studio's
            assert f'"{key}"' in listed, key
