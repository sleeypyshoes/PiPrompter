"""
Tests for the phone remote: the /remote page, and the server telling every
screen when prompting starts, stops or pauses so the prompter display
follows a phone.
"""

import asyncio
from pathlib import Path

import pytest

from autocue.server import WebServer


@pytest.fixture
def server(tmp_path):
    folder = tmp_path / "scripts"
    folder.mkdir()
    (folder / "show.md").write_text("Hello there everyone.", encoding="utf-8")
    srv = WebServer(
        samples_dir=str(tmp_path / "samples"),
        scripts_folder=str(folder),
        takes_dir=str(tmp_path / "takes"),
    )
    sent: list[dict] = []

    async def capture(message):
        sent.append(message)

    srv.broadcast = capture  # type: ignore[method-assign]
    srv.sent = sent  # type: ignore[attr-defined]
    return srv


def _of_type(server, kind):
    return [m for m in server.sent if m["type"] == kind]


class TestRemotePage:
    async def test_remote_page_served(self, server):
        """/remote returns the phone page."""
        response = await server._handle_remote(None)
        assert response.content_type == "text/html"
        assert "PiPrompter Remote" in response.text

    async def test_the_script_is_edited_where_it_is_read(self, server):
        """No Edit tab: the script view is the editor, with plain text as a choice."""
        page = (await server._handle_remote(None)).text
        assert 'data-tab="edit"' not in page and 'id="tab-edit"' not in page
        assert 'id="plain-btn"' in page and 'id="plain-off"' in page and 'id="script"' in page
        # What was said is drawn on the script, and can be pulled into it
        assert 'id="said-btn"' in page and "Use these words" in page and 'id="undo-btn"' in page

    async def test_lines_show_as_said_with_the_script_as_the_other_view(self, server):
        """Said is the default view, Script the comparison; takes can be heard; edits mean a retake."""
        page = (await server._handle_remote(None)).text
        assert 'id="said-btn"' in page and 'id="script-btn"' in page
        assert "remembered('autocue-view') === 'script' ? 'script' : 'said'" in page
        assert "said-line" in page and "/line-check/audio/" in page and 'class="play"' in page
        # The playback bar: the whole read end to end, or a line at a time
        for part in ('id="player"', 'id="pl-play"', 'id="pl-wave"', 'id="pl-mode"', 'id="pl-goto"',
                     "/line-check/timeline"):
            assert part in page
        assert "Retake" in page and 'id="lc-audio"' in page

    async def test_scripts_and_recordings_are_managed_in_the_panel(self, server):
        """Saved scripts can be copied, renamed, downloaded and deleted; recordings opened and deleted."""
        page = (await server._handle_remote(None)).text
        for part in ("My scripts", "type: 'save_script_as'", "type: 'rename_script'",
                     "type: 'delete_script'", "/scripts/download?", 'id="lib-list"', "/recordings",
                     "type: 'open_recording'", "type: 'delete_recording'", "type: 'new_recording'",
                     'id="lc-pause"'):
            assert part in page
        paths = {(r.method, r.resource.canonical) for r in server.app.router.routes()}
        assert {("GET", "/recordings"), ("GET", "/scripts/download")} <= paths

    async def test_words_can_be_cut_from_a_take_in_the_transcript(self, server):
        """Deleting words from a said line trims the take; the edit downloads for Premiere or Resolve."""
        page = (await server._handle_remote(None)).text
        assert "type: 'trim_take'" in page and "trimSaidLines()" in page
        assert 'class="tag trim"' in page and "/line-check/edit.zip" in page

    def test_remote_route_registered(self, server):
        """The /remote route exists alongside / and /edit."""
        paths = {r.resource.canonical for r in server.app.router.routes()}
        assert {"/", "/edit", "/remote"} <= paths


class TestPromptingState:
    async def test_start_tells_every_screen(self, server):
        """Starting prompting broadcasts prompting_state so displays switch over."""
        await server._on_start_prompting_message(None, {})
        assert _of_type(server, "prompting_state") == [
            {"type": "prompting_state", "prompting": True, "paused": False, "wordIndex": 0}]
        assert server.is_prompting

    async def test_starting_again_carries_on_from_where_the_reader_stopped(self, server):
        """Stop, then Start: the same place, not the top. From the top once the end was reached."""
        server.script_text = "One two three. Four five six. Seven eight nine."
        await server._render_and_broadcast_script()
        await server._on_start_prompting_message(None, {})
        await server._on_jump_to_message(None, {"wordIndex": 4})
        await server._on_stop_prompting_message(None, {})
        await server._on_start_prompting_message(None, {})
        assert server.take_log.position == 4
        assert _of_type(server, "prompting_state")[-1]["wordIndex"] == 4
        await server._on_jump_to_message(None, {"wordIndex": 8})        # the last word
        await server._on_stop_prompting_message(None, {})
        await server._on_start_prompting_message(None, {})
        assert _of_type(server, "prompting_state")[-1]["wordIndex"] == 0

    async def test_stop_tells_every_screen(self, server):
        """Stopping broadcasts prompting_state false."""
        await server._on_start_prompting_message(None, {})
        server.sent.clear()
        await server._on_stop_prompting_message(None, {})
        assert _of_type(server, "prompting_state") == [
            {"type": "prompting_state", "prompting": False, "paused": False}]
        assert not server.is_prompting

    async def test_start_clears_pause(self, server):
        """A new start is never paused, even if the last one was."""
        server.is_paused = True
        await server._on_start_prompting_message(None, {})
        assert server.is_paused is False


class TestPause:
    async def test_pause_explicit(self, server):
        """pause with a value sets it and tells every screen."""
        await server._on_pause_message(None, {"paused": True})
        assert server.is_paused is True
        assert server.sent[-1] == {"type": "paused", "paused": True}
        await server._on_pause_message(None, {"paused": False})
        assert server.sent[-1] == {"type": "paused", "paused": False}

    async def test_pause_toggles_without_value(self, server):
        """pause with no value flips the current state."""
        await server._on_pause_message(None, {})
        assert server.is_paused is True
        await server._on_pause_message(None, {})
        assert server.is_paused is False

    async def test_pause_dispatched(self, server):
        """The pause message type is wired into the WebSocket dispatcher."""
        await server._handle_ws_message(None, {"type": "pause", "paused": True})
        assert server.is_paused is True


