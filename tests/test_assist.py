"""
What Studio's connector asks of the prompter for an AI (assist.py): what is really on the screen and being recorded, which
lines want reading again and why, and scripts changed or deleted with a copy kept.
"""

import asyncio
import json
import re
import threading
import time
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from aiohttp.test_utils import TestClient, TestServer

from autocue.assist import compare, key_of, sound_of
from autocue.judge import Heard
from autocue.linecheck import LineCheck
from autocue.pipeline import Skip
from autocue.server import render_script_with_word_indices
from tests.test_recorder import Request, body
from tests.test_recorder import server as server  # noqa: F401 - the fixture

SCRIPT = "# Facts\n\nPizza was first made in Naples.\n\nHawaiian pizza was invented in Canada.\n\nThe world eats five billion a year.\n"
PAGE = (Path(__file__).parent.parent / "src" / "autocue" / "static" / "index.html").read_text(encoding="utf-8")


def heard(text, start=0.0, conf=1.0):
    """Words 0.3 s each, one straight after the other."""
    return [Heard(w, start + i * 0.3, start + i * 0.3 + 0.3, conf) for i, w in enumerate(text.split())]


def asked(stamp="", **query):
    return SimpleNamespace(match_info={"stamp": stamp}, query=query, headers={})


async def do(server, act, **more):
    """A press of /assist/do: (status, answer)."""
    answer = await server.assist._handle_do(Request({"do": act, **more}))
    return answer.status, body(answer)


@pytest.fixture
def check(tmp_path):
    """The script's lines, as the comparing needs them."""
    made = LineCheck(tmp_path, lambda _m: None)
    made.set_script(render_script_with_word_indices(SCRIPT)[2], SCRIPT)
    return made


async def save(server, name="Facts", text=SCRIPT):
    return body(await server._handle_script_add(Request({"name": name, "text": text})))


async def read(server, lines=(1, 2, 3)):
    """Reads lines of the script on screen, by their numbers, and stops."""
    check = server.line_check
    await server._on_start_prompting_message(None, {})
    for n in lines:
        check.on_manual_jump()
        check._jump_until = 0.0
        check.on_position(check.sentences[n].first_raw)
        check.on_position(check.sentences[n].last_raw + 1)
        await check.tick(None, flush=True)
    await server._on_stop_prompting_message(None, {})
    check.settle()


class TestBesideTheScript:
    def test_a_line_said_as_written(self, check):
        """Other words before and after it are the lines beside it, and count for nothing."""
        found = compare(check, 2, heard("made in naples hawaiian pizza was invented in canada the world"))
        assert found["exact"] and found["right"] == 1.0
        assert found["said"] == "hawaiian pizza was invented in canada" and found["at"] == pytest.approx(0.9)

    def test_a_word_changed(self, check):
        """Which word, what was said for it, and when."""
        found = compare(check, 2, heard("hawaiian pizza was invented in italy"))
        assert [(c["script"], c["said"], c["at"]) for c in found["changed"]] == [("canada", "italy", 1.5)] and not found["exact"]

    def test_a_word_missed_and_one_added(self, check):
        assert [m["word"] for m in compare(check, 2, heard("hawaiian pizza invented in canada"))["missed"]] == ["was"]
        assert [a["word"] for a in compare(check, 2, heard("hawaiian pizza was really invented in canada"))["added"]] == ["really"]

    def test_a_word_it_was_not_sure_of_says_so(self, check):
        """A difference that may be the recogniser's own mistake is not passed off as the reader's."""
        assert compare(check, 2, heard("hawaiian pizza was invented in italy", conf=0.3))["changed"][0]["sure"] is False

    def test_nothing_heard(self, check):
        found = compare(check, 2, [])
        assert found["right"] == 0 and found["at"] is None and len(found["missed"]) == 6


class TestTheSound:
    @staticmethod
    def tone(path, pieces, rate=16000):
        """A WAV of (seconds, loudness) one after the other."""
        rng = np.random.default_rng(1)
        x = np.concatenate([rng.uniform(-1, 1, int(rate * s)) * a for s, a in pieces])
        with wave.open(str(path), "wb") as f:
            f.setnchannels(1)
            f.setsampwidth(2)
            f.setframerate(rate)
            f.writeframes((np.clip(x, -1, 1) * 32767).astype("<i2").tobytes())
        return path

    def test_a_good_one_has_nothing_wrong(self, tmp_path):
        found = sound_of(self.tone(tmp_path / "a.wav", [(1, 0.0005), (2, 0.3), (1, 0.0005)]))
        assert found["problems"] == [] and found["seconds"] == 4.0 and found["clipped_at"] == [] and found["long_pauses"] == []

    def test_a_long_pause_is_told_with_its_place_but_not_the_ends(self, tmp_path):
        found = sound_of(self.tone(tmp_path / "a.wav", [(3, 0.0005), (2, 0.3), (4, 0.0005), (2, 0.3), (3, 0.0005)]))
        assert [(p["at"], p["seconds"]) for p in found["long_pauses"]] == [(5.0, 4.0)]

    def test_clipping(self, tmp_path):
        found = sound_of(self.tone(tmp_path / "a.wav", [(1, 0.0005), (0.1, 1.5), (1, 0.2)]))
        assert found["clipped_at"] and "clips" in found["problems"][0]

    def test_a_microphone_that_was_off(self, tmp_path):
        found = sound_of(self.tone(tmp_path / "a.wav", [(2, 0.0)]))
        assert found["problems"] == ["No speech was heard. Was the microphone on?"]


