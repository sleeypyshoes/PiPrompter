"""
Voice control (spoken.py): "Hey Studio, fresh take". A script must never be taken for a command, a command must do what
its button does, and nothing said may delete, upload or change a setting.
"""

import asyncio
import json
import time

import pytest
from aiohttp.test_utils import TestClient, TestServer

import autocue.server as server_mod
import autocue.spoken as spoken_mod
from autocue import freestyle
from autocue.freestyle_run import FreestyleRun
from autocue.judge import Heard
from autocue.prompter_screens import for_a_screen
from autocue.server import WebServer
from autocue.spoken import (
    HELP,
    PHRASES,
    TRIES,
    WHAT,
    WHILE_READING,
    Spoken,
    agrees,
    closest,
    command_in,
    grammar,
)

SCRIPT = "# Boots\n\nWelcome back to the channel. Today we look at boots.\n\nThey are warm and they are dry.\n"


def said(text, gap_at=None, conf=1.0, start=0.0):
    """Words as the recogniser gives them, 0.3 s each with no gaps, but for a pause before word `gap_at`."""
    out, t = [], start
    for i, word in enumerate(text.split()):
        t += 0.6 if i == gap_at else 0.0
        out.append(Heard(word, t, t + 0.3, conf))
        t += 0.3
    return out


class TestCommandIn:
    @pytest.mark.parametrize(("phrase", "what"), WHAT.items())
    def test_every_phrase_is_its_command(self, phrase, what):
        """Each phrase works after either way of saying the wake words."""
        assert command_in(said("hey studio " + phrase)) == (what, 0.0)
        assert command_in(said("okay studio " + phrase)) == (what, 0.0)

    def test_after_the_end_of_a_line(self):
        """A command straight after reading counts, if there was a pause, and is timed from "Hey"."""
        what, began = command_in(said("[unk] the [unk] hey studio stop", gap_at=3))
        assert what == "stop" and began == pytest.approx(1.5)

    def test_not_in_the_middle_of_a_sentence(self):
        """With no pause before it, it is part of what is being read."""
        assert command_in(said("[unk] hey studio stop")) is None

    @pytest.mark.parametrize("text", ["stop", "studio stop", "hey stop", "start again", "[unk]", ""])
    def test_nothing_without_the_wake_words(self, text):
        """The command words alone are only words."""
        assert command_in(said(text)) is None

    def test_words_after_it(self):
        """A few more words is a command not made out; a sentence that goes on is nothing."""
        assert command_in(said("hey studio stop [unk]"))[0] == "unclear"
        assert command_in(said("okay studio stop [unk] the [unk] carry on")) is None

    def test_unsure(self):
        """An unsure command is asked for again; unsure wake words are nothing."""
        words = said("hey studio stop")
        words[2].conf = 0.5
        assert command_in(words)[0] == "unclear"
        words[1].conf = 0.5
        assert command_in(words) is None

    def test_in_two_goes(self):
        """The wake words alone, and then the command alone."""
        assert command_in(said("hey studio")) == ("wake", 0.0)
        assert command_in(said("fresh take"), awake=True) == ("top", 0.0)
        assert command_in(said("fresh take"), awake=False) is None
        assert command_in(said("a fresh take"), awake=True) is None


class TestWhatIsListenedFor:
    def test_start_is_not_listened_for_in_a_read(self):
        """It is too like "stop", which must not be missed."""
        reading = json.loads(grammar(reading=True))
        assert "hey studio stop" in reading and "hey studio start" not in reading
        assert "hey studio start" in json.loads(grammar())
        assert {WHAT[p] for p in WHILE_READING} == set(PHRASES) - {"start", "freestyle"}
        assert not any("start" in p for p in WHILE_READING)

    def test_names_as_they_are_said(self):
        """A title with a number in it is listened for in words."""
        words = json.loads(grammar(["Episode 12: Boots & gloves"]))
        assert any(w.startswith("episode twelve boots and gloves") for w in words)
        assert "hey studio stop" in words and "[unk]" in words

    def test_every_command_is_explained(self):
        """Settings lists them all."""
        assert {what for what, _ in HELP} == set(PHRASES)

    def test_closest(self):
        """One, none, or two that sound the same."""
        names = ["Boot review", "Glove guide", "Episode 12"]
        assert closest("boot review", names) == [0]
        assert closest("episode twelve", names) == [2]
        assert closest("penguin", names) == []
        assert closest("boot review", ["Boot review", "Boot review 2"])[0] == 0


