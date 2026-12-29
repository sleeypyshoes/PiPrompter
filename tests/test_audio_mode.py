"""
The two modes: video (the cameras roll with the read) and audio (sound
only). In audio mode the cameras are not brought up or rolled (their
settings are kept for video mode), the footage stage has nothing to do,
each recording says which mode it was made in, and the screens show that
the sound is being recorded.
"""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from autocue import pipeline as pipeline_mod
from autocue.config import DEFAULT_CONFIG, MODES
from tests.test_recorder import ONE, FakeCamera, Request, body, settle  # noqa: F401
from tests.test_recorder import server as server  # noqa: F401 - the fixture

PAGE = Path(__file__).parent.parent / "src" / "autocue" / "static"


def page(name: str = "index.html") -> str:
    return (PAGE / name).read_text(encoding="utf-8")


def between(text: str, start: str, end: str) -> str:
    at = text.index(start)
    return text[at:text.index(end, at + len(start))]


async def read_a_line(server) -> None:
    check = server.line_check
    await server._on_script_message(None, {"text": "One two three. Four five six."})
    await server._on_start_prompting_message(None, {})
    check.on_position(check.sentences[0].first_raw)
    check.on_position(check.sentences[0].last_raw + 1)
    await check.tick(None, flush=True)
    await server._on_stop_prompting_message(None, {})
    check.settle()


class TestTheSetting:
    def test_the_modes_are_video_and_audio_and_video_is_the_default(self):
        assert MODES == ("video", "audio")
        assert DEFAULT_CONFIG["mode"] == "video"

    async def test_it_is_told_to_the_screens(self, server):
        state = body(await server._handle_mode(None))
        assert state == {"mode": "video"}
        assert body(await server._handle_recorder(None))["mode"] == "video"

    async def test_switching_saves_it(self, server):
        state = body(await server._handle_mode_save(Request({"mode": "audio"})))
        assert state["mode"] == "audio" and server.saved["mode"] == "audio"
        assert [m for m in server.sent if m["type"] == "recorder_state"][-1]["mode"] == "audio"
        state = body(await server._handle_mode_save(Request({"mode": "video"})))
        assert state["mode"] == "video" and server.saved["mode"] == "video"

    async def test_nonsense_is_refused(self, server):
        assert (await server._handle_mode_save(Request({"mode": "radio"}))).status == 400
        assert (await server._handle_mode_save(Request(None))).status == 400
        assert "mode" not in server.saved

    async def test_not_while_reading(self, server):
        await server._on_script_message(None, {"text": "One two three. Four five six."})
        await server._on_start_prompting_message(None, {})
        answer = await server._handle_mode_save(Request({"mode": "audio"}))
        assert answer.status == 409 and "Stop the prompter first" in body(answer)["error"]
        await server._on_stop_prompting_message(None, {})

    async def test_the_sound_of_each_run_is_kept(self, server):
        server.saved["line_check"] = {"keep_audio": False}
        await server._handle_mode_save(Request({"mode": "audio"}))
        assert server.saved["line_check"]["keep_audio"] is True

    def test_a_settings_file_with_no_mode_or_a_wrong_one_is_video(self, tmp_path, monkeypatch):
        from autocue.server import WebServer
        for kept in ({}, {"mode": "radio"}, {"mode": None}):
            monkeypatch.setattr("autocue.server.load_config", lambda kept=kept: dict(kept))
            srv = WebServer(samples_dir=str(tmp_path / "samples"), takes_dir=str(tmp_path / "takes"))
            assert srv.mode == "video"

    def test_the_first_name_for_audio_mode_still_reads_as_audio(self, tmp_path, monkeypatch):
        """For a day the mode was saved as voiceover: a settings file from then is audio mode."""
        from autocue.server import WebServer
        monkeypatch.setattr("autocue.server.load_config", lambda: {"mode": "voiceover"})
        srv = WebServer(samples_dir=str(tmp_path / "samples"), takes_dir=str(tmp_path / "takes"))
        assert srv.mode == "audio" and srv.line_check.mode == "audio"