class TestWhatIsGoingOn:
    async def test_nothing(self, server):
        """No script and no read: said so, with no false alarms."""
        now = server.assist.now()
        assert now["doing"] == "stopped" and now["script"] is None and now["sound"] == {"on": False} and now["problems"] == []

    async def test_the_script_and_the_line(self, server):
        """Its lines are counted as people do, without its headings."""
        ref = await save(server)
        now = body(await server._handle_script_open(Request(ref)))["now"]
        assert now["script"]["lines"] == 3 and now["script"]["title"] == "Facts"
        await do(server, "line", line=2)
        script = server.assist.now()["script"]
        assert script["line"] == 2 and script["line_says"].startswith("Hawaiian")

    async def test_a_read_with_no_sound_is_a_problem(self, server):
        await server._handle_script_open(Request(await save(server)))
        await server._on_start_prompting_message(None, {})
        server.is_listening = True
        assert "The read is on, but no sound is being recorded" in server.assist.now()["problems"]
        await server._on_stop_prompting_message(None, {})

    async def test_start_answers_only_once_sound_is_kept(self, server):
        """What is asked for is a recording: its file, its length and the camera that isn't there come with the answer."""
        await server._handle_script_open(Request(await save(server)))
        server.assist.view_in = 0.1
        server.line_check.master = SimpleNamespace(seconds=1.25, failed="", path=Path("run_01.wav"), rate=48000)
        said = body(await server.spoken._handle_control(Request({"do": "start"})))
        assert said["sound"]["on"] is True and said["sound"]["seconds"] == 1.2 and said["sound"]["file"] == "run_01.wav"
        assert said["warnings"] == ["No camera is connected, so this is sound only"]
        server.line_check.master = None
        assert "recording" in body(await server.spoken._handle_control(Request({"do": "stop"})))

    async def test_a_microphone_that_fails_is_said_at_once(self, server):
        """In the words the screens are given, without waiting for the time to run out."""
        await server._handle_script_open(Request(await save(server)))
        server.assist.told({"type": "audio_status", "ok": False, "message": "Rode isn't connected"})
        server.is_listening = True
        began = time.monotonic()
        said = body(await server.spoken._handle_control(Request({"do": "start"})))
        assert said["sound"]["on"] is False and "Rode isn't connected" in said["problems"] and time.monotonic() - began < 2
        await server._on_stop_prompting_message(None, {})


class Glass:
    """A screen's socket, as far as this goes."""
    closed, showing, mended = False, None, ""

    def __init__(self):
        self.got = []

    async def send_json(self, data):
        self.got.append(data)


class TestWhatIsOnTheScreen:
    async def test_one_with_an_old_script_is_put_right_once(self, server):
        """A real voiceover, 27 Dec 2026: the pickups were on the prompter and the whole old script on the glass."""
        await server._handle_script_open(Request(await save(server)))
        glass = Glass()
        server.websockets.add(glass)
        await server.assist.seen(glass, {"key": "old", "reading": True, "seen": True, "line": "the old one"})
        assert [m["type"] for m in glass.got] == ["script_updated"] and "Naples" in glass.got[0]["scriptHtml"]
        assert "A screen still shows another script" in server.assist.now()["problems"]
        await server.assist.seen(glass, {"key": "old", "reading": True, "seen": True})
        assert len(glass.got) == 1
        await server.assist.seen(glass, {"key": key_of(server.script_html), "reading": True, "seen": True, "line": "Pizza  was"})
        now = server.assist.now()
        assert now["problems"] == [] and now["screens"][0]["line"] == "Pizza was" and now["screens"][0]["right_script"]
        server.websockets.clear()

    def test_the_page_shows_the_script_it_is_given_when_the_connection_comes_back(self):
        """With a script up, the first message after a lost connection only changed what would be shown next."""
        init = PAGE[PAGE.index("case 'init':"):PAGE.index("case 'practice':")]
        assert "prompterView.renderedHtml !== scriptHtml" in init and "prompterView.build(true)" in init

    def test_the_page_says_what_was_drawn_not_what_came(self):
        assert re.search(r"this\.renderedHtml = scriptHtml;\s+this\.key = htmlKey;", PAGE) and "type: 'showing'" in PAGE