class TestLoadedScriptInfo:
    def test_none_when_nothing_loaded(self, server):
        """A pasted or edited script reports no file."""
        assert server._loaded_script_info() is None

    async def test_script_update_names_the_file(self, server):
        """script_updated carries which file is on screen, for the phone's title."""
        await server._on_load_sample_message(None, {"filename": "show.md", "source": "extras"})
        update = _of_type(server, "script_updated")[-1]
        assert update["loadedScript"] == {"filename": "show.md", "source": "extras"}

    async def test_an_edit_is_kept_as_a_saved_script(self, server):
        """A Drive script edited here is saved on the prompter as its own script; the Drive file is left be."""
        await server._on_load_sample_message(None, {"filename": "show.md", "source": "extras"})
        await server._on_script_message(None, {"text": "Changed words."})
        assert _of_type(server, "script_updated")[-1]["loadedScript"] == {"filename": "Show.md", "source": "saved"}
        assert (server.saved_dir / "Show.md").read_text(encoding="utf-8") == "Changed words."
        assert (server.scripts_folder / "show.md").read_text(encoding="utf-8") == "Hello there everyone."
        listed = _of_type(server, "scripts_refreshed")
        assert len(listed) == 1 and len(listed[0]["samples"]["saved"]) == 1
        saved = listed[0]["samples"]["saved"][0]
        assert {k: saved[k] for k in ("name", "filename", "source", "folder")} == {
            "name": "Show", "filename": "Show.md", "source": "saved", "folder": ""}
        # When it was last edited and last read, for the list's sorting
        assert saved["edited"] == round((server.saved_dir / "Show.md").stat().st_mtime) and saved["read"] == 0
        # Further edits go into the same file
        await server._on_script_message(None, {"text": "Changed again."})
        assert (server.saved_dir / "Show.md").read_text(encoding="utf-8") == "Changed again."
        assert len(list(server.saved_dir.glob("*.md"))) == 1 and len(_of_type(server, "scripts_refreshed")) == 1
        # Editing the Drive script afresh makes another, not written over the first
        await server._on_load_sample_message(None, {"filename": "show.md", "source": "extras"})
        await server._on_script_message(None, {"text": "A different edit."})
        assert server.loaded_script_filename == "Show 2.md"

    async def test_a_pasted_script_is_named_by_its_heading(self, server):
        await server._on_script_message(None, {"text": "# Monday: the news?\n\nGood evening."})
        assert server.loaded_script_filename == "Monday the news.md" and server.loaded_script_source == "saved"
        server.loaded_script_filename = None
        await server._on_script_message(None, {"text": "No heading here."})
        assert server.loaded_script_filename == "Untitled.md"
        await server._on_script_message(None, {"text": "   "})         # nothing to keep
        assert len(list(server.saved_dir.glob("*.md"))) == 2

    async def test_saved_scripts_can_be_copied_renamed_downloaded_and_deleted(self, server):
        class Asked:
            def __init__(self, **query):
                self.query = query
        await server._on_load_sample_message(None, {"filename": "show.md", "source": "extras"})
        await server._on_save_script_as_message(None, {})
        assert server.loaded_script_filename == "Show copy.md"
        await server._on_rename_script_message(None, {"filename": "Show copy.md", "name": "Friday / late show"})
        assert server.loaded_script_filename == "Friday late show.md"
        assert [f.name for f in server.saved_dir.glob("*.md")] == ["Friday late show.md"]
        assert _of_type(server, "scripts_refreshed")[-1]["loadedScript"]["filename"] == "Friday late show.md"
        # Download: a named script, or the one on screen
        got = await server._handle_script_download(Asked(filename="Friday late show.md", source="saved"))
        assert got.text == "Hello there everyone." and "Friday late show.md" in got.headers["Content-Disposition"]
        assert (await server._handle_script_download(Asked())).text == "Hello there everyone."
        assert (await server._handle_script_download(Asked(filename="../x.md", source="saved"))).status == 404
        # Only saved scripts can be renamed or deleted, and never a path outside them
        await server._on_delete_script_message(None, {"filename": "../scripts/show.md"})
        await server._on_rename_script_message(None, {"filename": "nope.md", "name": "x"})
        assert (server.scripts_folder / "show.md").exists()
        await server._on_delete_script_message(None, {"filename": "Friday late show.md"})
        assert not list(server.saved_dir.glob("*.md")) and server.loaded_script_filename is None
        assert server.script_text == "Hello there everyone."        # still on screen