class TestTheCameras:
    async def test_they_are_not_brought_up_in_audio_mode_and_come_back_in_video(self, server):
        await server._handle_recorder_pair(Request({"address": ONE}))
        await settle()
        assert server.recorder.name == "sony_ble"
        await server._handle_mode_save(Request({"mode": "audio"}))
        await settle()
        assert server.recorder.name == "off"
        # The cameras set up are kept, for video mode
        assert server.saved["recorder"]["backend"] == "sony_ble"
        assert server.saved["recorder"]["cameras"] == [{"name": "A", "address": ONE}]
        await server._handle_mode_save(Request({"mode": "video"}))
        await settle()
        assert server.recorder.name == "sony_ble"
        await server.recorder.close()

    async def test_a_read_in_audio_mode_rolls_nothing(self, server):
        await server._handle_recorder_pair(Request({"address": ONE}))
        await settle()
        await server._handle_mode_save(Request({"mode": "audio"}))
        await settle()
        await server._on_script_message(None, {"text": "One two three. Four five six."})
        await server._on_start_prompting_message(None, {})
        await server._recorder_task
        assert not server.cameras[ONE].recording
        await server._on_stop_prompting_message(None, {})
        await server._recorder_task

    async def test_choosing_cameras_in_audio_mode_saves_them_and_still_rolls_nothing(self, server):
        await server._handle_mode_save(Request({"mode": "audio"}))
        state = body(await server._handle_recorder_save(Request({"backend": "usb"})))
        assert server.saved["recorder"]["backend"] == "usb"
        assert server.recorder.name == "off" and state["mode"] == "audio"
        # The screens show the cameras as set up, not the nothing brought up
        assert state["backend"] == "usb"

    async def test_the_cameras_set_up_are_listed_but_not_connected(self, server):
        await server._handle_recorder_pair(Request({"address": ONE}))
        await settle()
        await server._handle_mode_save(Request({"mode": "audio"}))
        state = body(await server._handle_recorder(None))
        assert state["backend"] == "sony_ble"
        assert [(c["name"], c["connected"]) for c in state["cameras"]] == [("A", False)]


class TestEachRecordingSaysItsMode:
    async def test_the_session_file_has_the_mode(self, server):
        await server._handle_mode_save(Request({"mode": "audio"}))
        check = server.line_check
        assert check.mode == "audio"
        await read_a_line(server)
        about = json.loads((check.out_dir / f"session_{check.stamp}.json").read_text(encoding="utf-8"))
        assert about["mode"] == "audio"
        assert server.sound_only(check.stamp) is True
        assert server.sound_only("2001-01-01_00-00-00") is False

    @pytest.mark.parametrize("made, then", [("audio", "video"), ("video", "audio")])
    async def test_switching_afterwards_leaves_the_open_recording_as_it_was_made(self, server, made, then):
        """A sound-only freestyle became a filmed one when Record was put back, and was given other shoots' clips (28 Dec 2026)."""
        check = server.line_check
        await server._handle_mode_save(Request({"mode": made}))
        await read_a_line(server)
        await server._on_stop_prompting_message(None, {})
        await server._handle_mode_save(Request({"mode": then}))
        check._save()
        check.settle()
        assert server.mode == then and server.sound_only(check.stamp) is (made == "audio")

    @pytest.mark.parametrize("runs, sound_only", [(("audio", "audio"), True), (("audio", "video"), False), (("video", "audio"), False)])
    async def test_a_recording_carried_on_is_sound_only_if_every_run_is(self, server, runs, sound_only):
        """One filmed run has clips to come, whatever the others are."""
        check = server.line_check
        for mode in runs:
            await server._handle_mode_save(Request({"mode": mode}))
            await read_a_line(server)
            await server._on_stop_prompting_message(None, {})
        check.settle()
        assert server.sound_only(check.stamp) is sound_only

    async def test_a_recording_from_the_day_it_was_called_voiceover_is_sound_only(self, server):
        check = server.line_check
        await read_a_line(server)
        path = check.out_dir / f"session_{check.stamp}.json"
        about = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps({**about, "mode": "voiceover"}), encoding="utf-8")
        assert server.sound_only(check.stamp) is True


class TestTheFootageStage:
    async def test_a_sound_only_recording_has_no_footage_to_copy(self, server):
        server.footage.sound_only = lambda stamp: stamp == "2026-12-06_10-00-00"
        job = {"stamp": "2026-12-06_10-00-00", "stages": {}, "facts": {}}
        with pytest.raises(pipeline_mod.Skip, match="Sound only"):
            await server.footage.work(job, server.pipeline)

    def test_the_server_tells_the_footage_stage_which_are_sound_only(self, server):
        assert server.footage.sound_only == server.sound_only