class TestARecording:
    async def test_which_lines_want_reading_again_and_why(self, server):
        """A line passed over, and one that was flagged."""
        await server._handle_script_open(Request(await save(server)))
        await read(server, (1, 3))
        check = server.line_check
        await check.flag(check.results[0]["id"], True)
        got = body(await server.assist._handle_recording(asked(check.stamp)))
        assert got["read_again"] == [1, 2]
        assert [x["why"] for x in got["lines"]] == ["Flagged to read again", "It wasn't read, though lines after it were", ""]

    async def test_the_words_come_from_the_sound(self, server, monkeypatch):
        """Made out once, kept beside the run, and set beside each line; a line with no take is found in the sound."""
        await server._handle_script_open(Request(await save(server)))
        await read(server, (1, 3))
        check = server.line_check
        run = check.audio_dir / "run_01.wav"
        TestTheSound.tone(run, [(6, 0.1)])
        check.masters = [{"file": f"{run.parent.name}/{run.name}", "seconds": 6.0, "started": 1.0}]
        check._save()
        check.settle()
        times = []

        async def hear(path):
            times.append(path)
            return [[h.word, h.start, h.end, h.conf] for h in heard("pizza was first made in naples hawaiian pizza was invented in italy the world eats five billion a year")]
        monkeypatch.setattr(server.assist, "hear", hear)
        for _ in range(2):
            got = body(await server.assist._handle_recording(asked(check.stamp, words="1", sound="1")))
        assert got["words_state"] == "ready" and len(times) == 1 and got["runs"][0]["sound"]["seconds"] == 6.0
        assert got["lines"][0]["compared"]["exact"] is True
        second = got["lines"][1]
        assert second["compared"]["changed"][0]["said"] == "italy" and "no take was kept" in second["check"] and second["read_again"] is False

    async def test_none_and_one_still_being_made(self, server):
        assert (await server.assist._handle_recording(asked("2001-01-01_00-00-00"))).status == 404
        await server._handle_script_open(Request(await save(server)))
        await read(server)
        await server._on_start_prompting_message(None, {})
        assert (await server.assist._handle_recording(asked(server.line_check.stamp))).status == 409
        await server._on_stop_prompting_message(None, {})

    async def test_reading_lines_again_keeps_them_with_the_recording(self, server):
        """The lines asked for, one after the other, as takes of the same recording."""
        server.assist.starts_in = 0.1
        await server._handle_script_open(Request(await save(server)))
        await read(server)
        stamp = server.line_check.stamp
        await do(server, "clear")
        status, said = await do(server, "redo", recording=stamp, lines=[3, 2])
        assert status == 200 and said["lines"] == 2 and said["first"].startswith("Hawaiian")
        assert server.line_check.stamp == stamp and server.redos == [2, 3] and server.is_prompting
        assert (await do(server, "redo", recording=stamp))[0] == 409
        await server._on_stop_prompting_message(None, {})

    async def test_nothing_to_read_again(self, server):
        await server._handle_script_open(Request(await save(server)))
        assert (await do(server, "redo"))[0] == 409
        await read(server)
        assert await do(server, "redo") == (409, {"error": "No line wants reading again"})
        assert (await do(server, "line", line=9))[1]["error"] == "The script has lines 1 to 3"


    async def test_camera_marks_are_not_words_of_a_line(self, server):
        """A line is told as it is read aloud, without the camera it cuts to."""
        await server._on_script_message(None, {"text": SCRIPT.replace("Hawaiian", "[camera: Wide] Hawaiian")})
        assert server.line_check.sentences[2].text == "Hawaiian pizza was invented in Canada."
        assert "camera" not in json.dumps(server.assist.now()).lower().replace('"cameras"', "")