class TestScriptFolders:
    """Saved scripts can be made from nothing and kept in folders."""

    async def test_an_empty_script_folders_and_moving(self, server):
        await server._on_new_script_message(None, {"name": "Episode 1"})
        assert server.loaded_script_filename == "Episode 1.md" and server.script_text.startswith("# Episode 1")
        await server._on_new_script_message(None, {})
        assert server.loaded_script_filename == "New script.md"
        await server._on_new_folder_message(None, {"name": "Series / one"})
        listing = _of_type(server, "scripts_refreshed")[-1]["samples"]
        assert listing["folders"] == [{"name": "Series one"}]
        # Move one in: the screen and its recordings follow
        await server._on_load_sample_message(None, {"filename": "Episode 1.md", "source": "saved"})
        await server._on_script_message(None, {"text": "# Episode 1" + chr(10) + chr(10) + "Hello there everyone."})
        await server._on_start_prompting_message(None, {})
        await _read_a_line(server)
        await server._on_stop_prompting_message(None, {})
        await server._on_move_script_message(None, {"filename": "Episode 1.md", "folder": "Series one"})
        assert server.loaded_script_filename == "Series one/Episode 1.md"
        assert (server.saved_dir / "Series one" / "Episode 1.md").is_file()
        assert server.line_check.recordings()[0]["script"]["filename"] == "Series one/Episode 1.md"
        saved = _of_type(server, "scripts_refreshed")[-1]["samples"]["saved"]
        assert [(x["name"], x["folder"]) for x in saved] == [("New script", ""), ("Episode 1", "Series one")]
        # An edit goes into the file where it now is
        await server._on_script_message(None, {"text": "# Episode 1" + chr(10) + chr(10) + "Hello there everyone. More."})
        assert "More." in (server.saved_dir / "Series one" / "Episode 1.md").read_text(encoding="utf-8")
        assert len(list(server.saved_dir.rglob("*.md"))) == 2
        # A new script straight into the folder; a folder with scripts in it cannot be deleted
        await server._on_new_script_message(None, {"name": "Episode 2", "folder": "Series one"})
        assert server.loaded_script_filename == "Series one/Episode 2.md"
        await server._on_delete_folder_message(None, {"folder": "Series one"})
        assert (server.saved_dir / "Series one").is_dir()
        # Rename the folder, with the script on screen in it
        await server._on_rename_folder_message(None, {"folder": "Series one", "name": "Season 1"})
        assert server.loaded_script_filename == "Season 1/Episode 2.md"
        assert server.line_check.find_recording({"filename": "Season 1/Episode 1.md", "source": "saved"})
        # A script in a folder loads, and downloads, like any other
        await server._on_load_sample_message(None, {"filename": "Season 1/Episode 1.md", "source": "saved"})
        assert "More." in server.script_text and server.loaded_script_filename == "Season 1/Episode 1.md"
        await server._on_load_sample_message(None, {"filename": "Season 1/Episode 2.md", "source": "saved"})
        # Back out to the top, delete the other, and the empty folder can go
        await server._on_move_script_message(None, {"filename": "Season 1/Episode 1.md", "folder": ""})
        await server._on_delete_script_message(None, {"filename": "Season 1/Episode 2.md"})
        await server._on_delete_folder_message(None, {"folder": "Season 1"})
        assert not (server.saved_dir / "Season 1").exists() and server.loaded_script_filename is None
        # Nothing outside the saved scripts can be reached
        await server._on_move_script_message(None, {"filename": "../scripts/show.md", "folder": ""})
        await server._on_delete_folder_message(None, {"folder": ".."})
        await server._on_rename_folder_message(None, {"folder": "", "name": "x"})
        assert (server.scripts_folder / "show.md").exists() and server.saved_dir.is_dir()


    async def test_the_page_has_no_takes_tab(self, server):
        """The takes are worked on in the script: the page offers folders, a take picker and auto-tidy instead."""
        page = (await server._handle_remote(None)).text
        assert 'id="tab-takes"' not in page and 'data-tab="takes"' not in page
        for piece in ('id="lines-list"', 'id="lib-list"', 'id="lc-auto"', "use_take", "new_script",
                      "type: 'project'", "rename_folder", "delete_folder"):
            assert piece in page, piece


async def _read_a_line(server):
    check = server.line_check
    line = check.sentences[-1]
    check.on_position(line.first_raw)
    check.on_position(line.last_raw + 1)
    await check.tick(None, flush=True)