class TestTheScreensAreToldTheSoundIsBeingRecorded:
    """With no camera to say REC, the screens go by the run's own recording."""

    async def test_the_state_says_whether_sound_is_being_recorded(self, server):
        assert body(await server._handle_recorder(None))["sound"] is False
        server.line_check.master = SimpleNamespace(path=Path("run_01.wav"))
        assert body(await server._handle_recorder(None))["sound"] is True
        server.line_check.master = None

    async def test_the_screens_hear_when_it_begins_and_ends(self, server):
        check = server.line_check
        before = len([m for m in server.sent if m["type"] == "recorder_state"])
        check.begin_master(SimpleNamespace(path=Path("run_01.wav"), began=None, rate=48000, seconds=1.0))
        await settle()
        told = [m for m in server.sent if m["type"] == "recorder_state"]
        assert len(told) == before + 1 and told[-1]["sound"] is True
        check.end_master()
        await settle()
        told = [m for m in server.sent if m["type"] == "recorder_state"]
        assert len(told) == before + 2 and told[-1]["sound"] is False

    def test_a_take_log_by_itself_needs_nobody_to_tell(self, tmp_path):
        from autocue.linecheck import LineCheck

        async def nobody(message):
            return None
        check = LineCheck(tmp_path, nobody)
        check.begin_master(SimpleNamespace(path=tmp_path / "run_01.wav", seconds=0.0))
        check.end_master()

    def test_the_prompter_shows_rec_for_sound_in_audio_mode(self):
        badge = between(page(), "case 'recorder_state': {", "break;")
        assert "const sound = data.mode === 'audio' && !!data.sound;" in badge
        assert "badge.hidden = !rolling && !sound;" in badge
        assert "data.recording || sound ? '● REC'" in badge

    def test_the_remote_shows_rec_for_sound_in_audio_mode(self):
        remote = between(page("remote.html"), "function renderRec()", "async function recRequest(")
        assert "const sound = rec.mode === 'audio' && !!rec.sound;" in remote
        assert "rec.recording || sound ? ' on'" in remote
        assert "rec.recording || sound ? '● REC'" in remote


class TestTheReadyScreen:
    def test_it_knows_the_mode(self):
        see = between(page(), "function standbySee(data)", "function standbyAll()")
        assert "standby.mode = data.mode" in see

    def test_the_switch_is_a_toggle_of_the_two_modes(self):
        # The tile opens Microphone and cameras, which has a button for each
        ready = between(page(), '<div id="sb-tiles">', '<div id="sb-now">')
        assert "id=\"sb-mode\" onclick=\"standbyCams(true)\"" in ready
        render = between(page(), "function renderStandby()", "async function standbyMode(mode)")
        assert "camSay('Cameras off', 'off')" in render and "else await standbyMode(to); }" in page()

    def test_a_press_on_the_mode_it_is_in_does_nothing(self):
        act = between(page(), "async function standbyMode(mode)", "function standbyShow(on)")
        assert "if (mode === standby.mode) return;" in act
        assert "fetch('/mode', { method: 'POST'" in act and "JSON.stringify({ mode })" in act

    def test_audio_mode_says_so_and_the_camera_row_says_it_is_off(self):
        """The row stays where it is, so nothing below it moves when the mode is changed."""
        render = between(page(), "function renderStandby()", "async function standbyMode(mode)")
        assert "const audio = standby.mode === 'audio';" in render
        assert "cam === 'off' ? 'Sound only'" in render
        assert "].forEach(id => { document.getElementById(id).hidden = audio; });" not in render
        assert "hasScript || ptFree() ? (audio ? 'Ready: sound only' : 'Ready') : 'No script'" in render
        assert "kicker === 'No script'" in render

    def test_what_was_recorded_is_the_sound(self):
        """It says what has been recorded, so the reader knows the read was kept."""
        now = between(page(), "function footageNow()", "function renderNow()")
        assert 'const audio = standby.mode === "audio";' in now and "if (audio) {" in now
        assert '"Nothing recorded yet"' in now and '"Recorded: "' in now
        assert "else if (n.audio) {" in between(page(), "function renderLast()", "async function standbyMode(mode)")

    def test_it_says_nothing_of_the_camera_in_audio_mode(self):
        """Not "skipped, nothing has arrived from the camera": there is no camera in it."""
        now = between(page(), "function footageNow()", "function renderNow()")
        assert "let first = footage;" in now
        sound = now[now.index("if (audio) {"):now.index("const told =")]
        assert "ingest" not in sound and "footage" not in sound
        render = between(page(), "function renderFootage()", "async function footageDo(")
        assert 'document.getElementById("sb-ft-r-footage").hidden = n.audio;' in render
        assert 'btn("sb-ft-copy",' in render and "!n.audio && idle(n.ingest)" in render

    def test_the_pane_of_the_recording_is_there_in_both_modes_under_the_name_that_fits(self):
        """The button keeps its place and its width, so the ones after it do not move."""
        render = between(page(), "function renderStandby()", "async function standbyMode(mode)")
        # It is the Last recording tile, always there
        assert "sb-footage-btn" not in render
        assert '<button class="sb-btn sb-tile" id="sb-footage-btn" onclick="standbyFootage(true)">' in page()

    def test_the_buttons_keep_the_bottom_whatever_the_tiles_say(self):
        text = page()
        assert "#sb-tiles { flex: 1 1 auto; min-height: 0;" in text
        assert "#sb-main #sb-now, #sb-main #sb-foot { flex: none; }" in text
        # What is going on has its room whether or not anything is: it shows without pushing
        assert "#sb-now { margin-top: 1.6vh;" in text and "visibility: hidden; }" in text
        assert "#sb-now.show { visibility: visible; }" in text

    def test_the_buttons_keep_to_one_row(self):
        """At most five, never wrapping: a second row ran into the status rows and the phone's code (2026-12-21)."""
        text = page()
        assert "#sb-main #sb-actions { flex-wrap: nowrap; min-width: 0; }" in text
        actions = between(text, '<div id="sb-actions">', 'id="sb-mover"')
        assert actions.count("<button") == 4 and "two-rows" not in text

    def test_the_menu_has_it_with_the_cameras(self):
        draw = between(page(), "            cameras(d) {", "            footage(d) {")
        assert "mxPick('mode', 'Record', rec.mode || 'video'" in draw
        assert "['audio', 'Sound only']" in draw
        assert "'mode': v => ['cameras', '/mode', { mode: v }]" in page()

    def test_the_menu_is_shorter_in_audio_mode(self):
        """No camera cards and no Footage group: there is nothing of theirs to set."""
        draw = between(page(), "            cameras(d) {", "            footage(d) {")
        assert "if (audio) return mode;" in draw
        assert "document.getElementById('mx-footage').hidden = standby.mode === 'audio';" in page()
        assert ".mx-group[hidden] { display: none; }" in page()


