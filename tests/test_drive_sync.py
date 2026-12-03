"""
Tests for Google Drive script sync (drive_sync.py) and the server's
reaction to scripts changing on disk.
"""

import json
import os
from pathlib import Path

import pytest
from aiohttp import web

from autocue.drive_sync import (
    MANIFEST_NAME,
    AppsScriptClient,
    DriveError,
    DriveSync,
    diff,
    mirror,
    safe_path,
    snapshot,
    unique_path,
)
from autocue.server import WebServer


def _touch(path: Path, text: str, mtime: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    os.utime(path, ns=(mtime, mtime))


class TestSnapshot:
    def test_records_markdown_only(self, tmp_path):
        """Only .md files are recorded, with posix relative paths."""
        _touch(tmp_path / "a.md", "one", 1_000_000_000)
        _touch(tmp_path / "shows" / "b.md", "two", 2_000_000_000)
        _touch(tmp_path / "notes.txt", "x", 1_000_000_000)
        snap = snapshot(tmp_path)
        assert set(snap) == {"a.md", "shows/b.md"}
        assert snap["a.md"] == (1_000_000_000, 3)

    def test_missing_folder_is_empty(self, tmp_path):
        """A folder that does not exist yet gives an empty snapshot."""
        assert snapshot(tmp_path / "nope") == {}


class TestDiff:
    def test_no_change(self):
        """Identical snapshots report nothing."""
        s = {"a.md": (1, 2)}
        assert diff(s, dict(s)) == (set(), False)

    def test_content_change(self):
        """A new mtime or size marks the script changed, list unchanged."""
        assert diff({"a.md": (1, 2)}, {"a.md": (3, 2)}) == ({"a.md"}, False)
        assert diff({"a.md": (1, 2)}, {"a.md": (1, 5)}) == ({"a.md"}, False)

    def test_added_and_removed(self):
        """New or deleted scripts change the list but are not 'changed'."""
        assert diff({"a.md": (1, 2)}, {"a.md": (1, 2), "b.md": (1, 1)}) == (set(), True)
        assert diff({"a.md": (1, 2)}, {}) == (set(), True)


class TestSafePath:
    def test_plain_doc_name(self):
        """A Doc name becomes a .md file."""
        assert safe_path("Evening News") == "Evening News.md"

    def test_subfolders_kept(self):
        """Subfolder names from Drive become folders."""
        assert safe_path("Series 2/Episode 3") == "Series 2/Episode 3.md"

    def test_unsafe_characters_replaced(self):
        """Characters Windows or Linux would reject are replaced."""
        assert safe_path('Ep 3: "Intro"?') == "Ep 3_ _Intro__.md"

    def test_cannot_escape_folder(self):
        """'..' and empty parts cannot climb out of the scripts folder."""
        assert safe_path("../../etc/passwd") == "etc/passwd.md"
        assert safe_path("") == "Untitled.md"

    def test_text_extensions_replaced(self):
        """Markdown and text files keep one .md extension."""
        assert safe_path("notes.txt") == "notes.md"
        assert safe_path("intro.md") == "intro.md"
        assert safe_path("intro.markdown") == "intro.md"

    def test_unique_path_numbers_clashes(self):
        """Two Docs with the same name get distinct files, case-insensitively."""
        used: set[str] = set()
        assert unique_path("Intro.md", used) == "Intro.md"
        assert unique_path("intro.md", used) == "intro (2).md"
        assert unique_path("Intro.md", used) == "Intro (3).md"


class FakeDrive:
    """Stands in for the Apps Script web app."""

    def __init__(self, files=None):
        # id -> {"name", "modified", "text"}
        self.files: dict[str, dict] = files or {}
        self.gets: list[str] = []
        self.fail_list = False
        self.fail_get: set[str] = set()

    async def list_files(self):
        if self.fail_list:
            raise DriveError("offline")
        return [{"id": i, "name": f["name"], "modified": f["modified"]}
                for i, f in self.files.items()]

    async def get_file(self, file_id):
        if file_id in self.fail_get:
            raise DriveError("export failed")
        self.gets.append(file_id)
        f = self.files[file_id]
        return {"id": file_id, "modified": f["modified"], "text": f["text"]}


class TestMirror:
    async def test_downloads_new_docs(self, tmp_path):
        """New Docs are written as Markdown files, folders included."""
        drive = FakeDrive({
            "a": {"name": "Evening News", "modified": 1, "text": "# News\nHello."},
            "b": {"name": "Series 2/Ep 1", "modified": 1, "text": "Ep one."},
        })
        await mirror(drive, tmp_path)
        assert (tmp_path / "Evening News.md").read_text(encoding="utf-8") == "# News\nHello."
        assert (tmp_path / "Series 2" / "Ep 1.md").read_text(encoding="utf-8") == "Ep one."

    async def test_unchanged_docs_not_downloaded_again(self, tmp_path):
        """A second pass with nothing modified downloads nothing."""
        drive = FakeDrive({"a": {"name": "Doc", "modified": 1, "text": "Hi."}})
        await mirror(drive, tmp_path)
        drive.gets.clear()
        await mirror(drive, tmp_path)
        assert drive.gets == []

    async def test_modified_doc_updated(self, tmp_path):
        """A newer modified time fetches and rewrites the script."""
        drive = FakeDrive({"a": {"name": "Doc", "modified": 1, "text": "Old."}})
        await mirror(drive, tmp_path)
        drive.files["a"].update(modified=2, text="New words.")
        await mirror(drive, tmp_path)
        assert (tmp_path / "Doc.md").read_text(encoding="utf-8") == "New words."

    async def test_same_text_leaves_file_alone(self, tmp_path):
        """A Doc touched without changing its text keeps its file untouched."""
        drive = FakeDrive({"a": {"name": "Doc", "modified": 1, "text": "Same."}})
        await mirror(drive, tmp_path)
        stamp = 1_500_000_000_000_000_000  # whole seconds: exact on every filesystem
        os.utime(tmp_path / "Doc.md", ns=(stamp, stamp))
        drive.files["a"]["modified"] = 2
        await mirror(drive, tmp_path)
        assert (tmp_path / "Doc.md").stat().st_mtime_ns == stamp

    async def test_windows_line_endings_normalised(self, tmp_path):
        """CRLF from Drive is stored as LF."""
        drive = FakeDrive({"a": {"name": "Doc", "modified": 1, "text": "One.\r\nTwo."}})
        await mirror(drive, tmp_path)
        assert (tmp_path / "Doc.md").read_bytes() == b"One.\nTwo."

    async def test_rename_moves_file(self, tmp_path):
        """Renaming a Doc renames the local file; the old one goes."""
        drive = FakeDrive({"a": {"name": "Draft", "modified": 1, "text": "Hi."}})
        await mirror(drive, tmp_path)
        drive.files["a"]["name"] = "Final"
        await mirror(drive, tmp_path)
        assert not (tmp_path / "Draft.md").exists()
        assert (tmp_path / "Final.md").exists()

    async def test_deleted_doc_removed_with_empty_folder(self, tmp_path):
        """A Doc removed from Drive is removed locally, and its empty folder too."""
        drive = FakeDrive({"a": {"name": "Old/Doc", "modified": 1, "text": "Hi."}})
        await mirror(drive, tmp_path)
        del drive.files["a"]
        await mirror(drive, tmp_path)
        assert not (tmp_path / "Old").exists()
        assert tmp_path.exists()

    async def test_own_files_are_never_deleted(self, tmp_path):
        """Files put in the folder by hand (not from Drive) are left alone."""
        _touch(tmp_path / "mine.md", "Mine.", 1)
        await mirror(FakeDrive(), tmp_path)
        assert (tmp_path / "mine.md").exists()

    async def test_mass_deletion_held_back(self, tmp_path):
        """If most of many scripts vanish at once, nothing is deleted."""
        files = {str(i): {"name": f"Doc {i}", "modified": 1, "text": "x"} for i in range(30)}
        drive = FakeDrive(files)
        await mirror(drive, tmp_path)
        drive.files = {}
        await mirror(drive, tmp_path)
        assert len(list(tmp_path.glob("*.md"))) == 30

    async def test_partial_failure_keeps_what_arrived(self, tmp_path):
        """One Doc failing to download does not lose the others."""
        drive = FakeDrive({
            "a": {"name": "A", "modified": 1, "text": "A."},
            "b": {"name": "B", "modified": 1, "text": "B."},
        })
        drive.fail_get = {"b"}
        with pytest.raises(DriveError):
            await mirror(drive, tmp_path)
        assert (tmp_path / "A.md").exists()
        manifest = json.loads((tmp_path / MANIFEST_NAME).read_text(encoding="utf-8"))
        assert "a" in manifest and "b" not in manifest


class TestSyncOnce:
    async def test_reports_changed_script(self, tmp_path):
        """A Doc edited in Drive is passed to the callback as changed."""
        drive = FakeDrive({"a": {"name": "Doc", "modified": 1, "text": "Old."}})
        sync = DriveSync(drive, tmp_path, lambda c, l: _noop())
        await sync.sync_once()
        calls = []

        async def on_change(changed, listing):
            calls.append((changed, listing))

        sync.on_change = on_change
        drive.files["a"].update(modified=2, text="New text here.")
        assert await sync.sync_once() is True
        assert calls == [({"Doc.md"}, False)]

    async def test_reports_new_script(self, tmp_path):
        """A new Doc changes the list."""
        calls = []

        async def on_change(changed, listing):
            calls.append((changed, listing))

        drive = FakeDrive({"a": {"name": "Doc", "modified": 1, "text": "Hi."}})
        await DriveSync(drive, tmp_path, on_change).sync_once()
        assert calls == [(set(), True)]

    async def test_no_change_no_callback(self, tmp_path):
        """Nothing changed: the callback is not called."""
        calls = []

        async def on_change(changed, listing):
            calls.append(1)

        await DriveSync(FakeDrive(), tmp_path, on_change).sync_once()
        assert calls == []

    async def test_failure_logged_once(self, tmp_path, caplog):
        """A failing sync returns False and logs the error only once."""
        drive = FakeDrive()
        drive.fail_list = True
        sync = DriveSync(drive, tmp_path, lambda c, l: _noop())
        with caplog.at_level("WARNING"):
            assert await sync.sync_once() is False
            assert await sync.sync_once() is False
        assert sync.last_error == "offline"
        assert sum("Drive sync failed" in r.message for r in caplog.records) == 1

    async def test_recovers_after_failure(self, tmp_path):
        """A good sync after a failure clears the error."""
        sync = DriveSync(FakeDrive(), tmp_path, lambda c, l: _noop())
        sync.last_error = "earlier"
        assert await sync.sync_once() is True
        assert sync.last_error is None


async def _noop():
    return None


# ------------------------------------------------------- Apps Script client

@pytest.fixture
async def apps_script():
    """
    A local stand-in for the Apps Script web app. Like the real one it
    answers with a redirect to the result.
    """
    state = {"reply": {"files": []}, "status": 200, "body": None, "seen": []}

    async def exec_(request):
        state["seen"].append(dict(request.query))
        raise web.HTTPFound("/result")

    async def result(_request):
        if state["body"] is not None:
            return web.Response(text=state["body"], status=state["status"])
        return web.json_response(state["reply"], status=state["status"])

    app = web.Application()
    app.router.add_get("/exec", exec_)
    app.router.add_get("/result", result)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    client = AppsScriptClient(f"http://127.0.0.1:{port}/exec", "secret", timeout=5)
    yield client, state
    await client.close()
    await runner.cleanup()


class TestAppsScriptClient:
    async def test_list_follows_redirect_and_sends_key(self, apps_script):
        """list_files sends the key and action, and follows the redirect."""
        client, state = apps_script
        state["reply"] = {"files": [{"id": "a", "name": "Doc", "modified": 1}, {"bad": 1}]}
        files = await client.list_files()
        assert files == [{"id": "a", "name": "Doc", "modified": 1}]
        assert state["seen"][0] == {"key": "secret", "action": "list"}

    async def test_get_returns_text(self, apps_script):
        """get_file asks for one id and returns its text."""
        client, state = apps_script
        state["reply"] = {"id": "a", "modified": 1, "text": "# Hi"}
        data = await client.get_file("a")
        assert data["text"] == "# Hi"
        assert state["seen"][0]["id"] == "a"

    async def test_error_reply_raises(self, apps_script):
        """An error from the script (e.g. folder missing) raises DriveError."""
        client, state = apps_script
        state["reply"] = {"error": 'No folder called "Autocue Scripts" in your Drive'}
        with pytest.raises(DriveError, match="No folder"):
            await client.list_files()

    async def test_sign_in_page_explained(self, apps_script):
        """An HTML page instead of JSON points at the deployment's access setting."""
        client, state = apps_script
        state["body"] = "<html>Sign in</html>"
        with pytest.raises(DriveError, match="Anyone"):
            await client.list_files()

    async def test_http_error_raises(self, apps_script):
        """A non-200 reply raises DriveError."""
        client, state = apps_script
        state["status"] = 500
        with pytest.raises(DriveError, match="HTTP 500"):
            await client.list_files()

    async def test_unreachable_raises(self):
        """No server at the URL raises DriveError rather than crashing."""
        client = AppsScriptClient("http://127.0.0.1:9/exec", "k", timeout=2)
        try:
            with pytest.raises(DriveError, match="cannot reach"):
                await client.list_files()
        finally:
            await client.close()


# ------------------------------------------------------------ server side

@pytest.fixture
def server(tmp_path):
    folder = tmp_path / "scripts"
    folder.mkdir()
    srv = WebServer(samples_dir=str(tmp_path / "samples"), scripts_folder=str(folder))
    sent: list[dict] = []

    async def capture(message):
        sent.append(message)

    srv.broadcast = capture  # type: ignore[method-assign]
    srv.sent = sent  # type: ignore[attr-defined]
    srv.folder = folder  # type: ignore[attr-defined]
    return srv


class TestServerScriptsChanged:
    async def _load(self, server, name, text):
        (server.folder / name).write_text(text, encoding="utf-8")
        await server._on_load_sample_message(None, {"filename": name, "source": "extras"})
        server.sent.clear()

    async def test_reloads_script_on_screen(self, server):
        """The loaded script is re-read and sent to clients when it changes."""
        await self._load(server, "show.md", "Hello there everyone.")
        (server.folder / "show.md").write_text("Hello there, everybody.", encoding="utf-8")
        await server.on_scripts_changed({"show.md"}, False)
        assert server.script_text == "Hello there, everybody."
        assert [m["type"] for m in server.sent] == ["script_updated"]

    async def test_ignores_other_scripts(self, server):
        """A change to a script that is not on screen leaves the prompter alone."""
        await self._load(server, "show.md", "Hello there everyone.")
        (server.folder / "other.md").write_text("Something else.", encoding="utf-8")
        await server.on_scripts_changed({"other.md"}, False)
        assert server.script_text == "Hello there everyone."
        assert server.sent == []

    async def test_same_content_not_resent(self, server):
        """A touched but unchanged file does not re-render the script."""
        await self._load(server, "show.md", "Hello there everyone.")
        await server.on_scripts_changed({"show.md"}, False)
        assert server.sent == []

    async def test_pasted_script_not_replaced(self, server):
        """After a manual edit (no file loaded) Drive changes do not overwrite it."""
        await self._load(server, "show.md", "Hello there everyone.")
        await server._on_script_message(None, {"text": "My own words."})
        server.sent.clear()
        (server.folder / "show.md").write_text("Drive words.", encoding="utf-8")
        await server.on_scripts_changed({"show.md"}, False)
        assert server.script_text == "My own words."

    async def test_list_refreshed_for_new_scripts(self, server):
        """Added or removed scripts send the new list to every client."""
        (server.folder / "new_show.md").write_text("Hi.", encoding="utf-8")
        await server.on_scripts_changed(set(), True)
        assert server.sent[0]["type"] == "scripts_refreshed"
        names = [s["filename"] for s in server.sent[0]["samples"]["extras"]]
        assert names == ["new_show.md"]

    async def test_keeps_place_while_prompting(self, server):
        """Mid-take, an inserted sentence keeps the reader on the same word."""
        await self._load(server, "show.md", "One two three four five six.")
        server.is_prompting = True
        server.take_log.position = 3  # "four"
        (server.folder / "show.md").write_text(
            "New opening line. One two three four five six.", encoding="utf-8")
        await server.on_scripts_changed({"show.md"}, False)
        tokens = [t.text for t in server.parsed_script.raw_tokens]
        assert tokens[server.sent[0]["wordIndex"]] == "four"