class TestChoosingARead:
    async def test_the_one_chosen_goes_in_the_edit(self, server):
        """Each read of a line is told apart, and the one asked for is used and kept, also once another script was up."""
        await server._handle_script_open(Request(await save(server)))
        await read(server, (1, 2, 1, 3))
        check = server.line_check
        stamp = check.stamp
        line = body(await server.assist._handle_recording(asked(stamp)))["lines"][0]
        assert len(line["reads"]) == 2 and [r["in_use"] for r in line["reads"]].count(True) == 1
        other = next(r["take"] for r in line["reads"] if not r["in_use"])
        await do(server, "clear")
        status, said = await do(server, "use_take", recording=stamp, line=1, take=other)
        assert status == 200 and said["take"] == other and said["says"].startswith("Pizza")
        got = body(await server.assist._handle_recording(asked(stamp)))["lines"]
        assert got[0]["take"] == other and [r["take"] for r in got[0]["reads"] if r["in_use"]] == [other]
        assert "reads" not in got[1]

    async def test_one_that_is_not_there(self, server):
        """It says which there are."""
        await server._handle_script_open(Request(await save(server)))
        assert (await do(server, "use_take", line=1, take=1))[0] == 409
        await read(server, (1, 3))
        assert (await do(server, "use_take", line=1, take=9))[1]["error"].startswith("That line has these reads: ")
        assert (await do(server, "use_take", line=2, take=1))[1]["error"] == "That line wasn't read"

    async def test_not_while_somebody_reads(self, server):
        """What is being recorded is left alone."""
        await server._handle_script_open(Request(await save(server)))
        await read(server)
        await server._on_start_prompting_message(None, {})
        assert (await do(server, "use_take", line=1, take=1))[0] == 409
        await server._on_stop_prompting_message(None, {})


class TestScripts:
    async def test_changed_with_a_copy_of_how_it_was(self, server):
        ref = await save(server)
        _, said = await do(server, "edit_script", filename=ref["filename"], text="New words.")
        assert (server.saved_dir / "Facts.md").read_text(encoding="utf-8") == "New words."
        _, back = await do(server, "restore_script", filename="Facts.md", before=said["before"])
        assert (server.saved_dir / "Facts.md").read_text(encoding="utf-8") == SCRIPT
        assert (server.assist._before() / back["before"]).read_text(encoding="utf-8") == "New words."

    async def test_new_words_from_another_machine_keep_their_date(self, server):
        """Words copied over a script keep the date they were last changed where they came from."""
        ref = await save(server)
        await do(server, "edit_script", filename=ref["filename"], text="New words.", edited=1_700_000_000)
        assert round((server.saved_dir / "Facts.md").stat().st_mtime) == 1_700_000_000

    async def test_the_one_on_screen_changes_there_too(self, server):
        ref = await save(server)
        await server._handle_script_open(Request(ref))
        await do(server, "edit_script", filename=ref["filename"], text="New words.")
        assert server.script_text == "New words." and server.assist.now()["script"]["lines"] == 1

    async def test_another_name(self, server):
        await save(server)
        assert (await do(server, "edit_script", filename="Facts.md", name="Pickups"))[1]["filename"] == "Pickups.md"
        assert not (server.saved_dir / "Facts.md").exists()

    async def test_deleted_and_put_back(self, server):
        """At once, and long after the page's own Undo has gone."""
        await save(server)
        for wait in (False, True):
            _, said = await do(server, "delete_script", filename="Facts.md")
            assert not (server.saved_dir / "Facts.md").exists()
            if wait:
                server.deleted_scripts.clear()
            status, back = await do(server, "restore_script", before=said["before"])
            assert status == 200 and back["filename"] == "Facts.md" and (server.saved_dir / "Facts.md").read_text(encoding="utf-8") == SCRIPT

    async def test_a_project_deleted_and_put_back(self, server):
        """Its script and its recording go with it, counted, and come back into it, also after the prompter was closed in between."""
        ref = await save(server)
        pid = server.projects.make("Old one")
        server.projects.put_script(ref, pid)
        server.projects.put_recording("2026-01-01_10-00-00", pid)
        status, said = await do(server, "delete_project", project=pid)
        assert status == 200 and (said["deleted"], said["scripts"], said["recordings"]) == ("Old one", 1, 1)
        assert server.projects.get(pid) is None and not (server.saved_dir / "Facts.md").exists()
        server.projects_undo.clear()
        status, back = await do(server, "restore_project", undo=said["undo"])
        assert status == 200 and back == {"project": pid, "name": "Old one"}
        assert server.projects.of_script(ref) == pid and server.projects.of_recording("2026-01-01_10-00-00") == pid
        assert (await do(server, "restore_project", undo=said["undo"]))[0] == 409      # it is there already

    async def test_a_project_that_is_not_there(self, server):
        """Nothing is deleted, and nothing outside the folder of copies is read."""
        for act, ref in (("delete_project", {"project": "nope"}), ("delete_project", {}), ("restore_project", {"undo": "../x"}), ("restore_project", {})):
            assert (await do(server, act, **ref))[0] == 409

    async def test_only_what_is_saved_here(self, server):
        """A Drive script or a sample is never written over, and nothing outside the folder is reached."""
        for ref in ({"filename": "a.md", "source": "extras"}, {"filename": "../../x.md"}, {}):
            assert (await do(server, "edit_script", text="x", **ref))[0] == 409
            assert (await do(server, "delete_script", **ref))[0] == 409
        assert (await do(server, "restore_script", before="../scripts/Facts.md"))[0] == 409

    async def test_into_another_project_and_back(self, server):
        """A script goes into a project by its id here or in Studio, and says where it was. The file doesn't move."""
        ref = await save(server)
        server.projects.from_studio([{"id": "s1", "name": "Pizza", "parts": []}])
        here = server.projects.by_studio("s1")["id"]
        status, said = await do(server, "put_script", filename="Facts.md", project="s1")
        assert status == 200 and (said["project"], said["was"]) == (here, "")
        assert server.projects.of_script(ref) == here and (server.saved_dir / "Facts.md").exists()
        assert (await do(server, "put_script", filename="Facts.md"))[1]["was"] == here
        assert server.projects.of_script(ref) == ""
        assert (await do(server, "put_script", filename="Facts.md", project="nope"))[0] == 409
        assert (await do(server, "put_script", filename="../x.md", project="s1"))[0] == 409

    async def test_copied(self, server):
        """A copy has the same words. It is in the same project, unless another is given."""
        ref, pid = await save(server), server.projects.make("Old one")
        server.projects.put_script(ref, pid)
        status, said = await do(server, "copy_script", filename="Facts.md")
        assert status == 200 and said["filename"] == "Facts copy.md" and server.projects.of_script(said) == pid
        assert (server.saved_dir / "Facts copy.md").read_text(encoding="utf-8") == SCRIPT
        other = server.projects.make("Another")
        assert server.projects.of_script((await do(server, "copy_script", filename="Facts.md", project=other))[1]) == other
        assert server.projects.of_script((await do(server, "copy_script", filename="Facts.md", project=""))[1]) == ""
        assert (await do(server, "copy_script", filename="gone.md"))[0] == 409

    async def test_not_the_one_being_read(self, server):
        ref = await save(server)
        await server._handle_script_open(Request(ref))
        await server._on_start_prompting_message(None, {})
        for what in ("edit_script", "delete_script", "clear"):
            assert (await do(server, what, filename="Facts.md", text="x"))[0] == 409
        await server._on_stop_prompting_message(None, {})

    async def test_the_script_is_brought_up_to_be_seen(self, server):
        """An AI has the loaded script come up on the screens before the read; with none, or during a read, it is refused."""
        assert await do(server, "bring_up") == (409, {"error": "There's no script on the prompter"})
        ref = await save(server)
        await server._handle_script_open(Request({"filename": ref["filename"], "source": "saved"}))
        screen = Glass()
        said = []

        async def broadcast(message):
            said.append(message["type"])
            if message["type"] == "look_through":       # the page draws it, and says so
                await server.assist.seen(screen, {"key": key_of(server.script_html), "reading": True, "seen": True})

        server.broadcast = broadcast
        server.websockets.add(screen)
        status, now = await do(server, "bring_up")
        assert status == 200 and said == ["look_through"] and now["doing"] == "stopped"
        assert [(x["reading_view"], x["right_script"], x["awake"]) for x in now["screens"]] == [(True, True, True)]
        server.websockets.clear()
        server.is_prompting = True
        assert (await do(server, "bring_up"))[0] == 409
        server.is_prompting = False

    async def test_clearing_the_prompter_leaves_the_file(self, server):
        await server._handle_script_open(Request(await save(server)))
        assert await do(server, "clear") == (200, {"cleared": True})
        assert server.assist.now()["script"] is None and (server.saved_dir / "Facts.md").exists()

    async def test_no_such_command(self, server):
        assert (await do(server, "format_the_disk"))[0] == 400