class TestTheRemote:
    def test_it_has_the_mode_with_the_cameras(self):
        remote = page("remote.html")
        assert 'id="set-mode"' in remote
        assert '<option value="audio">Sound only</option>' in remote
        assert "$('set-mode').value = rec.mode || 'video';" in remote
        assert "await recRequest('/mode', { mode: e.target.value })" in remote

    def test_audio_mode_has_a_shorter_list_of_settings(self):
        """The sections that are only about cameras and their cards are put away."""
        remote = page("remote.html")
        assert "const VIDEO_ONLY = ['Camera Control', 'USB Webcam', 'Footage', 'Card reader', 'Camera Wi-Fi'];" in remote
        assert "sec.dataset.sec = name;" in remote
        draw = between(remote, "function renderRec()", "$('cam-list').innerHTML")
        assert "document.querySelectorAll('.set-sec').forEach(s => { s.hidden = audio && VIDEO_ONLY.includes(s.dataset.sec); });" in draw

    def test_no_screen_still_says_voiceover_for_the_mode(self):
        """The word is a preset of the sound cleaning now, and only that."""
        for name in ("index.html", "remote.html"):
            text = page(name).lower()
            assert "voiceover mode" not in text and "'voiceover', 'voiceover:" not in text, name
            assert 'value="voiceover"' not in text and "mode === 'voiceover'" not in text, name


class TestASoundOnlyFreestyle:
    """The cameras came up for a freestyle with Record on sound only, and there was no choosing it for one alone (28 Dec 2026)."""

    @pytest.mark.parametrize("record, asked, sound_only", [("audio", False, True), ("video", True, True), ("video", False, False)])
    async def test_it_says_so_rolls_nothing_and_leaves_record_as_it_was(self, server, record, asked, sound_only):
        await server._handle_recorder_pair(Request({"address": ONE}))
        await settle()
        await server._handle_mode_save(Request({"mode": record}))
        await settle()
        server.sent.clear()
        await server._on_start_freestyle_message(None, {"sound": asked})
        if server._recorder_task is not None:
            await server._recorder_task
        assert server.cameras[ONE].recording is not sound_only
        assert server.free.state()["sound"] is sound_only and server.line_check.mode == ("audio" if sound_only else "video")
        assert next(m for m in server.sent if m["type"] == "prompting_state")["sound"] is sound_only
        assert server.assist.now()["sound_only"] is sound_only
        await server.free.stop()
        await server._recorder_task if server._recorder_task is not None else None
        assert server.mode == record == server.mode_now()
        await server.recorder.close()

    async def test_another_app_can_ask_for_one(self, server):
        """Claude had to change Record and put it back."""
        assert await server.spoken.do("freestyle", sound=True) == (True, "Recording sound only, without a script")
        assert server.free.sound_only and server.mode == "video"
        server.assist.starts_in = server.assist.view_in = 0
        assert (await server.assist.begun())["sound_only"] is True       # so that it can be told from one too old to know
        await server.free.stop()

    async def test_cameras_stopped_in_multicam_do_not_end_it(self, server):
        """They are no part of it."""
        await server._on_start_freestyle_message(None, {"sound": True})
        await server.free.cameras_recording(False)
        assert server.free.on
        await server.free.stop()

    async def test_one_begun_in_multicam_is_filmed_whatever_record_says(self, server):
        await server._handle_mode_save(Request({"mode": "audio"}))
        await server.free.start("multicam")
        assert server.line_check.mode == "video" and not server.free.sound_only
        await server.free.stop(cameras=False)