class Desk:
    """A server with a config of its own, and everything it told the screens."""

    def __init__(self, tmp_path, monkeypatch):
        self.config: dict = {}

        def save(config):
            self.config = json.loads(json.dumps(config))
            return True
        for module in (spoken_mod, server_mod):
            monkeypatch.setattr(module, "load_config", lambda: json.loads(json.dumps(self.config)))
            monkeypatch.setattr(module, "save_config", save)
        (tmp_path / "scripts").mkdir()
        for name in ("Boot review", "Glove guide"):
            (tmp_path / "scripts" / f"{name}.md").write_text(SCRIPT, encoding="utf-8")
        self.server = WebServer(takes_dir=str(tmp_path / "takes"), media_dir=str(tmp_path / "media"),
                                samples_dir=str(tmp_path / "samples"), scripts_folder=str(tmp_path / "scripts"))
        self.sent: list[dict] = []

        async def tell(message):
            self.sent.append(message)
        self.server.broadcast = tell  # type: ignore[method-assign]
        self.spoken = self.server.spoken
        self.sounded: str | None = None         # what the second hearing makes of it, when that isn't the same

        async def sounds(_start, _end):
            return self.last if self.sounded is None else self.sounded
        self.spoken._sounds = sounds  # type: ignore[method-assign]

    @property
    def told(self):
        return [m["say"] for m in self.sent if m["type"] == "heard"]

    async def hear(self, text):
        self.last = text
        await self.spoken.hear(said(text))

    async def script(self, text=SCRIPT):
        self.server.script_text = text
        await self.server._render_and_broadcast_script()


@pytest.fixture
def desk(tmp_path, monkeypatch):
    return Desk(tmp_path, monkeypatch)


class TestCommands:
    async def test_a_read_by_voice(self, desk):
        """Start, pause, carry on, a fresh take and stop, as their buttons do."""
        await desk.script()
        s = desk.server
        await desk.hear("hey studio start")
        assert s.is_prompting
        await desk.hear("hey studio pause")
        assert s.is_paused
        await desk.hear("hey studio carry on")
        assert not s.is_paused
        s.take_log.position = 7
        await desk.hear("hey studio pause")
        await desk.hear("hey studio fresh take")
        assert s.is_prompting and not s.is_paused and s.take_log.position == 0
        await desk.hear("hey studio stop")
        assert not s.is_prompting and desk.told[-1] == "Stopped: heard “Hey studio stop”"

    async def test_a_fresh_take_with_nothing_recording_starts_from_the_top(self, desk):
        """That is what is meant by it."""
        await desk.script()
        desk.server.take_log.position = 7
        await desk.hear("okay studio fresh take")
        assert desk.server.is_prompting and desk.server.take_log.position == 0

    @pytest.mark.parametrize(("at", "line"), [(0, 1), (3, 1), (6, 1), (8, 6), (11, 6), (14, 11)])
    async def test_take_that_again(self, desk, at, line):
        """Back to the line's start, or to the one just finished; never to a heading."""
        await desk.script()
        await desk.hear("hey studio start")
        desk.server.take_log.position = at
        await desk.hear("hey studio take that again")
        assert desk.server.take_log.position == line

    async def test_nothing_to_stop(self, desk):
        """It says so, and does nothing."""
        for command in ("stop", "pause", "carry on", "again"):
            await desk.hear("hey studio " + command)
            assert desk.told[-1] == "Nothing is recording"
        assert not desk.server.is_prompting

    async def test_no_script(self, desk):
        """There is nothing to read, so no camera is started."""
        await desk.hear("hey studio start")
        assert not desk.server.is_prompting and "no script" in desk.told[-1]

    async def test_reading_the_wake_words_from_the_script(self, desk):
        """Where the script itself says "Hey Studio", it is being read."""
        await desk.script("Now watch. Hey Studio, stop! It heard me.")
        await desk.hear("hey studio start")
        desk.server.take_log.position = 2
        await desk.hear("hey studio stop")
        assert desk.server.is_prompting

    async def test_ordinary_speech_does_nothing(self, desk):
        """Nothing is done or shown."""
        await desk.script()
        await desk.hear("[unk] stop [unk] start again from the top")
        assert not desk.told and not desk.server.is_prompting

    async def test_the_wait_after_the_wake_words_ends(self, desk, monkeypatch):
        """A command long after "Hey Studio" is not one."""
        await desk.script()
        await desk.hear("hey studio")
        assert desk.told == ["Listening…"]
        later = time.monotonic() + 60
        monkeypatch.setattr(spoken_mod.time, "monotonic", lambda: later)
        await desk.hear("start")
        assert not desk.server.is_prompting

    async def test_not_during_the_practice(self, desk):
        """Show me how has the microphone."""
        await desk.script()
        desk.server.practice.screen = "read"
        await desk.hear("hey studio start")
        assert not desk.server.is_prompting