class TestHowItLooks:
    async def test_set_and_told(self, server):
        got = body(await server.assist._handle_look_save(Request({"text_size": 70, "mirror": True, "moves": "steady", "words_a_minute": 150})))
        assert (got["text_size"], got["mirror"], got["moves"], got["words_a_minute"]) == (70, True, "steady", 150)
        assert server.settings["fontSize"] == 70

    @pytest.mark.parametrize("bad", [{"text_size": 900}, {"text_size": True}, {"mirror": 1}, {"theme": "x"}, {"moves": "sideways"}, {"words_a_minute": "fast"}])
    async def test_nonsense_is_refused(self, server, bad):
        assert (await server.assist._handle_look_save(Request(bad))).status == 400


class TestSoundOnly:
    @staticmethod
    def film(server, kind):
        """A part of that kind is being filmed."""
        now = server.projects.wall() * 1000
        server.projects.from_studio([{"id": "s1", "name": "Pizza", "parts": [{"id": "p1", "name": "One", "kind": kind}]}],
                                    {"project": "s1", "part": "p1", "from": now, "until": now + 9e6})

    async def test_a_voiceover_part_is_sound_only_whatever_the_mode(self, server):
        """Its recording says so, and stays so when it is opened again."""
        self.film(server, "voiceover")
        assert server.mode == "video" and server.mode_now() == "audio"
        await server._handle_script_open(Request(await save(server)))
        await read(server)
        stamp = server.line_check.stamp
        assert server.sound_only(stamp) and server.assist.now()["cameras"] == {"wanted": False}
        server.line_check.close()
        server.line_check.mode = "video"
        await server._on_open_recording_message(None, {"stamp": stamp})
        server.line_check._save()
        server.line_check.settle()
        assert server.sound_only(stamp)
        self.film(server, "camera")
        assert server.mode_now() == "video"

    @staticmethod
    def job(server, **about):
        """A recording in video mode, whose edit somebody asked for."""
        stamp = "2026-12-27_10-00-00"
        Path(server.media_dir).mkdir(parents=True, exist_ok=True)
        (Path(server.media_dir) / f"lines_{stamp}.jsonl").write_text("", encoding="utf-8")
        (Path(server.media_dir) / f"session_{stamp}.json").write_text(json.dumps({"mode": "video", "masters": [{"file": "a"}], "events": [], **about}), encoding="utf-8")
        job = {"stamp": stamp, "facts": {}, "stages": {"ingest": {"state": "waiting", "asked": True}, "conform": {"state": "waiting", "asked": True}}}
        server.pipeline.jobs[stamp] = job
        return job

    async def none(self):
        """No card is plugged in."""

    async def test_an_edit_with_no_camera_and_no_card_is_made_of_the_sound(self, server, monkeypatch):
        """It used to fail with "Plug in the camera", with no way on."""
        monkeypatch.setattr(server.footage, "scan", self.none)
        job = self.job(server)
        with pytest.raises(Skip, match="sound alone"):
            await server.footage.work(job, server.pipeline)
        assert server.sound_only(job["stamp"])

    @pytest.mark.parametrize("why", ["a camera rolled", "nobody asked", "only the clips were asked for", "clips are in"])
    async def test_but_not_when_there_may_be_clips(self, server, monkeypatch, why):
        """Then the card is asked for, as before."""
        monkeypatch.setattr(server.footage, "scan", self.none)
        job = self.job(server, events=[{"camera": "A", "event": "start"}] if why == "a camera rolled" else [])
        if why == "nobody asked":
            job["stages"]["conform"]["by_itself"] = True
        if why == "only the clips were asked for":
            job["stages"]["conform"]["asked"] = False
        if why == "clips are in":
            job["facts"]["footage"] = {"a": {}}
        with pytest.raises(RuntimeError, match="Plug in the camera"):
            await server.footage.work(job, server.pipeline)
        assert not server.sound_only(job["stamp"])


