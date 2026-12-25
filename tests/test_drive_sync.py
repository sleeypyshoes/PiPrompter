"""
Tests for Google Drive script sync (drive_sync.py) and the server's
reaction to scripts changing on disk.
"""

import json
import os
from pathlib import Path

import pytest

from autocue.drive_sync import (
    MANIFEST_NAME,
    DriveError,
    DriveSync,
    PublicFolderClient,
    diff,
    folder_id,
    mirror,
    parse_folder_view,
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


# ------------------------------------------------------ public folder client

FOLDER_VIEW = """<html><body><div class="flip-list">
<div class="flip-entry" id="entry-1AbCdEfGhIjKlMn" tabindex="0" role="link">
 <a href="https://docs.google.com/document/d/1AbCdEfGhIjKlMn/edit?usp=drive_web" target="_blank">
 <div class="flip-entry-info"><div class="flip-entry-title">Evening News &amp; Weather</div></div></a></div>
<div class="flip-entry" id="entry-2SubFolder00000" tabindex="0" role="link">
 <a href="https://drive.google.com/drive/folders/2SubFolder00000" target="_blank">
 <div class="flip-entry-info"><div class="flip-entry-title">Series 2</div></div></a></div>
<div class="flip-entry" id="entry-3TextFile000000" tabindex="0" role="link">
 <a href="https://drive.google.com/file/d/3TextFile000000/view?usp=drive_web" target="_blank">
 <div class="flip-entry-info"><div class="flip-entry-title">notes.md</div></div></a></div>
<div class="flip-entry" id="entry-4Picture00000000" tabindex="0" role="link">
 <a href="https://drive.google.com/file/d/4Picture00000000/view?usp=drive_web" target="_blank">
 <div class="flip-entry-info"><div class="flip-entry-title">photo.jpg</div></div></a></div>
</div></body></html>"""


class TestFolderLink:
    def test_share_link(self):
        """The ID is taken from a normal share link."""
        assert folder_id("https://drive.google.com/drive/folders/1AbCdEfGhIjKlMn?usp=sharing") \
            == "1AbCdEfGhIjKlMn"

    def test_account_link_and_bare_id(self):
        """Links with /u/0/ and a bare ID both work."""
        assert folder_id("https://drive.google.com/drive/u/0/folders/1AbCdEfGhIjKlMn") \
            == "1AbCdEfGhIjKlMn"
        assert folder_id(" 1AbCdEfGhIjKlMn ") == "1AbCdEfGhIjKlMn"

    def test_not_a_folder(self):
        """Anything else is refused clearly."""
        with pytest.raises(ValueError):
            folder_id("hello world")


class TestParseFolderView:
    def test_docs_text_files_and_folders(self):
        """Docs and text files are scripts, folders are folders, pictures ignored."""
        scripts, folders = parse_folder_view(FOLDER_VIEW)
        assert scripts == [
            {"id": "1AbCdEfGhIjKlMn", "name": "Evening News & Weather", "kind": "doc"},
            {"id": "3TextFile000000", "name": "notes.md", "kind": "file"},
        ]
        assert folders == [{"id": "2SubFolder00000", "name": "Series 2"}]

    def test_empty_folder(self):
        """A shared folder with nothing in it is not an error."""
        assert parse_folder_view('<div class="flip-list"></div>') == ([], [])

    def test_private_folder_explained(self):
        """A sign-in page (folder not shared) says how to fix it."""
        with pytest.raises(DriveError, match="Anyone with the link"):
            parse_folder_view("<html>Sign in to continue</html>")


class TestPublicFolderClient:
    def _client(self, pages):
        client = PublicFolderClient("1RootFolder0000")
        fetched = []

        async def fake_fetch(url):
            fetched.append(url)
            return pages[url]

        client._fetch = fake_fetch  # type: ignore[method-assign]
        client.fetched = fetched  # type: ignore[attr-defined]
        return client

    async def test_lists_subfolders_with_paths(self):
        """Scripts in subfolders get the folder name in front."""
        view = "https://drive.google.com/embeddedfolderview?id="
        sub = ('<div class="flip-list"><div class="flip-entry" id="entry-5EpisodeOne00000">'
               '<a href="https://docs.google.com/document/d/5EpisodeOne00000/edit">'
               '<div class="flip-entry-title">Ep 1</div></a></div></div>')
        client = self._client({view + "1RootFolder0000": FOLDER_VIEW, view + "2SubFolder00000": sub})
        names = [f["name"] for f in await client.list_files()]
        assert names == ["Evening News & Weather", "notes.md", "Series 2/Ep 1"]

    async def test_doc_exported_as_markdown(self):
        """Docs use the Markdown export link; text files the download link."""
        client = self._client({
            "https://docs.google.com/document/d/D1xxxxxxxxxx/export?format=md": "# Hi",
            "https://drive.google.com/uc?export=download&id=F1xxxxxxxxxx": "plain",
        })
        client.kinds = {"D1xxxxxxxxxx": "doc", "F1xxxxxxxxxx": "file"}
        assert (await client.get_file("D1xxxxxxxxxx"))["text"] == "# Hi"
        assert (await client.get_file("F1xxxxxxxxxx"))["text"] == "plain"

    async def test_web_page_instead_of_script(self):
        """A sign-in page in place of a Doc raises DriveError."""
        client = self._client({
            "https://docs.google.com/document/d/D1xxxxxxxxxx/export?format=md": "<!DOCTYPE html><html>",
        })
        with pytest.raises(DriveError, match="web page"):
            await client.get_file("D1xxxxxxxxxx")


class TestMirrorWithoutModifiedTimes:
    async def test_text_compared_when_no_modified_time(self, tmp_path):
        """With no modified times every pass re-downloads, but unchanged files stay untouched."""
        drive = FakeDrive({"a": {"name": "Doc", "modified": None, "text": "Same."}})
        await mirror(drive, tmp_path)
        stamp = 1_500_000_000_000_000_000
        os.utime(tmp_path / "Doc.md", ns=(stamp, stamp))
        await mirror(drive, tmp_path)
        assert drive.gets == ["a", "a"]
        assert (tmp_path / "Doc.md").stat().st_mtime_ns == stamp

    async def test_quick_check_only_fetches_watched(self, tmp_path):
        """The quick check re-downloads only the script on screen, without listing."""
        drive = FakeDrive({
            "a": {"name": "On screen", "modified": None, "text": "One."},
            "b": {"name": "Other", "modified": None, "text": "Two."},
        })
        await mirror(drive, tmp_path)
        drive.gets.clear()
        drive.fail_list = True  # listing must not be needed
        drive.files["a"]["text"] = "One, edited."
        await mirror(drive, tmp_path, only={"On screen.md"})
        assert drive.gets == ["a"]
        assert (tmp_path / "On screen.md").read_text(encoding="utf-8") == "One, edited."


class TestSchedule:
    async def test_full_pass_then_quick_checks(self, tmp_path):
        """First tick lists the folder; until a minute passes, only the watched script."""
        now = [0.0]
        drive = FakeDrive({
            "a": {"name": "On screen", "modified": None, "text": "One."},
            "b": {"name": "Other", "modified": None, "text": "Two."},
        })
        sync = DriveSync(drive, tmp_path, lambda c, l: _noop(), full_interval=60,
                         watch=lambda: {"On screen.md"}, clock=lambda: now[0])
        await sync.tick()
        assert sorted(drive.gets) == ["a", "b"]
        drive.gets.clear()
        now[0] = 5
        await sync.tick()
        assert drive.gets == ["a"]
        drive.gets.clear()
        now[0] = 61
        await sync.tick()
        assert sorted(drive.gets) == ["a", "b"]

    async def test_nothing_watched_no_requests(self, tmp_path):
        """Between full passes, with no Drive script on screen, nothing is fetched."""
        now = [0.0]
        drive = FakeDrive({"a": {"name": "Doc", "modified": None, "text": "x"}})
        sync = DriveSync(drive, tmp_path, lambda c, l: _noop(), clock=lambda: now[0])
        await sync.tick()
        drive.gets.clear()
        now[0] = 10
        await sync.tick()
        assert drive.gets == []


# ------------------------------------------------------------ server side

@pytest.fixture
def server(tmp_path):
    folder = tmp_path / "scripts"
    folder.mkdir()
    srv = WebServer(samples_dir=str(tmp_path / "samples"), scripts_folder=str(folder), takes_dir=str(tmp_path / "takes"))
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

    async def test_never_changes_during_a_read(self, server):
        """The text being read stays as it is; what was edited in Drive comes on screen when the read is over."""
        await self._load(server, "show.md", "One two three four five six.")
        server.is_prompting = True
        server.take_log.position = 3  # "four"
        (server.folder / "show.md").write_text(
            "New opening line. One two three four five six.", encoding="utf-8")
        await server.on_scripts_changed({"show.md"}, False)
        assert server.script_text == "One two three four five six."
        assert [(m["type"], m["drive"]["waiting"]) for m in server.sent] == [("drive_state", True)]
        await server.drive_after_read()             # not yet: it is still being read
        assert server.script_text == "One two three four five six."
        server.is_prompting = False
        await server.drive_after_read()
        assert server.script_text == "New opening line. One two three four five six." and not server.drive_waiting
        tokens = [t.text for t in server.parsed_script.raw_tokens]
        assert tokens[next(m for m in server.sent if m["type"] == "script_updated")["wordIndex"]] == "four"


class TestServerDriveHooks:
    async def test_watch_is_the_script_on_screen(self, server):
        """Only a script loaded from the scripts folder is watched."""
        assert server.drive_watch() == set()
        (server.folder / "show.md").write_text("Hi.", encoding="utf-8")
        await server._on_load_sample_message(None, {"filename": "show.md", "source": "extras"})
        assert server.drive_watch() == {"show.md"}

    async def test_busy_while_prompting_or_recently_used(self, server):
        """Busy while prompting, or within 15 minutes of a control being used."""
        server.last_activity -= 16 * 60
        assert server.drive_busy() is False
        server.is_prompting = True
        assert server.drive_busy() is True
        server.is_prompting = False
        await server._handle_ws_message(None, {"type": "get_takes_unknown"})
        assert server.drive_busy() is True

    async def test_display_chatter_is_not_activity(self, server):
        """The prompter display's own highlight reports do not count as use."""
        server.last_activity -= 16 * 60
        await server._handle_ws_message(None, {"type": "frontend_highlight", "wordIndex": 1})
        assert server.drive_busy() is False