class TestHeardTwice:
    """On 27 December 2026 "of course", in a script, was taken for "pause", with voice control sure of it."""

    @pytest.mark.parametrize(("heard", "sounded", "awake"), [
        ("pause", "of course", True), ("pause", "important", True), ("stop", "establishment", True),
        ("hey studio stop reading", "face would get of the sea", False), ("hey studio stop", "", False)])
    def test_reading_is_no_command(self, heard, sounded, awake):
        """What the full vocabulary hears as something else is left alone, and so is what it can't hear."""
        assert not agrees(said(heard), sounded, awake=awake)

    @pytest.mark.parametrize(("heard", "sounded"), [
        ("hey studio stop", "hey studio stop"), ("okay studio pause", "ok studio pause"), ("[unk] hey studio carry on", "hey studio carry on")])
    def test_a_command_is_one(self, heard, sounded):
        """Heard much the same both times, it counts, whatever was read before it."""
        assert agrees(said(heard), sounded)

    def test_no_more_like_the_script_than_the_command(self):
        """Words that are in the script about here are being read."""
        assert not agrees(said("hey studio stop"), "hey studio stop", "And then hey, studio stop, they said")

    async def test_not_a_command_by_itself_in_a_read(self, desk):
        """While reading, "Hey Studio" alone opens nothing: that is how "of course" got in."""
        await desk.script()
        await desk.hear("hey studio start")
        await desk.hear("hey studio")
        assert "in one go" in desk.told[-1] and not desk.spoken.asking
        await desk.hear("pause")
        assert not desk.server.is_paused

    async def test_left_alone(self, desk):
        """A command the second hearing doesn't bear out does nothing and shows nothing."""
        await desk.script()
        await desk.hear("hey studio start")
        told, desk.sounded = list(desk.told), "face would get of the sea"
        await desk.hear("hey studio stop reading")
        assert desk.server.is_prompting and desk.told == told

    async def test_what_was_heard_is_kept_and_shown(self, desk):
        """The words, how sure, the time and the place, for finding out why later."""
        await desk.script()
        await desk.hear("hey studio start")
        await desk.hear("hey studio pause")
        done = desk.spoken.state()["done"][0]
        assert (done["did"], done["heard"], done["sure"]) == ("pause", "hey studio pause", 1.0) and done["at"] > 0
        assert desk.told[-1] == "Paused: heard “Hey studio pause”"

    async def test_undo(self, desk):
        """One press goes on from a pause, and back to where a line was started again. It works once, and not for ever."""
        await desk.script()
        s = desk.server
        await desk.hear("hey studio start")
        await desk.hear("hey studio pause")
        assert desk.sent[-2].get("undo") or desk.sent[-1].get("undo")
        assert await desk.spoken.undo() == (True, "Undone") and not s.is_paused
        assert not (await desk.spoken.undo())[0]
        s.take_log.position = 9
        await desk.hear("hey studio take that again")
        assert s.take_log.position == 6
        assert (await desk.spoken.undo())[0] and s.take_log.position == 9

    async def test_undo_a_stop(self, desk):
        """The read goes on from where it was."""
        await desk.script()
        await desk.hear("hey studio start")
        desk.server.take_log.position = 9
        await desk.hear("hey studio stop")
        desk.server.stop_prompting_requested = False        # the main loop has dealt with it
        assert (await desk.spoken.undo())[0]
        assert desk.server.is_prompting and desk.server.take_log.position == 9

    async def test_the_sound_kept(self, desk):
        """Only the last few seconds are held on to, and nothing is made of sound that isn't there."""
        desk.spoken.listener, desk.server.is_prompting = Ear(), True
        for i in range(100):
            desk.spoken.feed(b"\0" * 32000, float(i))
        assert len(desk.spoken._sound) <= spoken_mod.KEPT + 1
        assert await Spoken._sounds(desk.spoken, 98.0, 99.0) == ""