class TestProjects:
    async def test_one_made_from_elsewhere_reaches_studio_and_both_ids_come_back(self, server, monkeypatch):
        """/control made it on the prompter alone, so an AI could never add a part to it."""
        async def ask(path, send=None):
            return ({"id": "st1"} if path == "projects" else {}), ""
        monkeypatch.setattr("autocue.suite.ask_studio", ask)
        said = body(await server.spoken._handle_control(Request({"do": "new_project", "name": "Pizza"})))
        assert said["studio"] == "st1" and server.projects.get(said["id"])["studio"] == "st1"

    async def test_the_list_says_which_are_put_away(self, server):
        pid = server.projects.make("Old one")
        server.projects.put_in_group(pid, "archive")
        assert body(await server._handle_scripts(None))["projects"] == [{"id": pid, "name": "Old one", "studio": "", "archived": True}]



class TestAQuestionFromAnAI:
    """What an AI waits for a yes to is asked in Studio, and in the corner here for somebody who stands at the prompter."""

    ASK = {"id": "abc", "by": "Claude", "what": "delete the script “Facts”", "note": "A copy is kept.", "asked": 0}

    def put(self, asks, remote="127.0.0.1", headers=None):
        """Studio's own request, from this computer unless said otherwise."""
        made = Request({"asks": asks})
        made.remote, made.headers, made.url = remote, headers or {}, SimpleNamespace(host="127.0.0.1")
        return made

    async def test_it_is_kept_until_it_is_answered(self, server, monkeypatch):
        """A yes goes to Studio, once, and the card is gone from every screen."""
        sent = []

        async def ask_studio(path, send=None):
            sent.append((path, send))
            return {}, ""
        monkeypatch.setattr("autocue.suite.ask_studio", ask_studio)
        ask = {**self.ASK, "asked": time.time() * 1000}
        assert (await server.assist._handle_asks(self.put([ask]))).status == 200
        assert [a["what"] for a in server.assist._waiting()] == [ask["what"]]
        monkeypatch.setattr(server.camera_access, "may_look", lambda _r: True)
        assert (await server.assist._handle_answer(Request({"id": "abc"}))).status == 409
        assert (await server.assist._handle_answer(Request({"id": "abc", "yes": True}))).status == 200
        assert (await server.assist._handle_answer(Request({"id": "abc", "yes": True}))).status == 409
        assert sent == [("requests/abc", {"yes": True})] and server.assist.asks == []

    async def test_one_nobody_answered_ends(self, server):
        """Studio may have been closed meanwhile, and can't say that it is over."""
        await server.assist._handle_asks(self.put([{**self.ASK, "asked": (time.time() - 700) * 1000}]))
        assert server.assist._waiting() == []

    async def test_only_studio_here_may_ask(self, server):
        """Not another machine, nor a web page open on this one."""
        assert (await server.assist._handle_asks(self.put([self.ASK], remote="192.168.1.9"))).status == 403
        assert (await server.assist._handle_asks(self.put([self.ASK], headers={"Origin": "http://example.com"}))).status == 403
        assert server.assist.asks == []

    async def test_a_device_not_let_in_cannot_answer(self, server, monkeypatch):
        """The yes is for those who may let a device in."""
        await server.assist._handle_asks(self.put([{**self.ASK, "asked": time.time() * 1000}]))
        monkeypatch.setattr(server.camera_access, "may_look", lambda _r: False)
        assert (await server.assist._handle_answer(Request({"id": "abc", "yes": True}))).status == 403
        assert len(server.assist.asks) == 1

    def test_both_pages_show_it(self):
        """The prompter's own screen and the remote."""
        for page in ("index.html", "remote.html"):
            text = (Path(__file__).parent.parent / "src" / "autocue" / "static" / page).read_text(encoding="utf-8")
            assert "case 'studio_asks':" in text and "access.studio(data)" in text