class TestRedos:
    """Lines flagged in the review are read again in one run, each new take in the old one's place."""

    SCRIPT = "One two three. Four five six. Seven eight nine."

    async def read(self, server, line):
        check = server.line_check
        sentence = check.sentences[line]
        await server.send_position(sentence.first_raw, 0, 0, 1.0, False)
        await server.send_position(sentence.last_raw, 0, 0, 1.0, False)

    async def test_a_run_of_retakes_says_which_line_is_the_one_to_read(self, server):
        """The line log is told, so that a short line badly heard still counts (follow.Asked)."""
        server.redo_pause = 0.0
        server.line_check.settings["end_quiet"] = 0
        await server._on_script_message(None, {"text": self.SCRIPT})
        await server.start_redos([0, 2])
        asked = server.line_check._asked
        assert [a.line for a in asked] == [0] and asked[0].until == float("inf")
        await server.redo_from(1)
        assert [a.line for a in asked] == [0, 1]
        await server._redo_next()
        assert [a.line for a in asked][-1] == server.redo_line
        await server._on_stop_prompting_message(None, {})
        assert all(a.until < float("inf") for a in asked) and server.redo_line is None

    async def test_flagged_lines_are_redone_in_one_run(self, server):
        server.redo_pause = 0.0
        server.line_check.settings["end_quiet"] = 0
        await server._on_script_message(None, {"text": self.SCRIPT})
        check = server.line_check
        now = [100.0]
        check.clock = lambda: now[0]
        await server._on_start_prompting_message(None, {})
        for line in range(3):
            await self.read(server, line)
            now[0] += 5
        await server._on_stop_prompting_message(None, {})
        await check.end_session(None)       # as the main loop does on Stop
        assert [r["sentence"] for r in check.results] == [0, 1, 2] and check.redo_lines() == []
        # Flag the first and the last
        await server._on_flag_take_message(None, {"id": check.results[0]["id"]})
        await server._on_flag_take_message(None, {"id": check.results[2]["id"]})
        await server._on_flag_take_message(None, {"id": check.results[1]["id"]})
        await server._on_flag_take_message(None, {"id": check.results[1]["id"], "redo": False})
        assert check.redo_lines() == [0, 2] and [l["redo"] for l in check.lines()] == [True, False, True]
        # The reader sees which they are: the prompter screen is told their words, to show in red
        spans = [[check.sentences[n].first_raw, check.sentences[n].last_raw] for n in (0, 2)]
        assert server._retakes() == {"type": "retakes", "running": False, "spans": spans, "at": 0, "of": 2}
        assert check.lines()[0]["best"] is check.results[0]         # still the take to use, for now
        assert check.cutlist_rows()[1][6] == "FLAGGED FOR REDO"
        # The run: straight to the first, then the last, then it stops by itself
        server.sent.clear()
        await server._on_start_redos_message(None, {})
        assert server.is_prompting and server.take_log.position == check.sentences[0].first_raw
        assert _of_type(server, "redos")[-1] == {"type": "redos", "lines": [0, 2], "index": 0, "done": False}
        # In the run the line to read now comes first, with how far through it is
        assert server._retakes() == {"type": "retakes", "running": True, "spans": spans, "at": 1, "of": 2}
        now[0] += 5
        await self.read(server, 0)
        await server._redo_task
        await check.tick(None, flush=True)
        assert _of_type(server, "jump_to")[-1]["wordIndex"] == check.sentences[2].first_raw
        assert _of_type(server, "redos")[-1]["index"] == 1
        assert server._retakes() == {"type": "retakes", "running": True, "spans": spans[1:], "at": 2, "of": 2}
        check._jump_until = 0.0
        now[0] += 5
        await self.read(server, 2)
        await server._redo_task
        assert not server.is_prompting and server.redos is None and _of_type(server, "redos")[-1]["done"]
        await check.end_session(None)
        # The new takes are the ones to use, each in its line's place, and nothing is flagged
        lines = check.lines()
        assert [l["best"]["take"] for l in lines] == [2, 1, 2] and check.redo_lines() == []
        assert server._retakes() == {"type": "retakes", "running": False, "spans": [], "at": 0, "of": 0}
        assert [r["sentence"] for r in check.results] == [0, 1, 2, 0, 2]

    async def test_the_reader_sees_what_was_said_once_the_accurate_words_are_in(self, server):
        """Each line goes to the prompter screen with how it stands; its accurate words (less any cut) come with it, rough ones never."""
        await server._on_script_message(None, {"text": self.SCRIPT})
        check = server.line_check
        assert server._review() == {"type": "review", "lines": []}      # nothing read: nothing to go through
        await server._on_start_prompting_message(None, {})
        for line in range(2):
            await self.read(server, line)
        await server._on_stop_prompting_message(None, {})
        await check.end_session(None)
        lines = server._review()["lines"]
        assert [l["state"] for l in lines] == ["read", "read", "unread"] and [l["said"] for l in lines] == ["", "", ""]
        assert [l["text"] for l in lines] == [s.text for s in check.sentences]
        # The accurate words of the first line arrive, one of them cut since
        take = check.results[0]
        take["heard"], take["online"] = "Well hello there everyone.", "done"
        take["words"] = [[w, 0, 0] for w in take["heard"].split()]
        take["cut"] = [0]
        check.results[1]["heard"] = "rough words"
        lines = server._review()["lines"]
        assert lines[0]["said"] == "hello there everyone." and lines[1]["said"] == ""
        # Flagged for a retake: it is red, whatever was said
        await server._on_flag_take_message(None, {"id": take["id"]})
        assert server._review()["lines"][0]["state"] == "retake"

    def test_the_ready_screen_goes_through_the_read(self):
        """After a read the prompter's screen lists the lines: coloured as said, red to read again."""
        from pathlib import Path
        page = (Path(__file__).parent.parent / "src" / "autocue" / "static" / "index.html").read_text(encoding="utf-8")
        for needle in ('id="sb-review"', ".sb-line.said { color: var(--gg-accent-text);", ".sb-line.retake { color: var(--gg-error-text);",
                       "if (data.type === 'review') applyReview(data);", "if (reviewHas()) standbyReview(true);",
                       "As said</span>"):
            assert needle in page, needle

    async def test_the_screens_are_told_when_the_retakes_change_and_only_then(self, tmp_path):
        """After anything that can change which lines want a retake, every screen is told, once."""
        from autocue.server import WebServer
        srv = WebServer(samples_dir=str(tmp_path / "samples"), takes_dir=str(tmp_path / "takes"))

        class Screen:
            def __init__(self):
                self.got = []

            async def send_json(self, message):
                self.got.append(message)
        screen = Screen()
        srv.websockets = {screen}
        await srv.broadcast({"type": "prompting_state", "prompting": False, "paused": False})
        await srv.broadcast({"type": "prompting_state", "prompting": False, "paused": False})
        await srv.broadcast({"type": "position", "wordIndex": 3})
        assert [m["type"] for m in screen.got] == ["prompting_state", "retakes", "review", "prompting_state", "position"]

    def test_the_prompter_screen_shows_them_in_red(self):
        from pathlib import Path
        page = (Path(__file__).parent.parent / "src" / "autocue" / "static" / "index.html").read_text(encoding="utf-8")
        for needle in (".word.retake { color: #ff4d4d; }", 'id="retake-badge"', "case 'retakes':", "applyRetakes(data.retakes);",
                       "paintRetakes();", "read the red line"):
            assert needle in page, needle

    async def test_a_line_added_among_read_lines_wants_reading(self, server):
        """A new sentence written into a script already recorded shows as unread and joins the redo run."""
        await server._on_script_message(None, {"text": "# Show\n\n" + self.SCRIPT})
        check = server.line_check
        await server._on_start_prompting_message(None, {})
        for line in (1, 2, 3):
            await self.read(server, line)
        await server._on_stop_prompting_message(None, {})
        await check.end_session(None)
        assert check.unread_lines() == [] and check.state()["unread"] == []
        server.sent.clear()
        await server._on_script_message(
            None, {"text": "# Show\n\nOne two three. Four five six. That means I am done\n\n## Part two\n\nSeven eight nine. Ten eleven."})
        (new,) = check.unread_lines()
        assert new.text.startswith("That means") and check.redo_lines() == [new.index]
        told = _of_type(server, "line_check_state")[-1]["unread"]
        assert told == [{"sentence": new.index, "firstWord": new.first_raw, "lastWord": new.last_raw}]
        # Not the heading, nor the line after the last one read: that is just not reached yet
        assert [s.text for s in check.sentences if s.index > new.index][-1].startswith("Ten")
        # Read it and it is unread no more
        await server._on_start_redos_message(None, {})
        assert server.take_log.position == new.first_raw
        await self.read(server, new.index)
        await server._on_stop_prompting_message(None, {})
        await check.end_session(None)
        assert check.unread_lines() == [] and check.redo_lines() == []
        assert "Not read" in (await server._handle_remote(None)).text

    async def test_an_earlier_take_can_be_chosen_from_the_script(self, server):
        await server._on_script_message(None, {"text": self.SCRIPT})
        check = server.line_check
        now = [100.0]
        check.clock = lambda: now[0]
        check.wall = lambda: 1_800_000_000.0 + now[0]
        for _ in range(2):
            await server._on_start_prompting_message(None, {})
            for line in range(3):
                await self.read(server, line)
                now[0] += 5
            await server._on_stop_prompting_message(None, {})
            await check.end_session(None)
        first, second = [r for r in check.results if r["sentence"] == 0]
        assert check.lines()[0]["best"] is second
        now[0] += 5
        await server._on_use_take_message(None, {"id": first["id"]})
        assert check.lines()[0]["best"] is first and _of_type(server, "line_check_state")
        now[0] += 5
        await server._on_use_take_message(None, {"id": second["id"]})
        assert check.lines()[0]["best"] is second and first["rating"] == ""
        await server._on_use_take_message(None, {"id": 999})

    async def test_nothing_to_redo_starts_nothing(self, server):
        await server._on_script_message(None, {"text": self.SCRIPT})
        await server._on_start_redos_message(None, {})
        assert not server.is_prompting and server.redos is None
        page = (await server._handle_remote(None)).text
        assert 'id="redos-btn"' in page and "type: 'start_redos'" in page and "type: 'flag_take'" in page