class TestQuestions:
    async def test_a_new_project(self, desk):
        """Its name is asked for, and new things go into it."""
        await desk.hear("hey studio new project")
        assert desk.spoken.asking == "new_project"
        await desk.hear("winter jacket review")
        projects = desk.server.projects.state()
        assert [p["name"] for p in projects["projects"]] == ["Winter jacket review"]
        assert projects["current"] == projects["projects"][0]["id"] and not desk.spoken.asking

    async def test_never_mind(self, desk):
        """The question can be left."""
        await desk.hear("hey studio new project")
        await desk.hear("cancel")
        assert not desk.server.projects.state()["projects"] and not desk.spoken.asking

    async def test_somebody_talking_is_no_name(self, desk):
        """A long sentence makes no project, and the question is not asked for ever."""
        await desk.hear("hey studio new project")
        for _ in range(TRIES):
            await desk.hear("so what I think we should do is go and have some lunch first")
        assert not desk.server.projects.state()["projects"] and not desk.spoken.asking

    async def test_open_a_script(self, desk):
        """It goes on the prompter; one that isn't there is asked for again."""
        await desk.hear("hey studio open a script")
        await desk.hear("penguin")
        assert desk.spoken.asking == "open_script"
        await desk.hear("glove guide")
        assert desk.server.loaded_script_filename == "Glove guide.md" and not desk.spoken.asking

    async def test_open_a_project(self, desk):
        """With none there is nothing to ask; with one it becomes the current one."""
        await desk.hear("hey studio open a project")
        assert not desk.spoken.asking and "no projects" in desk.told[-1]
        made = desk.server.projects.make("Bike review")
        await desk.hear("hey studio open a project")
        await desk.hear("bike review")
        assert desk.server.projects.current == made

    async def test_another_command_instead_of_an_answer(self, desk):
        """The question gives way."""
        await desk.script()
        await desk.hear("hey studio open a script")
        await desk.hear("hey studio start")
        assert desk.server.is_prompting and not desk.spoken.asking

    async def test_not_in_a_read(self, desk):
        """The script stays where it is."""
        await desk.script()
        await desk.hear("hey studio start")
        await desk.hear("hey studio open a script")
        assert not desk.spoken.asking and desk.told[-1] == "Stop the read first"


class Ear:
    """A recogniser that notes what it is given."""

    def __init__(self):
        self.on_words, self.fed, self.resets, self.stopped = None, 0, 0, False

    def feed(self, _chunk, _at=None):
        self.fed += 1

    def reset(self):
        self.resets += 1

    def stop(self):
        self.stopped = True


class TestSwitch:
    async def on(self, desk):
        ear = Ear()
        desk.spoken.load, desk.spoken.listen = lambda: "model", lambda: ear
        assert await desk.spoken.switch(True)
        while desk.spoken._loading:
            await asyncio.sleep(0.01)
        return ear

    async def test_off_until_asked_for(self, desk):
        """The microphone isn't opened, and nothing is listened to."""
        desk.spoken.begin()
        assert not desk.spoken.on and not desk.server.meter_wanted() and desk.spoken.listener is None

    async def test_off_once_after_the_update(self, tmp_path, monkeypatch):
        """Switched on before 0.37.0, it is off until asked for again."""
        monkeypatch.setattr(spoken_mod, "load_config", lambda: {"voice_control": {"on": True}})
        assert not WebServer(takes_dir=str(tmp_path / "takes"), media_dir=str(tmp_path / "m")).spoken.on

    async def test_on_and_off(self, desk):
        """On, it is kept, and holds the microphone open between reads; off, all of it goes."""
        ear = await self.on(desk)
        assert desk.config["voice_control"] == {"on": True, "wanted": True} and desk.server.meter_wanted()
        desk.spoken.feed(b"\0\0")
        assert ear.fed == 1
        await desk.spoken.switch(False)
        assert ear.stopped and not desk.server.meter_wanted() and desk.config["voice_control"] == {"on": False, "wanted": False}

    async def test_gives_way(self, desk):
        """Not while the practice has the microphone, nor for a moment while microphones are looked for."""
        await self.on(desk)
        desk.server.practice.screen = "read"
        assert not desk.spoken.wants_mic()
        desk.server.practice.screen = ""
        await desk.spoken.let_go()
        assert not desk.spoken.wants_mic()

    async def test_other_words_in_a_read(self, desk):
        """The recogniser is set up afresh as a read begins and ends."""
        ear = await self.on(desk)
        for reading in (True, True, False):
            desk.server.is_prompting = reading
            desk.spoken.feed(b"\0\0")
        assert ear.resets == 2

    async def test_heard_on_its_own_thread(self, desk):
        """What the listener's thread hears is done on the server's."""
        await desk.script()
        ear = await self.on(desk)
        desk.last = "hey studio start"
        await asyncio.to_thread(ear.on_words, said("hey studio start"), False)
        await asyncio.to_thread(ear.on_words, said("hey studio start"), True)
        await asyncio.sleep(0.05)
        assert desk.server.is_prompting

    async def test_no_model(self, desk):
        """It says why it can't."""
        await desk.spoken.switch(True)
        while desk.spoken._loading:
            await asyncio.sleep(0.01)
        assert "Vosk" in desk.spoken.state()["problem"] and not desk.server.meter_wanted()