class TestHeardInsideTheApp:
    """On an iPad no other program can be started, so a recording is listened to on a thread."""

    async def test_the_words_come_back_and_so_does_what_went_wrong(self, tmp_path, monkeypatch):
        from autocue import hear
        from autocue.assist import Assist
        monkeypatch.setenv("GORILLAGEAR_ONE_PROGRAM", "1")
        monkeypatch.setattr(hear.shutil, "which", lambda name: name)
        monkeypatch.setattr(hear, "length", lambda ffmpeg, path: 2.0)
        monkeypatch.setitem(hear.ENGINES, "quick", lambda pieces: hear.say(words=[["hello", 0.1, 0.4, 1.0]]))
        (tmp_path / "a.wav").write_bytes(b"x")
        assert await Assist.hear(tmp_path / "a.wav") == [["hello", 0.1, 0.4, 1.0]]
        with pytest.raises(RuntimeError, match="the file isn't there"):
            await Assist.hear(tmp_path / "gone.wav")


class TestReadingLinesAgain:
    async def run(self, server, lines):
        await server._handle_script_open(Request(await save(server, text="Pizza was first made in Naples.\n\nTax.\n\nThe world eats five billion a year.\n")))
        await server.start_redos(lines)
        server._redo_since -= 60        # it has been there a while

    async def test_back_a_line(self, server):
        """In the middle of them: that line is next, then the rest again. One that wasn't among them joins them there."""
        await self.run(server, [0, 1, 2])
        server.redo_at = 2
        status, got = await do(server, "line", line=1)
        assert status == 200 and server.redo_at == 0 and got["left"] == 3 and server.take_log.position == server.line_check.sentences[0].first_raw
        server.redos, server.redo_at = [0, 2], 1
        await do(server, "line", line=2)
        assert server.redos == [0, 1, 2] and server.redo_at == 1
        await server._on_stop_prompting_message(None, {})

    async def test_a_line_of_one_word_waits_until_it_is_said(self, server):
        """The prompter is on its last word from the start, so any sound at all took it past the line unread."""
        await self.run(server, [1, 2])
        said = []
        server.line_check.placed = lambda _since: said
        tax = server.line_check.sentences[1]
        server._redo_moved(tax.last_raw)
        assert server._redo_task is None
        said.append(SimpleNamespace(line=1, on=True, hit=True, k=0, of=1))
        server._redo_moved(tax.last_raw)
        assert server._redo_task is not None
        server._redo_task.cancel()
        await server._on_stop_prompting_message(None, {})