class TestRecordings:
    """The takes of a script are kept with it, and come back when it does."""

    async def test_a_scripts_takes_come_back_with_it(self, server):
        (server.scripts_folder / "other.md").write_text("Something else entirely.", encoding="utf-8")
        await server._on_load_sample_message(None, {"filename": "show.md", "source": "extras"})
        await server._on_start_prompting_message(None, {})
        await _read_a_line(server)
        await server._on_stop_prompting_message(None, {})
        check = server.line_check
        stamp = check.stamp
        assert len(check.results) == 1 and check.state()["recording"] == stamp
        (listed,) = (await server._handle_recordings(None)).body and check.recordings()
        assert listed["name"] == "Show" and listed["current"] and (listed["lines"], listed["takes"]) == (1, 1)
        # Another script: its own, empty, take list
        await server._on_load_sample_message(None, {"filename": "other.md", "source": "extras"})
        assert check.results == [] and check.state()["recording"] is None
        assert _of_type(server, "line_check_state")[-1]["results"] == []
        # Back again: the takes are there, and reading on adds to the same recording
        await server._on_load_sample_message(None, {"filename": "show.md", "source": "extras"})
        assert [r["take"] for r in check.results] == [1] and check.stamp == stamp
        await server._on_start_prompting_message(None, {})
        await _read_a_line(server)
        await server._on_stop_prompting_message(None, {})
        assert [r["take"] for r in check.results] == [1, 2] and len(check.recordings()) == 1

    async def test_takes_follow_a_script_that_changed_while_away(self, server):
        (server.scripts_folder / "show.md").write_text("Good evening all. Hello there everyone.", encoding="utf-8")
        await server._on_load_sample_message(None, {"filename": "show.md", "source": "extras"})
        await server._on_start_prompting_message(None, {})
        await _read_a_line(server)
        await server._on_stop_prompting_message(None, {})
        (server.scripts_folder / "other.md").write_text("Something else entirely.", encoding="utf-8")
        await server._on_load_sample_message(None, {"filename": "other.md", "source": "extras"})
        (server.scripts_folder / "show.md").write_text(
            "A new opening line. Good evening all. Hello there everyone.", encoding="utf-8")
        await server._on_load_sample_message(None, {"filename": "show.md", "source": "extras"})
        (take,) = server.line_check.results
        assert take["sentence"] == server.line_check.sentences[-1].index and not server.line_check.stale

    async def test_new_open_and_delete(self, server):
        await server._on_load_sample_message(None, {"filename": "show.md", "source": "extras"})
        await server._on_start_prompting_message(None, {})
        await _read_a_line(server)
        check = server.line_check
        first = check.stamp
        check.wall = lambda: 1_900_000_000.0            # a later day
        await server._on_new_recording_message(None, {})
        assert check.results == [] and check.in_session
        await _read_a_line(server)
        await server._on_stop_prompting_message(None, {})
        second = check.stamp
        assert second != first and [r["stamp"] for r in check.recordings()] == [second, first]
        # Open the older one
        await server._on_open_recording_message(None, {"stamp": first})
        assert check.stamp == first and len(check.results) == 1
        assert server.loaded_script_filename == "show.md"
        assert [r["current"] for r in check.recordings()] == [False, True]
        # Delete it: gone from the screen, and in the recycle bin with every file
        await server._on_delete_recording_message(None, {"stamp": first})
        assert check.results == [] and [r["stamp"] for r in check.recordings()] == [second]
        assert list(check.out_dir.glob(f"lines_{first}*"))
        await server._on_restore_recording_message(None, {"stamp": first})          # Undo
        assert [r["stamp"] for r in check.recordings()] == [second, first]
        await server._on_delete_recording_message(None, {"stamp": first})
        await server._on_delete_recording_message(None, {"stamp": "../../etc"})     # nonsense is ignored
        await server._on_open_recording_message(None, {"stamp": "2020-01-01_00-00-00"})
        assert len(check.recordings()) == 1

    async def test_the_last_recording_is_back_after_a_restart(self, server, tmp_path):
        await server._on_script_message(None, {"text": "# Pilot\n\nHello there everyone."})
        await server._on_start_prompting_message(None, {})
        await _read_a_line(server)
        await server._on_stop_prompting_message(None, {})
        again = WebServer(samples_dir=str(tmp_path / "samples"), scripts_folder=str(server.scripts_folder),
                          takes_dir=str(tmp_path / "takes"))

        async def quiet(message):
            pass
        again.broadcast = quiet  # type: ignore[method-assign]
        await again.restore_last()
        assert again.script_text == "# Pilot\n\nHello there everyone."
        assert again.loaded_script_filename == "Pilot.md" and len(again.line_check.results) == 1
        # A renamed script keeps its recordings
        await again._on_rename_script_message(None, {"filename": "Pilot.md", "name": "Episode one"})
        assert again.line_check.recordings()[0]["script"] == {"filename": "Episode one.md", "source": "saved"}
        assert again.line_check.find_recording({"filename": "Episode one.md", "source": "saved"})


class TestPositionAfterJump:
    async def test_edit_after_jump_keeps_place(self, server):
        """A live edit right after a jump keeps the reader on the jumped-to word."""
        (server.scripts_folder / "show.md").write_text(
            "One two three. Four five six. Seven eight nine.", encoding="utf-8")
        await server._on_load_sample_message(None, {"filename": "show.md", "source": "extras"})
        await server._on_start_prompting_message(None, {})
        await server._on_jump_to_message(None, {"wordIndex": 6})  # "Seven"
        await server._on_script_message(
            None, {"text": "New start. One two three. Four five six. Seven eight nine."})
        update = [m for m in server.sent if m["type"] == "script_updated"][-1]
        tokens = [t.text for t in server.parsed_script.raw_tokens]
        assert tokens[update["wordIndex"]] == "Seven"

    async def test_reset_returns_position_to_top(self, server):
        """From the top sets the remembered position back to the start."""
        await server._on_jump_to_message(None, {"wordIndex": 5})
        await server._on_reset_message(None, {})
        assert server.take_log.position == 0