class TestForTheOtherApps:
    @pytest.fixture
    async def prompter(self, desk):
        client = TestClient(TestServer(desk.server.app))
        await client.start_server()
        yield client
        await client.close()

    async def test_control(self, desk, prompter):
        """The same commands over HTTP, with the reason when one can't be done."""
        await desk.script()
        assert (await prompter.post("/control", json={"do": "pause"})).status == 409
        assert (await prompter.post("/control", json={"do": "start"})).status == 200 and desk.server.is_prompting
        assert (await prompter.post("/control", json={"do": "start"})).status == 409
        assert (await prompter.post("/control", json={"do": "new_project", "name": "Bikes"})).status == 409
        assert (await prompter.post("/control", json={"do": "stop"})).status == 200
        assert (await prompter.post("/control", json={"do": "new_project", "name": "Bikes"})).status == 200
        assert desk.server.projects.named("Bikes")

    @pytest.mark.parametrize("sent", [{}, [], {"do": "delete"}, {"do": "open_script"}, {"do": "new_project"}, {"do": "new_project", "name": " "}])
    async def test_refuses_anything_else(self, prompter, sent):
        """Only the commands there are."""
        assert (await prompter.post("/control", json=sent)).status == 400

    async def test_switch(self, desk, prompter):
        """Settings turns it on, and only with a yes or a no."""
        assert (await prompter.post("/voice-control", json={"on": "yes"})).status == 400
        assert (await (await prompter.post("/voice-control", json={"on": True})).json())["on"] is True
        assert len((await (await prompter.get("/voice-control")).json())["commands"]) == len(PHRASES)


class TestFreestyle:
    async def test_the_command_is_not_in_the_script(self, monkeypatch):
        """Stopped by voice, the words of the command don't become a line."""
        class Tape:
            path = type("P", (), {"name": "run.wav"})()

            def position(self, moment):
                return moment - 100
        run = FreestyleRun(type("S", (), {})())
        shaped = []
        monkeypatch.setattr(freestyle, "shape", lambda words, marks: shaped.extend(words) or [])

        async def master():
            return {"file": "a/run.wav"}

        async def nothing(*_a):
            return None
        monkeypatch.setattr(run, "_finish", nothing)
        monkeypatch.setattr(run, "_master", master)
        monkeypatch.setattr(run, "_accurate", nothing)
        monkeypatch.setattr(run, "_tell", nothing)
        run.server.line_check = None
        run.cut = 101.2
        run.heard(said("that is all hey studio stop", gap_at=3, start=100), Tape())
        await run._make_lines()
        assert [w[0] for w in shaped] == ["that", "is", "all"]


class TestOnAnotherScreen:
    def test_a_tablet_that_is_the_prompter_shows_what_was_heard(self):
        """A phone or tablet used as the prompter is sent it too."""
        assert for_a_screen({"type": "heard", "say": "Stopped", "seconds": 4}) == {"type": "heard", "say": "Stopped", "seconds": 4}
