"""Steady speed: a regular teleprompter, with or without a microphone, and changed to and from the voice in mid-read."""
import asyncio

import pytest

import autocue.main as main_mod
import autocue.server as server_mod
from autocue.follow import Follower
from autocue.main import AutocueApp
from autocue.mover import LOST_AFTER, Mover
from autocue.server import WebServer

TEXT = "\n\n".join(["The harbour opened before sunrise and the boats were already waiting.", "Nobody expected the ferry to carry a piano.",
                    "Engineers measured the bridge twice because the first answer looked wrong.", "Every village along the river keeps its own calendar."] * 3)


@pytest.fixture
async def app(tmp_path, monkeypatch):
    """The real app, its loop turning, no microphone at all and a speech model that will not load."""
    config: dict = {"tracking": {"mover": "steady"}}
    for mod in (server_mod, main_mod):
        monkeypatch.setattr(mod, "load_config", lambda: config)
    monkeypatch.setattr("autocue.mover.load_config", lambda: config)
    monkeypatch.setattr("autocue.mover.save_config", lambda c: True)
    monkeypatch.setattr(server_mod, "save_config", lambda c: True)
    monkeypatch.setattr(main_mod, "sound_cards", lambda: None)
    monkeypatch.setattr(main_mod, "rescan_devices", lambda: None)

    async def no_audio(self, quiet=False, silent=False):
        return False

    def missing(**kwargs):
        raise FileNotFoundError("no model")
    monkeypatch.setattr(AutocueApp, "_start_audio", no_audio)
    monkeypatch.setattr(main_mod, "Transcriber", missing)
    app = AutocueApp(takes_dir=str(tmp_path / "takes"))
    app.server = WebServer(takes_dir=str(tmp_path / "takes"), samples_dir=str(tmp_path / "samples"), scripts_folder=str(tmp_path / "scripts"))
    app.sent, app.config = [], config

    async def capture(message):
        app.sent.append(message)
    app.server.broadcast = capture
    app.server.script_text = TEXT
    await app.server._render_and_broadcast_script()
    app.running = True
    task = asyncio.create_task(app._process_loop())
    await asyncio.sleep(0.1)
    yield app
    app.running = False
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_it_runs_with_no_microphone_and_no_speech_model(app):
    s = app.server
    await s._on_mover_message(None, {"wpm": 300})
    await s._on_start_prompting_message(None, {})
    await asyncio.sleep(1.3)
    assert s.is_prompting                       # following the voice, the same fault stops the read
    assert 3 <= s.take_log.position <= 9
    assert s.line_check.unread_lines() == [] and s.line_check.results == []
    await s._on_pause_message(None, {"paused": True})
    at = s.take_log.position                    # where the pause put it, not the last tick before it
    await asyncio.sleep(0.8)
    assert s.take_log.position == at
    await s._on_pause_message(None, {"paused": False})
    await asyncio.sleep(0.7)
    assert s.take_log.position > at + 1


async def test_the_end_of_the_script_does_not_stop_the_recording(app):
    s = app.server
    s.line_check.settings["end_quiet"] = 0.05
    await s._on_start_prompting_message(None, {})
    s.mover.report(s.total_words - 1)
    s._end_moved(s.total_words - 1)
    await s._on_jump_to_message(None, {"wordIndex": s.total_words - 1})
    await asyncio.sleep(0.8)
    assert s.is_prompting


async def test_a_screen_says_where_its_rows_have_got_to(app):
    s = app.server
    await s._on_start_prompting_message(None, {})
    s.mover._moved = -9
    assert s.mover.report(17.4) and s.take_log.position == 17
    await s._on_jump_to_message(None, {"wordIndex": 3})
    assert not s.mover.report(18.0) and s.take_log.position == 3      # sent before it was told of the jump


async def test_speed_nudge_and_choice_from_any_screen(app):
    s = app.server
    await s._on_mover_message(None, {"by": 5})
    assert s.mover.speed == 145
    await s._on_mover_message(None, {"wpm": 9999})
    assert s.mover.speed == 320
    s.is_prompting = True
    await s._on_nudge_message(None, {"rows": 1})
    assert app.sent[-1]["type"] == "nudge" and s.take_log.position == 8
    await s._on_mover_message(None, {"how": "other"})
    assert not s.mover.steady and app.sent[-1]["type"] == "mover"
    s.mover.save()
    assert app.config["tracking"]["mover"] == "voice" and app.config["tracking"]["steady_wpm"] == 320


async def test_changing_over_keeps_the_place(app):
    s = app.server
    s.is_prompting = True
    s.mover.how = "voice"
    s.follower = Follower(s.parsed_script)
    s.take_log.position = 20
    await s._on_mover_message(None, {"how": "steady"})
    assert s.take_log.position == 20 and s.mover.word == 20 and s.line_check.steady
    s.mover._moved = -9
    s.mover.report(33)
    await s._on_mover_message(None, {"how": "voice"})
    assert s.follower.place.raw == 33 and not s.line_check.steady       # nothing heard lately: where the script is


async def test_the_voice_moves_nothing_and_no_line_is_judged_by_the_scrolling(app):
    s = app.server
    await s._on_start_prompting_message(None, {})
    s.line_check.on_position(40)
    await s.line_check.tick(None, flush=True)
    assert s.line_check.results == [] and s.line_check.quiet and s._retakes()["spans"] == []
    assert not [m for m in app.sent if m["type"] == "position"]


async def test_long_talk_with_no_place_offers_it_and_does_not_take_it():
    told, now = [], [0.0]

    class S:
        is_prompting, is_paused = True, False

        async def broadcast(self, m):
            told.append(m)
    d = Mover(S(), clock=lambda: now[0])
    while now[0] < LOST_AFTER + 1:
        await d.heard(False)
        now[0] += 0.5
    assert d.lost and d.how == "voice" and told[-1]["why"] == "lost" and len(told) == 1
    await d.heard(True)
    assert not d.lost and told[-1]["why"] == "found"
    for _ in range(4):              # talk with long silences in it is not that
        await d.heard(False)
        now[0] += 10
    assert not d.lost
