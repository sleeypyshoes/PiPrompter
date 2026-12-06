"""
Voiceover mode: the prompter records sound only. The cameras are not
brought up or rolled (their settings are kept for video mode), the footage
stage has nothing to do, and each recording says which mode it was made in.
"""

import json
from pathlib import Path

import pytest

from autocue import pipeline as pipeline_mod
from autocue.config import DEFAULT_CONFIG
from tests.test_recorder import ONE, FakeCamera, Request, body, settle  # noqa: F401
from tests.test_recorder import server as server  # noqa: F401 - the fixture

PAGE = Path(__file__).parent.parent / "src" / "autocue" / "static"


def page(name: str = "index.html") -> str:
    return (PAGE / name).read_text(encoding="utf-8")


def between(text: str, start: str, end: str) -> str:
    at = text.index(start)
    return text[at:text.index(end, at + len(start))]


class TestTheSetting:
    def test_video_is_the_default(self):
        assert DEFAULT_CONFIG["mode"] == "video"

    async def test_it_is_told_to_the_screens(self, server):
        state = body(await server._handle_mode(None))
        assert state == {"mode": "video"}
        assert body(await server._handle_recorder(None))["mode"] == "video"

    async def test_switching_saves_it(self, server):
        state = body(await server._handle_mode_save(Request({"mode": "voiceover"})))
        assert state["mode"] == "voiceover" and server.saved["mode"] == "voiceover"
        assert [m for m in server.sent if m["type"] == "recorder_state"][-1]["mode"] == "voiceover"
        state = body(await server._handle_mode_save(Request({"mode": "video"})))
        assert state["mode"] == "video" and server.saved["mode"] == "video"

    async def test_nonsense_is_refused(self, server):
        assert (await server._handle_mode_save(Request({"mode": "radio"}))).status == 400
        assert (await server._handle_mode_save(Request(None))).status == 400
        assert "mode" not in server.saved

    async def test_not_while_reading(self, server):
        await server._on_script_message(None, {"text": "One two three. Four five six."})
        await server._on_start_prompting_message(None, {})
        answer = await server._handle_mode_save(Request({"mode": "voiceover"}))
        assert answer.status == 409 and "Stop the prompter first" in body(answer)["error"]
        await server._on_stop_prompting_message(None, {})

    async def test_the_sound_of_each_run_is_kept(self, server):
        server.saved["line_check"] = {"keep_audio": False}
        await server._handle_mode_save(Request({"mode": "voiceover"}))
        assert server.saved["line_check"]["keep_audio"] is True

    def test_a_settings_file_with_no_mode_or_a_wrong_one_is_video(self, tmp_path, monkeypatch):
        from autocue.server import WebServer
        for kept in ({}, {"mode": "radio"}, {"mode": None}):
            monkeypatch.setattr("autocue.server.load_config", lambda kept=kept: dict(kept))
            srv = WebServer(samples_dir=str(tmp_path / "samples"), takes_dir=str(tmp_path / "takes"))
            assert srv.mode == "video"


class TestTheCameras:
    async def test_they_are_not_brought_up_in_voiceover_and_come_back_in_video(self, server):
        await server._handle_recorder_pair(Request({"address": ONE}))
        await settle()
        assert server.recorder.name == "sony_ble"
        await server._handle_mode_save(Request({"mode": "voiceover"}))
        await settle()
        assert server.recorder.name == "off"
        # The cameras set up are kept, for video mode
        assert server.saved["recorder"]["backend"] == "sony_ble"
        assert server.saved["recorder"]["cameras"] == [{"name": "A", "address": ONE}]
        await server._handle_mode_save(Request({"mode": "video"}))
        await settle()
        assert server.recorder.name == "sony_ble"
        await server.recorder.close()

    async def test_a_read_in_voiceover_rolls_nothing(self, server):
        await server._handle_recorder_pair(Request({"address": ONE}))
        await settle()
        await server._handle_mode_save(Request({"mode": "voiceover"}))
        await settle()
        await server._on_script_message(None, {"text": "One two three. Four five six."})
        await server._on_start_prompting_message(None, {})
        await server._recorder_task
        assert not server.cameras[ONE].recording
        await server._on_stop_prompting_message(None, {})
        await server._recorder_task

    async def test_choosing_cameras_in_voiceover_saves_them_and_still_rolls_nothing(self, server):
        await server._handle_mode_save(Request({"mode": "voiceover"}))
        state = body(await server._handle_recorder_save(Request({"backend": "usb"})))
        assert server.saved["recorder"]["backend"] == "usb"
        assert server.recorder.name == "off" and state["mode"] == "voiceover"
        # The screens show the cameras as set up, not the nothing brought up
        assert state["backend"] == "usb"

    async def test_the_cameras_set_up_are_listed_but_not_connected(self, server):
        await server._handle_recorder_pair(Request({"address": ONE}))
        await settle()
        await server._handle_mode_save(Request({"mode": "voiceover"}))
        state = body(await server._handle_recorder(None))
        assert state["backend"] == "sony_ble"
        assert [(c["name"], c["connected"]) for c in state["cameras"]] == [("A", False)]


