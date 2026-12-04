"""
Tests for the phone remote: the /remote page, and the server telling every
screen when prompting starts, stops or pauses so the prompter display
follows a phone.
"""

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
        assert "Autocue Remote" in response.text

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

    async def test_edit_clears_the_file(self, server):
        """After a live edit the script is no longer the file."""
        await server._on_load_sample_message(None, {"filename": "show.md", "source": "extras"})
        await server._on_script_message(None, {"text": "Changed words."})
        assert _of_type(server, "script_updated")[-1]["loadedScript"] is None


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
        assert "function openPadMenu" in html and 'id="pad-hints"' in html
        assert "alert(" not in html