class TestControllerMenus:
    def test_mirror_menus_setting_off_by_default(self):
        """Menus are only mirrored for the glass when asked."""
        from autocue.config import DEFAULT_CONFIG
        assert DEFAULT_CONFIG["display"]["mirrorMenus"] is False

    async def test_prompter_page_has_controller_menus(self, server):
        """The prompter page carries the controller menu code and no blocking alert,
        which a controller could not dismiss."""
        html = server._get_html()
        assert "function padMenuButton" in html and 'id="pad-hints"' in html
        assert "alert(" not in html


class TestEndOfScript:
    """Reaching the last word stops the read, and the remotes offer to play it back."""

    async def run(self, server, then=None):
        server.line_check.settings["end_quiet"] = 0.05
        await server._on_script_message(None, {"text": "One two three. Four five six."})
        await server._on_start_prompting_message(None, {})
        last = server.line_check.sentences[-1].last_raw
        await server.send_position(last - 1, 0, 0, 1.0, False)
        assert server._end_task is None                         # not on the last word yet
        await server.send_position(last, 0, 0, 1.0, False)
        if then is not None:
            await then(last)
        await asyncio.sleep(0.2)
        return [m["type"] for m in server.sent]

    async def test_the_last_word_ends_it(self, server):
        sent = await self.run(server)
        assert server.is_prompting is False and sent[-1] == "finished"
        assert {"type": "prompting_state", "prompting": False, "paused": False} in server.sent

    async def test_going_back_before_the_pause_is_up_carries_on(self, server):
        async def back(last):
            await server.send_position(last - 3, 0, 0, 1.0, True)
        sent = await self.run(server, back)
        assert server.is_prompting is True and "finished" not in sent
        await server._on_stop_prompting_message(None, {})

    def test_the_remote_offers_the_playback(self):
        page = (Path(__file__).parent.parent / "src" / "autocue" / "static" / "remote.html").read_text(encoding="utf-8")
        assert "case 'finished':" in page and 'id="done-play"' in page


class TestTheReadyScreen:
    """Before the prompter starts the screen shows a few big things, readable from where the reader stands."""

    def page(self):
        from pathlib import Path
        return (Path(__file__).parent.parent / "src" / "autocue" / "static" / "index.html").read_text(encoding="utf-8")

    def test_it_is_what_shows_first_with_the_editor_behind_settings(self):
        """The page opens on the ready screen; the script box and settings are one button away, and back."""
        page = self.page()
        assert '<div id="editor-container" class="standby">' in page
        assert "#editor-container.standby > #editor-panel, #editor-container.standby > #settings-panel { display: none; }" in page
        for needle in ('onclick="standbyStart()"', 'onclick="standbyRetakes()"', 'onclick="standbyPick()"',
                       'onclick="standbyShow(false)"', 'onclick="standbyShow(true)"', 'id="sb-mic"', 'id="sb-cam"', 'id="sb-last"'):
            assert needle in page, needle

    def test_its_text_is_sized_by_the_screen(self):
        """Nothing on it is in fixed small type: every size is a share of the screen's width."""
        import re
        page = self.page()
        css = page[page.index("#standby { display: none; }"):page.index(".sb-btn.pad-focus")]
        css = re.sub(r"#sb-main [^{};]*\.gg-lockup[^{};]*\{[^}]*\}", "", css)      # the signature is sized by the room beside the code (test_look)
        sizes = re.findall(r"font-size: ([^;]+);", css)
        assert sizes and all(s.endswith("vw") and float(s[:-2]) >= 1.6 for s in sizes), sizes

    async def test_where_the_remote_is(self, server):
        """The screen is told the address a phone on the network would use, or nothing if there is no network."""
        import json
        from unittest.mock import MagicMock
        request = MagicMock()
        request.url.port = 8000
        url = json.loads((await server._handle_remote_address(request)).text)["url"]
        assert url == "" or (url.startswith("http://") and url.endswith(":8000/remote") and "127.0.0.1" not in url)

    async def test_a_code_to_scan_without_the_tool(self, server, monkeypatch):
        """Without qrencode (Windows, a Mac) the code is drawn by our own qr.py, with the setting to open at in it."""
        from unittest.mock import MagicMock

        import autocue.server as module
        from autocue.qr import qr_svg
        monkeypatch.setattr(module.shutil, "which", lambda name: None)
        monkeypatch.setattr(server, "_remote_url", lambda request: "http://10.0.0.5:8000/remote")
        request = MagicMock()
        request.query = {"to": "dl-folder"}
        answer = await server._handle_remote_qr(request)
        assert answer.status == 200 and answer.content_type == "image/svg+xml"
        assert answer.text == qr_svg("http://10.0.0.5:8000/remote#set=dl-folder", border=2)
        request.query = {"to": "x'; rm"}
        assert (await server._handle_remote_qr(request)).status == 400

    async def test_no_code_without_a_network(self, server, monkeypatch):
        """With no address to give there is no code either."""
        from unittest.mock import MagicMock
        monkeypatch.setattr(server, "_remote_url", lambda request: "")
        assert (await server._handle_remote_qr(MagicMock())).status == 404

    def test_it_says_where_the_footage_and_the_edit_have_got_to(self):
        """The ready screen has the footage and the edit of the open recording, and a pane of things to do about them."""
        page = self.page()
        for needle in ('id="sb-last-more"', 'id="sb-footage"', "onclick=\"footageDo('copy')\"",
                       "onclick=\"footageDo('make')\"", "onclick=\"footageDo('send')\"", "onclick=\"footageDo('eject')\"",
                       "onclick=\"footageDo('auto')\"", "onclick=\"footageDo('autoedit')\"", "setInterval(footageLoad, 3000);",
                       'mxPost("recordings", "/jobs", { stamp: n.open.stamp, stage: stages[what] })'):
            assert needle in page, needle

    def test_the_controller_lands_on_a_button_that_is_showing(self):
        """The highlight starts on Start (or the loaded script in the list), never on the hidden editor's button; B goes back."""
        page = self.page()
        assert "items.find(el => el.matches('#sb-start, .btn-primary'))" in page
        assert "items.find(el => el.matches('#sb-list .now'))" in page
        assert "else standbyShow(true);" in page

    def test_the_small_controls_are_scaled_up_with_the_screen(self):
        """The prompter's toolbar, menus and notices grow with the screen's width instead of staying desk-sized."""
        page = self.page()
        assert "window.innerWidth / 960" in page
        rule = page[page.index("#exit-btn, #transcript-btn, #fullscreen-btn, #timer-display, #take-display"):]
        rule = rule[:rule.index("}")]
        for part in ("#settings-panel", "#takes-panel", "#topline", "#pad-hints", "zoom: var(--ui, 1)"):
            assert part in rule, part