class TestEachRecordingSaysItsMode:
    async def test_the_session_file_has_the_mode(self, server):
        await server._handle_mode_save(Request({"mode": "voiceover"}))
        check = server.line_check
        assert check.mode == "voiceover"
        await server._on_script_message(None, {"text": "One two three. Four five six."})
        await server._on_start_prompting_message(None, {})
        check.on_position(check.sentences[0].first_raw)
        check.on_position(check.sentences[0].last_raw + 1)
        await check.tick(None, flush=True)
        await server._on_stop_prompting_message(None, {})
        check.settle()
        about = json.loads((check.out_dir / f"session_{check.stamp}.json").read_text(encoding="utf-8"))
        assert about["mode"] == "voiceover"
        assert server.voiceover(check.stamp) is True
        assert server.voiceover("2001-01-01_00-00-00") is False

    async def test_switching_with_a_recording_open_marks_it_too(self, server):
        check = server.line_check
        await server._on_script_message(None, {"text": "One two three. Four five six."})
        await server._on_start_prompting_message(None, {})
        check.on_position(check.sentences[0].first_raw)
        check.on_position(check.sentences[0].last_raw + 1)
        await check.tick(None, flush=True)
        await server._on_stop_prompting_message(None, {})
        check.settle()
        assert server.voiceover(check.stamp) is False
        await server._handle_mode_save(Request({"mode": "voiceover"}))
        check.settle()
        assert server.voiceover(check.stamp) is True


class TestTheFootageStage:
    async def test_a_voiceover_has_no_footage_to_copy(self, server):
        server.footage.voiceover = lambda stamp: stamp == "2026-12-06_10-00-00"
        job = {"stamp": "2026-12-06_10-00-00", "stages": {}, "facts": {}}
        with pytest.raises(pipeline_mod.Skip, match="voiceover"):
            await server.footage.work(job, server.pipeline)

    def test_the_server_tells_the_footage_stage_which_are_voiceovers(self, server):
        assert server.footage.voiceover == server.voiceover


class TestTheReadyScreen:
    def test_it_knows_the_mode(self):
        see = between(page(), "function standbySee(data)", "function standbyAll()")
        assert "standby.mode = data.mode" in see

    def test_the_kicker_and_the_camera_row_say_voiceover(self):
        render = between(page(), "function renderStandby()", "function standbyShow(on)")
        assert "const vo = standby.mode === 'voiceover';" in render
        assert "if (vo) { set('sb-cam', 'Sound only', false); dot('sb-cam-dot', 'off'); }" in render
        assert "hasScript ? (vo ? 'Voiceover' : 'Ready') : 'No script'" in render
        assert "kicker === 'No script'" in render

    def test_the_footage_row_says_none_is_needed(self):
        now = between(page(), "function footageNow()", "function renderFootage()")
        assert 'if (standby.mode === "voiceover") { footage = "None needed: sound only"; off = true; }' in now

    def test_one_button_switches(self):
        ready = between(page(), '<div id="sb-actions">', "</div>")
        assert 'id="sb-mode" onclick="standbyMode()"' in ready
        render = between(page(), "function renderStandby()", "function standbyShow(on)")
        assert "vo ? 'Switch to video' : 'Switch to voiceover'" in render
        act = between(page(), "async function standbyMode()", "function standbyShow(on)")
        assert "fetch('/mode', { method: 'POST'" in act
        assert "mode: standby.mode === 'voiceover' ? 'video' : 'voiceover'" in act

    def test_a_second_row_of_buttons_does_not_run_into_the_phones_code(self):
        assert "#sb-main.two-rows #sb-remote { bottom: 17vw; }" in page()
        rows = between(page(), "function standbyRows()", "window.addEventListener('resize', standbyRows);")
        assert "classList.toggle('two-rows', row.offsetHeight > first.offsetHeight * 1.5)" in rows

    def test_the_menu_has_it_with_the_cameras(self):
        draw = between(page(), "            cameras(d) {", "            footage(d) {")
        assert "mxPick('mode', 'Record', rec.mode || 'video'" in draw
        assert "return mode + mxCard('cameras', 'Camera control', body)" in draw
        # The cameras kept for video mode are not shown as faults
        assert "vo ? 'Not used in voiceover mode'" in draw and "!vo && (!c.connected || !!c.error)" in draw
        assert "'mode': v => ['cameras', '/mode', { mode: v }]" in page()


class TestTheRemote:
    def test_it_has_the_mode_with_the_cameras(self):
        remote = page("remote.html")
        assert 'id="set-mode"' in remote
        assert "$('set-mode').value = rec.mode || 'video';" in remote
        assert "await recRequest('/mode', { mode: e.target.value })" in remote
