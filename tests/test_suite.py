"""PiPrompter in the GORILLAGEAR Studio suite: its manifest, its two small files and its ping (suite.py)."""

import json
import os
import time
from pathlib import Path

import pytest

from autocue import __version__, suite
from autocue.conform import pull
from autocue.linecheck import LineCheck

from .test_camera_access import rig  # noqa: F401 - the real server, and devices that are not its own screen

ROOT = Path(__file__).parent.parent


@pytest.fixture
def studio(tmp_path, monkeypatch):
    monkeypatch.setenv("GORILLAGEAR_STUDIO_DIR", str(tmp_path / "Studio"))
    return tmp_path / "Studio"


class TestTheManifest:
    def test_the_repo_and_the_app_have_the_same_one_with_this_version(self):
        repo, app = (json.loads(p.read_text(encoding="utf-8")) for p in (ROOT / "suite-app.json", suite.MANIFEST))
        assert repo == app == suite.manifest()
        assert (app["suite"], app["id"], app["kind"], app["version"], app["api"]) == (1, "piprompter", "app", __version__, suite.API)
        assert app["runs_on"] == ["pi", "windows", "mac"]   # what it has been released for, and no more

    def test_it_goes_with_the_installed_app(self):
        assert "suite-app.json" in (ROOT / "pyproject.toml").read_text(encoding="utf-8")


class TestTheSharedFolder:
    @pytest.mark.parametrize("system, inside", [
        ("win32", "GorillaGear/Studio"), ("darwin", "Library/Application Support/GorillaGear/Studio"), ("linux", ".local/share/gorillagear/studio")])
    def test_where_it_is(self, system, inside, tmp_path, monkeypatch):
        monkeypatch.delenv("GORILLAGEAR_STUDIO_DIR")
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
        monkeypatch.setattr(suite.sys, "platform", system)
        monkeypatch.setattr(suite.Path, "home", lambda: tmp_path)
        assert suite.shared_folder() == tmp_path / inside

    def test_installed_and_running_are_written_at_the_start_and_running_goes_at_the_end(self, studio):
        here = suite.Presence(["C:\\PiPrompter.exe"])
        here.opened(8123)
        app = json.loads((studio / "apps/piprompter.json").read_text(encoding="utf-8"))
        assert app.pop("launch") == ["C:\\PiPrompter.exe"] and app.pop("installed_at") and app == suite.manifest()
        assert json.loads((studio / "running/piprompter.json").read_text()) == {"port": 8123, "pid": os.getpid()}
        here.closed()
        assert not (studio / "running/piprompter.json").exists() and (studio / "apps/piprompter.json").exists()

    def test_when_it_was_installed_stays_until_the_version_changes(self, studio):
        here = suite.Presence([])
        here.opened(8000)
        path = studio / "apps/piprompter.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), "installed_at": "before"}))
        here.opened(8000)
        assert json.loads(path.read_text())["installed_at"] == "before"
        path.write_text(json.dumps({**json.loads(path.read_text()), "version": "0.1"}))
        here.opened(8000)
        assert json.loads(path.read_text())["installed_at"] != "before"

    def test_another_copys_running_file_is_left(self, studio):
        here = suite.Presence(None)
        here.opened(8000)
        assert not (studio / "apps").exists()           # run from its source: not said to be installed
        (studio / "running/piprompter.json").write_text(json.dumps({"port": 8000, "pid": -5}))
        here.closed()
        assert (studio / "running/piprompter.json").exists()

    def test_a_folder_that_cannot_be_written_stops_nothing(self, studio, capsys):
        studio.write_text("a file is in the way")
        here = suite.Presence([])
        here.opened(8000)
        here.closed()
        assert "couldn't write" in capsys.readouterr().out


class TestThePing:
    async def test_a_device_that_is_not_in_is_answered_without_the_process_id(self, rig):  # noqa: F811
        own, stranger = await rig.Device(own=True).open(), rig.Device()
        async with own.http.get(own.base + "/api/ping", headers=own.headers) as r:
            said = await r.json()
        assert said["pid"] == os.getpid() and (said["app"], said["id"], said["suite"]) == ("piprompter", "piprompter", 1)
        assert abs(said["ts"] - time.time() * 1000) < 5000 and said["machine"] == suite.machine() and said["busy"] == [] and said["machine_kind"] in ("pi", "windows", "mac", "linux")
        async with stranger.http.get(stranger.base + "/api/ping", headers=stranger.headers) as r:
            told = await r.json()
            assert r.status == 200 and "pid" not in told and told["app"] == "piprompter"
        async with stranger.http.get(stranger.base + "/api/suite", headers=stranger.headers) as r:
            assert r.status == 401
        async with own.http.get(own.base + "/api/suite", headers=own.headers) as r:
            assert await r.json() == suite.manifest()

    async def test_the_internet_entrance_still_asks_for_its_pin_first(self, rig):  # noqa: F811
        outside = rig.Device(port=rig.public)
        async with outside.http.get(outside.base + "/api/ping", headers=outside.headers, allow_redirects=False) as r:
            assert r.status != 200 or "piprompter" not in await r.text()

    @pytest.mark.parametrize("answers, is_one", [
        ({"/api/ping": {"app": "piprompter"}}, True), ({"/api/ping": {"app": "multicam-viewer"}, "/handover": {"sessions": []}}, False),
        ({"/handover": {"sessions": []}}, True), ({}, False)])      # one from before the ping, and nothing at all
    def test_the_computer_helper_knows_a_prompter_by_it_and_still_an_older_one(self, answers, is_one, monkeypatch):
        import io
        import urllib.error

        def opened(url, timeout=0):
            path = url[len("http://x:8000"):]
            if path not in answers:
                raise urllib.error.HTTPError(url, 404, "", {}, io.BytesIO(b"404"))
            return io.BytesIO(json.dumps(answers[path]).encode())
        monkeypatch.setattr(pull.urllib.request, "urlopen", opened)
        assert pull.answers("http://x:8000") is is_one


class TestTheLog:
    async def test_no_word_of_the_script_or_of_what_was_said_is_in_it(self, tmp_path, capsys):
        async def notify(_message):
            pass
        check = LineCheck.__new__(LineCheck)
        check.notify, check._save = notify, lambda: None
        import autocue.linecheck as linecheck
        original, linecheck.public = linecheck.public, dict
        try:
            await check._publish({"falseStart": False, "take": 2, "sentence": 4, "text": "Secret words", "heard": "secret words indeed"})
        finally:
            linecheck.public = original
        said = capsys.readouterr().out
        assert "take 2 of line 5, 3 words heard" in said and "ecret" not in said


class TestTheWords:
    """One word for one thing: what PiPrompter shows says "session" and "read"; the names in code and files stay."""

    @staticmethod
    def page(name):
        return (Path(suite.__file__).parent / "static" / name).read_text(encoding="utf-8")

    def test_the_menus(self):
        remote, prompter = self.page("remote.html"), self.page("index.html")
        for page in (remote, prompter):
            assert "Delete recording" not in page and "Recording deleted" not in page and "Session deleted" in page
        assert "Scripts and sessions" in remote and "Hide the reads" in remote and "Hide the reads" in prompter
        assert "● recording" in remote and "Cameras recording" in remote           # what a camera is doing keeps its word

    def test_what_other_programs_read_keeps_its_name(self):
        remote = self.page("remote.html")
        assert "fetch('/recordings')" in remote and "type: 'use_take'" in remote and "type: 'delete_recording'" in remote
