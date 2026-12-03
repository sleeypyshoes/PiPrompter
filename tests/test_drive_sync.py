"""
Tests for Google Drive script sync (drive_sync.py) and the server's
reaction to scripts changing on disk.
"""

import os
import sys
from pathlib import Path

import pytest

from autocue import drive_sync
from autocue.drive_sync import DriveSync, diff, rclone_command, snapshot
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


class TestRcloneCommand:
    def test_exports_docs_as_markdown(self, tmp_path):
        """Docs are exported as Markdown and only .md files are synced."""
        cmd = rclone_command("rclone", "gdrive:Autocue Scripts", tmp_path)
        assert cmd[:4] == ["rclone", "sync", "gdrive:Autocue Scripts", str(tmp_path)]
        assert cmd[cmd.index("--drive-export-formats") + 1] == "md"
        assert cmd[cmd.index("--include") + 1] == "*.md"
        assert "--max-delete" in cmd


def _fake_rclone(monkeypatch, code: str) -> None:
    """Replace the rclone command line with a Python snippet; argv[1] is dest."""
    monkeypatch.setattr(
        drive_sync, "rclone_command",
        lambda _rclone, _remote, dest: [sys.executable, "-c", code, str(dest)],
    )


class TestSyncOnce:
    async def test_reports_changed_script(self, tmp_path, monkeypatch):
        """A file rewritten by the sync is passed to the callback."""
        _touch(tmp_path / "a.md", "old", 1_000_000_000)
        _fake_rclone(monkeypatch,
                     "import sys,pathlib;pathlib.Path(sys.argv[1],'a.md').write_text('new text')")
        calls = []

        async def on_change(changed, listing):
            calls.append((changed, listing))

        sync = DriveSync("gdrive:x", tmp_path, on_change)
        assert await sync.sync_once("rclone") is True
        assert calls == [({"a.md"}, False)]

    async def test_reports_new_script(self, tmp_path, monkeypatch):
        """A script appearing in the folder changes the list."""
        _fake_rclone(monkeypatch,
                     "import sys,pathlib;pathlib.Path(sys.argv[1],'b.md').write_text('hi')")
        calls = []

        async def on_change(changed, listing):
            calls.append((changed, listing))

        await DriveSync("gdrive:x", tmp_path, on_change).sync_once("rclone")
        assert calls == [(set(), True)]

    async def test_no_change_no_callback(self, tmp_path, monkeypatch):
        """Nothing changed: the callback is not called."""
        _fake_rclone(monkeypatch, "pass")
        calls = []

        async def on_change(changed, listing):
            calls.append(1)

        await DriveSync("gdrive:x", tmp_path, on_change).sync_once("rclone")
        assert calls == []

    async def test_failure_logged_once(self, tmp_path, monkeypatch, caplog):
        """A failing sync returns False and logs the error only once."""
        _fake_rclone(monkeypatch, "import sys;sys.stderr.write('no token\\n');sys.exit(1)")

        async def on_change(changed, listing):
            pass

        sync = DriveSync("gdrive:x", tmp_path, on_change)
        with caplog.at_level("WARNING"):
            assert await sync.sync_once("rclone") is False
            assert await sync.sync_once("rclone") is False
        assert sync.last_error == "no token"
        assert sum("Drive sync failed" in r.message for r in caplog.records) == 1

    async def test_recovers_after_failure(self, tmp_path, monkeypatch):
        """A good sync after a failure clears the error."""
        async def on_change(changed, listing):
            pass

        sync = DriveSync("gdrive:x", tmp_path, on_change)
        sync.last_error = "earlier"
        _fake_rclone(monkeypatch, "pass")
        assert await sync.sync_once("rclone") is True
        assert sync.last_error is None


class TestRun:
    async def test_without_rclone_returns(self, tmp_path, monkeypatch, caplog):
        """With no rclone installed the loop logs and ends instead of spinning."""
        async def on_change(changed, listing):
            pass

        sync = DriveSync("gdrive:x", tmp_path, on_change, rclone="definitely-not-rclone")
        monkeypatch.setattr(sync, "find_rclone", lambda: None)
        with caplog.at_level("WARNING"):
            await sync.run()
        assert any("rclone is not installed" in r.message for r in caplog.records)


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
