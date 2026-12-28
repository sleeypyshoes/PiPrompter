"""PiPrompter in the GORILLAGEAR Studio suite: its manifest, its two small files and its ping (suite.py)."""

import json
import ntpath
import os
import posixpath
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from autocue import __version__, suite
from autocue import main as main_mod
from autocue.config import load_config, save_config
from autocue.conform import pull
from autocue.linecheck import LineCheck
from autocue.safefile import locked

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


class TestStudioKnowsWhereTheSessionsAre:
    """shoots.json, the list of folders Studio looks for shoots in. PiPrompter adds its own, once."""

    @pytest.fixture
    def app(self, studio, tmp_path, monkeypatch):
        """The app as it is once its server runs, with settings that are really saved."""
        config = tmp_path / "config.yaml"
        monkeypatch.setattr(main_mod, "load_config", lambda: load_config(config))
        monkeypatch.setattr(main_mod, "save_config", lambda c: save_config(c, config))
        app = main_mod.AutocueApp(takes_dir=str(tmp_path / "takes"))
        app.server = SimpleNamespace(media_dir=str(tmp_path / "media"))
        return app

    @staticmethod
    def folders(studio):
        return json.loads((studio / "shoots.json").read_text(encoding="utf-8"))["folders"]

    @staticmethod
    def kept(media):
        """Where a prompter keeps recordings: the sessions, and the projects' own folders beside them."""
        return [str(media / "sessions"), str(media / "Projects")]

    def test_the_folder_that_holds_the_sessions_is_added(self, studio, tmp_path):
        """The first app to need the list makes it, in the form Studio reads."""
        assert suite.list_shoots(tmp_path / "media" / "sessions")
        assert json.loads((studio / "shoots.json").read_text(encoding="utf-8")) == {
            "version": 1, "projects_known": True, "folders": [str(tmp_path / "media" / "sessions")]}

    def test_a_relative_folder_is_written_in_full(self, studio, tmp_path, monkeypatch):
        """Studio passes over a folder that isn't written in full."""
        monkeypatch.chdir(tmp_path)
        assert suite.list_shoots(Path("takes/sessions"))
        assert self.folders(studio) == [str(tmp_path / "takes" / "sessions")]

    def test_what_others_put_there_stays(self, studio, tmp_path):
        """Other folders keep their order, and what this version doesn't know is kept."""
        studio.mkdir()
        (studio / "shoots.json").write_text(json.dumps({"version": 1, "folders": ["/one", "/two"], "later": {"a": 1}}))
        assert suite.list_shoots(tmp_path / "sessions")
        assert json.loads((studio / "shoots.json").read_text()) == {
            "version": 1, "projects_known": True, "folders": ["/one", "/two", str(tmp_path / "sessions")],
            "later": {"a": 1}}

    def test_studio_is_told_this_prompter_looks_where_projects_are_kept(self, studio, tmp_path):
        """Studio chooses no place for projects until the prompter has said it looks there, even with its folder listed."""
        studio.mkdir()
        own = str(tmp_path / "sessions")
        (studio / "shoots.json").write_text(json.dumps({"version": 1, "folders": [own], "projects": "/videos"}))
        assert suite.list_shoots(tmp_path / "sessions")
        assert json.loads((studio / "shoots.json").read_text()) == {
            "version": 1, "folders": [own], "projects": "/videos", "projects_known": True}
        before = (studio / "shoots.json").stat().st_mtime_ns
        assert suite.list_shoots(tmp_path / "sessions")
        assert (studio / "shoots.json").stat().st_mtime_ns == before, "it was written again with nothing to say"

    def test_another_spelling_of_it_is_not_added_again(self, studio, tmp_path):
        """A slash at the end is the same folder."""
        studio.mkdir()
        there = [str(tmp_path / "sessions") + os.sep]
        (studio / "shoots.json").write_text(json.dumps({"version": 1, "folders": there}))
        assert suite.list_shoots(tmp_path / "sessions")
        assert self.folders(studio) == there

    def test_capitals_are_one_folder_on_windows_and_a_mac_only(self, monkeypatch):
        """On Linux two folders can differ in capitals alone."""
        monkeypatch.setattr(suite.sys, "platform", "darwin")
        assert suite._spelling("/Films/Sessions") == suite._spelling("/films/sessions/")
        monkeypatch.setattr(suite.sys, "platform", "win32")
        monkeypatch.setattr(suite.os, "path", ntpath)
        assert suite._spelling("D:\\Films\\Sessions") == suite._spelling("d:/films/sessions/")
        monkeypatch.setattr(suite.sys, "platform", "linux")
        monkeypatch.setattr(suite.os, "path", posixpath)
        assert suite._spelling("/Films") != suite._spelling("/films")

    @pytest.mark.parametrize("text", [
        "[]", '{"version": 2, "folders": []}', '{"version": "1", "folders": []}',
        '{"version": 1, "folders": "/one"}', '{"version": 1, "folders": [1]}'])
    def test_one_of_another_shape_or_newer_is_left_as_it_is(self, text, studio, tmp_path):
        """Not a letter of it changes, and it isn't taken as added."""
        studio.mkdir()
        (studio / "shoots.json").write_text(text)
        assert not suite.list_shoots(tmp_path / "sessions")
        assert (studio / "shoots.json").read_text() == text

    def test_it_waits_its_turn(self, studio, tmp_path, monkeypatch):
        """While another app holds the file nothing is written, and it isn't taken as added."""
        monkeypatch.setattr(suite, "WAIT", 0.05)
        studio.mkdir()
        with locked(studio / "shoots.json"):
            assert not suite.list_shoots(tmp_path / "sessions")
        assert not (studio / "shoots.json").exists()

    @pytest.mark.parametrize("text", ['{"version": 1, "folders": ["/one"', "", "\x00\x00"])
    def test_one_that_cant_be_read_is_set_aside(self, text, studio, tmp_path):
        """With it there, no app sees any recording. What was in it is kept."""
        studio.mkdir()
        (studio / "shoots.json").write_text(text)
        assert suite.list_shoots(tmp_path / "sessions")
        assert self.folders(studio) == [str(tmp_path / "sessions")]
        assert (studio / "shoots-damaged.json").read_text() == text

    async def test_taken_off_by_the_person_it_stays_off(self, app, studio, tmp_path):
        """Studio notes what was taken off its list. It isn't put back at any start."""
        await app._list_shoots()
        kept = self.kept(tmp_path / "media")
        assert self.folders(studio) == kept
        (studio / "shoots.json").write_text(json.dumps({"version": 1, "folders": [], "removed": kept}))
        await app._list_shoots()
        assert self.folders(studio) == []

    async def test_one_taken_off_before_that_was_noted_stays_off_too(self, app, studio, tmp_path):
        """There is another folder on the list, so it wasn't lost: somebody took this one off."""
        await app._list_shoots()
        (studio / "shoots.json").write_text('{"version": 1, "folders": ["/one"]}')
        await app._list_shoots()
        assert self.folders(studio) == ["/one"]

    @pytest.mark.parametrize("text", [None, '{"version": 1, "folders": []}', "{"])
    async def test_a_list_that_lost_them_gets_them_back(self, app, studio, tmp_path, text):
        """27 Dec 2026: Studio showed no recordings at all, and the prompter never told it again."""
        await app._list_shoots()
        (studio / "shoots.json").unlink()
        if text is not None:
            (studio / "shoots.json").write_text(text)
        await app._list_shoots()
        assert self.folders(studio) == self.kept(tmp_path / "media")

    async def test_sessions_kept_somewhere_else_are_added_too(self, app, studio, tmp_path):
        """The old place stays: its shoots are still there. Moving back adds nothing."""
        await app._list_shoots()
        app.server.media_dir = str(tmp_path / "drive")
        await app._list_shoots()
        both = self.kept(tmp_path / "media") + self.kept(tmp_path / "drive")
        assert self.folders(studio) == both
        app.server.media_dir = str(tmp_path / "media")
        await app._list_shoots()
        assert self.folders(studio) == both

    async def test_it_is_tried_again_after_a_start_that_couldnt(self, app, studio, tmp_path):
        """A damaged list that has been put right gets it at the next start."""
        studio.mkdir()
        (studio / "shoots.json").write_text("{")
        await app._list_shoots()
        (studio / "shoots.json").unlink()
        await app._list_shoots()
        assert self.folders(studio) == self.kept(tmp_path / "media")

    async def test_the_projects_folder_reaches_a_prompter_that_listed_its_sessions_before(self, app, studio, tmp_path):
        """An update brings the projects' folder: it is added once, after the sessions that were listed already."""
        sessions = str(tmp_path / "media" / "sessions")
        assert suite.list_shoots(Path(sessions))
        config = load_config()
        save_config({**config, "suite": {**(config.get("suite") or {}), "shoots_listed": [sessions]}})
        await app._list_shoots()
        await app._list_shoots()
        assert self.folders(studio) == self.kept(tmp_path / "media")

    async def test_not_while_the_recordings_drive_is_missing(self, app, studio):
        """Where recordings go meanwhile is not where the sessions are kept."""
        app.media_problem = "The drive isn't there"
        await app._list_shoots()
        assert not (studio / "shoots.json").exists()