class TestTheScreenIsGivenAMoment:
    async def test_it_is_only_said_to_be_out_of_view_if_it_stays_so(self, server):
        """It opens a second or two after Start: that is no warning."""
        await server._handle_script_open(Request(await save(server)))
        server.line_check.master = SimpleNamespace(seconds=1.0, failed="", path=Path("run_01.wav"), rate=48000)
        screen = Glass()
        server.websockets.add(screen)

        async def opens():
            await asyncio.sleep(0.3)
            await server.assist.seen(screen, {"key": key_of(server.script_html), "reading": True, "seen": True, "line": ""})
        task = asyncio.ensure_future(opens())
        said = body(await server.spoken._handle_control(Request({"do": "start"})))
        await task
        assert not any("in view" in p for p in said["problems"])
        server.line_check.master = None
        await server._on_stop_prompting_message(None, {})


class TestWhatARecordingIsOf:
    async def about(self, server, stamp, scripts=(), **more):
        got = body(await server.assist._handle_about(Request({"recordings": [stamp], "scripts": list(scripts), **more})))
        return got["recordings"].get(stamp)

    async def test_by_its_words(self, server, monkeypatch):  # noqa: F811
        """The script it was read from holds most of what was said, and another none of it."""
        made, other = await save(server), await save(server, "Bikes", "The first bicycle had no pedals at all. You pushed it along with your feet.")
        said = "Pizza was first made in Naples. Hawaiian pizza was invented in Canada. The world eats six billion a year."
        monkeypatch.setattr(server.line_check, "read_recording", lambda _s: {"name": "x"})
        lines = [{"best": {"heard": said}}]
        check = SimpleNamespace(audio_dir=None, masters=[{"file": "a", "seconds": 12.34}], out_dir=Path("nowhere"), lines=lambda: lines)

        async def check_of(_stamp):
            return check
        monkeypatch.setattr(server, "_check_of", check_of)
        scripts = [{"key": "facts", **made}, {"key": "bikes", **other}, {"key": "gone", "filename": "gone.md", "source": "saved"}]
        got = await self.about(server, "s", scripts)
        assert got["seconds"] == 12.3 and got["words"] == 19 and got["begins"].startswith("Pizza was first")
        assert got["fits"]["facts"] > 0.6 and got["fits"]["bikes"] == 0 and "gone" not in got["fits"]
        lines[0]["best"]["heard"] = "Pizza was first"
        assert (await self.about(server, "s", scripts))["fits"] == {}, "too short to say"
        lines[0]["best"]["heard"] = ""
        assert "no sound kept" in (await self.about(server, "s", scripts))["note"]

    async def test_the_words_are_made_out_when_asked(self, server, tmp_path, monkeypatch):  # noqa: F811
        """Looking alone starts nothing; with listen it is begun, and the words are there the next time."""
        (tmp_path / "a.wav").write_bytes(b"sound")
        monkeypatch.setattr(server.line_check, "read_recording", lambda _s: {"name": "x"})
        check = SimpleNamespace(audio_dir=tmp_path, results=[], masters=[{"file": "a.wav", "seconds": 2}], out_dir=tmp_path, lines=lambda: [])

        async def check_of(_stamp):
            return check

        async def hear(_path):
            return [["Hello", 0.0, 0.4, 1.0], ["there", 0.4, 0.8, 1.0]]
        monkeypatch.setattr(server, "_check_of", check_of)
        monkeypatch.setattr(server.assist, "hear", hear)
        assert "haven't been made out" in (await self.about(server, "s"))["note"] and not server.assist._listening
        assert "being made out now" in (await self.about(server, "s", listen=True))["note"]
        await server.assist._listening["s"]
        assert (await self.about(server, "s"))["begins"] == "Hello there"


class TestASlowDriveHoldsNobodyUp:
    """A take's log still being written holds up the request that reads it, and not the prompter (29 Dec 2026)."""

    @pytest.mark.parametrize("path", ["/recordings", "/jobs", "/scripts", "/assist/recording/2026-12-29_10-00-00"])
    async def test_the_loop_goes_on(self, server, path):  # noqa: F811
        """While the drive takes its time, everything else goes on; the answer comes once the log is there."""
        check, done = server.line_check, threading.Event()
        check._writer = ThreadPoolExecutor(max_workers=1)
        check._written = check._writer.submit(done.wait, 5)
        async with TestClient(TestServer(server.app)) as client:
            asked = asyncio.ensure_future(client.get(path))
            began = time.monotonic()
            for _ in range(20):
                await asyncio.sleep(0.01)
            assert time.monotonic() - began < 2, "the main loop was held up"
            assert not asked.done()
            done.set()
            assert (await asked).status in (200, 404)

    async def test_what_a_read_needs_never_waits(self, server):  # noqa: F811
        """What Claude asks to know if it is recording is answered with a take still being written."""
        check, done = server.line_check, threading.Event()
        check._writer = ThreadPoolExecutor(max_workers=1)
        check._written = check._writer.submit(done.wait, 5)
        async with TestClient(TestServer(server.app)) as client:
            assert (await asyncio.wait_for(client.get("/assist"), 2)).status == 200
        done.set()