class TestThePromptersMenu:
    """The menu on the prompter's own screen: the whole screen, in groups, in heavy clear type."""

    def page(self):
        from pathlib import Path
        return (Path(__file__).parent.parent / "src" / "autocue" / "static" / "index.html").read_text(encoding="utf-8")

    def test_every_setting_is_in_a_group_with_a_tab(self):
        """Each block of settings belongs to a group, and every group has its button down the side."""
        import re
        page = self.page()
        panel = page[page.index('<div id="settings-panel">'):page.index("<!-- Prompter Mode -->")]
        assert '<div class="settings-section">' not in panel
        groups = set(re.findall(r'class="settings-section" data-group="([a-z]+)"', panel))
        tabs = set(re.findall(r'data-menu="([a-z]+)"', panel))
        drawn = set(re.findall(r'class="mx-group" id="mx-([a-z]+)"', panel))
        assert groups == {"reading", "text", "theme", "glass", "sound", "system", "keep"} and drawn >= {"sound"}         # its headphones are drawn
        assert drawn == {"cameras", "devices", "sound", "cleaning", "footage", "help", "delivery", "storage", "network", "words", "accounts", "system"}
        menu = {entry: re.findall(r"'(\w+)'", names) for entry, names in
                re.findall(r"(\w+): \[([^\]]*)\]", page[page.index("        const MENU = {"):page.index("        const MENU_WHY = {")])}
        assert tabs == set(menu) - {"reading"}      # that one is the short menu over the script
        shown = [g for names in menu.values() for g in names]
        assert set(shown) == groups | drawn and len(shown) == len(set(shown))

    def test_it_covers_the_whole_screen(self):
        """No script beside it: the menu is as wide and as tall as the screen."""
        page = self.page()
        assert "width: calc(100vw / var(--ui, 1)) !important; height: calc(100vh / var(--ui, 1)) !important;" in page
        assert "menuGroup('reading');" in page and 'onclick="menuBack()"' in page

    def test_the_controls_it_had_are_all_still_there(self):
        """Regrouping lost nothing the page's script reads or writes."""
        page = self.page()
        for name in ("setting-fontSize", "setting-fontFamily", "setting-lineHeight", "setting-pastLines", "setting-futureLines",
                     "setting-mirrorHorizontal", "setting-mirrorVertical", "setting-mirrorMenus", "setting-eyeLine",
                     "setting-showEyeLine", "setting-skipHeaders", "setting-restrictVocabulary", "setting-saveTranscript",
                     "audio-device-select", "audio-channel-select", "transcription-provider-select",
                     "transcription-model-select", "setting-highlightColor", "setting-textColor", "setting-dimColor",
                     "setting-backgroundColor", "save-config-btn", "overlay-actions", "settings-close-btn"):
            assert page.count(f'id="{name}"') == 1, name
        assert page.count("data-power=") >= 3

    def test_the_toolbar_is_one_row(self):
        """Stop, the timer, the count and Menu sit in one row sized by their contents, not at fixed places."""
        page = self.page()
        bar = page[page.index('<div id="topbar"'):page.index('<div id="takes-panel"')]
        for name in ("exit-btn", "transcript-btn", "fullscreen-btn", "timer-display", "take-display", "prompter-settings-btn"):
            assert f'id="{name}"' in bar, name
        assert "position: static !important" in page

    def test_one_clear_typeface(self):
        """Menus and controls use the heavy sans, not the thin typewriter face."""
        page = self.page()
        assert "--ui-font: var(--gg-font);" in page
        assert "font-family: var(--ui-font) !important;" in page

    def test_no_bar_of_controller_hints(self):
        """the user found the hint bar in the way: it is never shown; the bindings are in the menu."""
        page = self.page()
        assert "<b>LB RB</b>" not in page and "PAD_HINT_SHOW_MS" not in page
        assert 'id="mx-help"' in page

    def test_the_toolbar_is_facts_unless_a_mouse_is_in_use(self):
        """While reading only the time and the count show; the buttons appear with a moving mouse."""
        page = self.page()
        assert "body:not(.mouse) #topbar button { display: none !important; }" in page
        assert "document.body.classList.add('mouse');" in page
        assert "#prompter-container.active::before" in page

    def test_lb_and_rb_change_the_menu_group(self):
        """In the menu the shoulder buttons step through its groups; Menu starts from the ready screen."""
        page = self.page()
        assert "if (!padMenuGroupStep(i === 5 ? 1 : -1)) padJumpSection(i === 5 ? 1 : -1);" in page
        assert "classList.contains('standby')) standbyStart();" in page

    def test_everything_the_remote_sets_can_be_set_here(self):
        """Each setting of the phone remote's settings page has its control in the prompter's own menu."""
        page = self.page()
        for control in ("cam-backend", "ft-card", "ft-after", "ft-proxies", "ft-ftp", "dl-dest", "dl-byscript",
                        "dl-clips", "dl-proxies", "dl-role", "dl-limit", "dl-folder", "dl-emails", "ho-on",
                        "ho-to", "ho-clips", "ho-proxies", "media-drive", "lc-enabled", "lc-audio",
                        "lc-auto", "lc-pause", "on-enabled", "on-region", "cl-auto", "cl-preset", "cl-noise", "cl-learn",
                        "cl-rumble", "cl-clicks", "cl-deess", "cl-level", "cl-loudness", "cl-ceiling", "cl-bits"):
            assert f"'{control}': v => [" in page, control
        for press in ("cam-scan", "cam-pair", "cam-forget", "ft-eject", "dl-signin", "dl-signout", "dev-scan", "dev-pair",
                      "dev-auto", "wifi-scan", "wifi-join", "wifi-hotspot", "on-phone", "type-here"):
            assert f"'{press}': " in page, press
        # A recording's own work is asked for from the list of recordings on the ready screen
        assert "await mxPost('recordings', '/jobs', { stamp, stage: act.dataset.act })" in page

    def test_keys_are_never_typed_or_shown_on_the_screen(self):
        """Keys and secrets go to the phone: the screen has no box for them and asks for nothing that returns them."""
        page = self.page()
        menu = page[page.index("const MX_SOURCES"):page.index("// ---------------------------------------------------- the ready screen")]
        for secret in ("client-secret", "/delivery/client", "lc-key-save", "/line-check/key", "/online/key"):
            assert secret not in menu, secret
        assert "mxBtn('on-phone'" in menu and "'dl-client-id'" in menu and "'lc-key'" in menu and "'on-key'" in menu

    def test_the_remote_opens_at_the_setting_asked_for(self):
        """The code on the prompter's screen opens the phone remote at that setting."""
        from pathlib import Path
        remote = (Path(__file__).parent.parent / "src" / "autocue" / "static" / "remote.html").read_text(encoding="utf-8")
        assert "#set=([a-z0-9-]{1,40})" in remote
        for name in ("dl-folder", "dl-emails", "dl-client-id", "lc-key", "on-key", "st-places", "wifi-status"):
            assert f'id="{name}"' in remote, name

    async def test_the_code_can_point_at_a_setting(self, server, monkeypatch):
        """/remote-qr.svg?to=name adds the setting to the address; anything but a plain name is refused."""
        from unittest.mock import MagicMock
        import autocue.server as module
        monkeypatch.setattr(server, "_remote_url", lambda request: "http://10.0.0.5:8000/remote")
        monkeypatch.setattr(module.shutil, "which", lambda name: "qrencode")
        asked = []

        class Done:
            returncode = 0

            async def communicate(self):
                return b"<svg/>", b""

        async def fake(*cmd, **kwargs):
            asked.append(cmd[-1])
            return Done()
        monkeypatch.setattr(module.asyncio, "create_subprocess_exec", fake)
        request = MagicMock()
        request.query = {"to": "dl-folder"}
        assert (await server._handle_remote_qr(request)).status == 200
        assert asked == ["http://10.0.0.5:8000/remote#set=dl-folder"]
        request.query = {"to": "x'; rm"}
        assert (await server._handle_remote_qr(request)).status == 400
        request.query = {}
        assert (await server._handle_remote_qr(request)).status == 200 and asked[-1] == "http://10.0.0.5:8000/remote"

    def test_changing_network_is_asked_twice(self):
        """The hotspot and joining a network take the prompter off its network: each needs a second press."""
        page = self.page()
        assert "if (mxArmed('wifi-hotspot:' + arg, 'network'))" in page and "if (mxArmed('wifi-join:' + arg, 'network'))" in page

    def test_the_highlight_never_gets_stuck_in_the_menu(self):
        """Up and down walk the controls in order, the groups show as they are reached, and left goes back to them."""
        page = self.page()
        assert "if (padMenuMove(items, cur, dir)) return;" in page
        move = page[page.index("function padMenuMove(items, cur, dir) {"):page.index("// Move the highlight to the nearest control in that direction")]
        assert "const next = body[body.indexOf(cur) + step];" in move          # in order, not by where they sit
        assert "if (next.dataset.menu) menuGroup(next.dataset.menu);" in move   # the group shows as its tab is reached
        assert "else if (dir === 'left') padFocus(tabs.find(el => el.classList.contains('on')) || tabs[0]);" in move

    def test_the_menu_is_one_column(self):
        """Cards run the full width, one under the other, and their buttons are stacked."""
        page = self.page()
        assert "#menu-body { overflow-y: auto; padding: 20px 24px; display: grid; grid-template-columns: minmax(0, 1fr);" in page
        assert ".mx-btns { display: flex; flex-direction: column;" in page


class TestThePagesFollowTheServer:
    """After a restart the pages must not go on showing a read, and a lost connection is said."""

    @staticmethod
    def page(name):
        from pathlib import Path
        return (Path(__file__).parent.parent / "src" / "autocue" / "static" / name).read_text(encoding="utf-8")

    def test_the_prompter_page_leaves_the_read_when_the_server_is_idle(self):
        page = self.page("index.html")
        idle = page[page.index("function serverIdle() {"):page.index("// Said when the connection to the prompter is lost")]
        for needle in ("waitingForModelLoad = false;", "getElementById('loading-overlay').classList.remove('visible');",
                       "if (prompterActive() && !previewing) leavePrompterView();", "else if (!prompterActive()) stopTimer();"):
            assert needle in idle, needle
        init = page[page.index("case 'init':"):page.index("case 'line_check_state':")]
        assert "if (!data.prompting) serverIdle();" in init
        state = page[page.index("case 'prompting_state':"):page.index("case 'paused':")]
        assert "if (!data.prompting) serverIdle();" in state

    def test_the_prompter_page_says_when_the_connection_is_lost(self):
        page = self.page("index.html")
        assert '<div id="conn-lost">No connection to the prompter, reconnecting</div>' in page
        assert "ws.onopen = () => { console.log('WebSocket connected'); connLost(false); };" in page
        close = page[page.index("ws.onclose = () => {"):page.index("ws.onerror")]
        assert "connLost(true);" in close
        lost = page[page.index("function connLost(lost) {"):page.index("function handleMessage(data) {")]
        assert "reading.classList.contains('mirror-h')" in lost and "body.contains('menus-mirror-h')" in lost   # turned as the text is
        css = page[page.index("#conn-lost {"):page.index("#conn-lost.show")]
        assert "bottom: 1.2vh" in css and "pointer-events: none" in css        # at the foot, never over the text

    def test_the_remote_says_reconnecting_and_does_not_show_on_air_from_old_news(self):
        page = self.page("remote.html")
        assert '<div id="conn-bar" role="status">Reconnecting to the prompter</div>' in page
        assert "body.offline .ctl { opacity: .35; pointer-events: none; }" in page
        close = page[page.index("sock.onclose = () => {"):page.index("sock.onmessage")]
        assert "document.body.classList.add('offline');" in close and "renderState();" in close
        assert "document.body.classList.remove('offline'); renderState();" in page
        render = page[page.index("function renderState() {"):page.index("const start = $('start-btn');")]
        assert render.index("contains('offline')") < render.index("'On air'")


class TestDeleteSessionWarns:
    def test_a_session_that_was_never_sent_says_so_before_it_goes(self):
        """Storage's Delete session: the second press reads "Not uploaded. Delete?" unless the session is on Google Drive."""
        page = (Path(__file__).parents[1] / "src/autocue/static/remote.html").read_text(encoding="utf-8")
        assert "${on ? sure || 'Sure?' : label}" in page
        assert "r.sent ? '' : 'Not uploaded. Delete?'" in page and "so this is the only copy" in page
