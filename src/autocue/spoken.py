"""
Voice control: "Hey Studio, fresh take". Asked for on 2026-12-25, to run the prompter from in front of it with no hands.

It works on the machine itself: no internet, no AI. A recogniser of its own hears the same microphone as the read, and
knows only the commands below (that is what makes it sure of them: the full vocabulary hears "Hey Studio" half the time).

A script must never be taken for a command. So a command counts only when "Hey Studio" comes after a short pause, the
command follows with nothing else in it, and then nothing more is said. Between reads "Hey Studio" alone opens a few
seconds in which the command can be said by itself; in a read it is always both, said in one go. Near a place where the
script itself says "Hey Studio", it is ignored.

A recogniser that knows only the commands can hear nothing else, and is sure of it: on 27 December 2026 it took "of course"
in a script for "pause". So whatever it hears is listened to again, from the sound itself and with every word there is
(_sounds), and counts only when that sounds like the command too, and no more like the script (agrees). Every command that
is done is logged with what was heard, is shown, and can be undone.

A new project's name is asked for on the screen and heard with the full vocabulary. Which script or project to open is
asked for too, and only the names there are are listened for. Nothing here deletes, uploads or changes a setting.

While it is on, the microphone stays open between reads. What it hears is not kept and goes nowhere.
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from collections import deque
from collections.abc import Callable
from datetime import datetime
from typing import TYPE_CHECKING, Any

from aiohttp import web
from rapidfuzz import fuzz

from .config import load_config, save_config
from .judge import Heard
from .listener import Listener

if TYPE_CHECKING:
    from .server import WebServer

HEY, STUDIO = ("hey", "okay"), "studio"
UNKNOWN = "[unk]"
# What can be said, and what it does. The first of each is the one shown to people
PHRASES: dict[str, tuple[str, ...]] = {
    "start": ("start", "start recording", "start reading"),
    "stop": ("stop", "stop recording", "stop reading", "cut"),
    "top": ("fresh take", "new take", "from the top"),
    "again": ("take that again", "again", "do that again", "one more time"),
    "pause": ("pause",),
    "resume": ("carry on", "continue"),
    "freestyle": ("start freestyle", "freestyle"),
    "new_project": ("new project", "start a new project"),
    "open_project": ("open a project", "open project", "change project"),
    "open_script": ("open a script", "open script", "change script"),
}
WHAT = {phrase: what for what, phrases in PHRASES.items() for phrase in phrases}
# "Stop" and "start" sound alike, and a stop that is missed matters most: while recording, "start" is not listened for
WHILE_READING = tuple(phrase for phrase, what in WHAT.items() if what not in ("start", "freestyle") and "start" not in phrase)
HELP = [("start", "Starts the read, and the cameras with it"), ("stop", "Stops them"),
        ("top", "Back to the top of the script, recording"), ("again", "Back to the start of the line, or of the one just read"),
        ("pause", "Holds the script where it is"), ("resume", "Goes on after a pause"), ("freestyle", "Records without a script"),
        ("new_project", "Asks what to call it"), ("open_project", "Asks which one"), ("open_script", "Asks which one")]
QUESTIONS = {"new_project": "What’s the project called?", "open_project": "Which project?", "open_script": "Which script?"}
NEVER_MIND = ("cancel", "never mind", "stop", "forget it")
TRIES = 3               # a question is asked so often, and then let go
LONGEST_NAME = 10       # words: more than that is somebody talking

SURE = 0.7              # how sure the recogniser must be of every word of a command
SURE_WAKE = 0.6         # and of "Hey Studio" itself, which is only ever acted on with a command it is sure of
APART = 0.25            # seconds of quiet before "Hey Studio", or it is part of a sentence
WAITS = 7.0             # seconds for the command, after "Hey Studio" alone
ANSWERS = 15.0          # and for the answer to a question
FEW = 4                 # words after "Hey Studio" that were meant as a command, when they weren't made out
NEAR = 15               # words of the script either side of the reader in which its own "Hey Studio" is looked for
KEPT = 15.0             # seconds of sound held on to, to be listened to again
ROUND = 0.3             # and so much either side of the words
SOUNDS = 52             # how like the whole command the second hearing must be: real ones score 55 to 100, reading under 45
SOUNDS_ALONE = 75       # and like a command said by itself, after "Hey Studio"
NOTED = 20              # commands remembered, for Settings
UNDO = 12.0             # seconds a command can be undone in
ALIKE, CLEARLY = 70, 6  # how much a name must sound like what was said, and by how much more than the next


def grammar(names: list[str] | None = None, reading: bool = False) -> str:
    """The only words listened for, as the recogniser takes them: the commands, and any names one of which was asked for."""
    wakes = [f"{hey} {STUDIO}" for hey in HEY]
    phrases = WHILE_READING if reading else tuple(WHAT)
    said = [f"{wake} {phrase}" for wake in wakes for phrase in phrases] + wakes
    said += phrases if names is None else [*NEVER_MIND, *dict.fromkeys(filter(None, map(_plain, names)))]
    return json.dumps([*said, UNKNOWN])


def command_in(words: list[Heard], awake: bool = False) -> tuple[str, float] | None:
    """
    What a finished stretch of speech asks for, and when that began: a key of PHRASES, "wake" for "Hey Studio" alone,
    "unclear" for "Hey Studio" and a few words not made out, or None. awake: "Hey Studio" was said just before.
    """
    said = [w.word for w in words]
    for i in range(len(words) - 2, -1, -1):
        if said[i] in HEY and said[i + 1] == STUDIO:
            if any(w.conf < SURE_WAKE for w in words[i:i + 2]) or (i and words[i].start - words[i - 1].end < APART):
                return None
            rest = said[i + 2:]
            what = "wake" if not rest else WHAT.get(" ".join(rest)) if all(w.conf >= SURE for w in words[i + 2:]) else None
            return (what or "unclear", words[i].start) if what or len(rest) <= FEW else None
    if awake and words and all(w.conf >= SURE for w in words) and " ".join(said) in WHAT:
        return WHAT[" ".join(said)], words[0].start
    return None


def _letters(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def agrees(words: list[Heard], sounded: str, script: str = "", awake: bool = False) -> bool:
    """Whether the second hearing bears out the first: like what it heard, and no more like the script that is being read."""
    said = [w.word for w in words]
    at = max((i for i in range(len(said) - 1) if said[i] in HEY and said[i + 1] == STUDIO), default=None)
    heard, sound = _letters("".join(said[at or 0:])), _letters(sounded)
    if not sound or (at is None and not awake):
        return False
    like = fuzz.ratio(heard, sound)
    return like >= (SOUNDS if at is not None else SOUNDS_ALONE) and like > fuzz.partial_ratio(sound, _letters(script))


def _plain(text: str) -> str:
    """A name as it would be said."""
    from .script_parser import parse_script
    words = [" ".join(w.all_expansions[0]) if w.all_expansions else w.text for w in parse_script(text).speakable_words]
    return " ".join(re.sub(r"[^\w' ]+", " ", " ".join(words)).lower().split())


def closest(said: str, names: list[str]) -> list[int]:
    """Which of the names was said: one, none, or several that sound as much like it."""
    scores = [fuzz.WRatio(_plain(said), _plain(name)) for name in names]
    best = max(scores, default=0)
    return [i for i, score in enumerate(scores) if score >= ALIKE and score > best - CLEARLY]


class Spoken:
    """Args: server. main.py gives `load` (the speech model, on a thread; None when there is none) and feeds the sound."""

    def __init__(self, server: WebServer) -> None:
        self.server = server
        self.load: Callable[[], Any] = lambda: None
        self.on = bool((load_config().get("voice_control") or {}).get("wanted"))
        self.problem = ""
        self.asking = ""                # the question on the screen: a key of QUESTIONS, "wake", or ""
        self.listener: Any = None
        self._until = 0.0               # when the question is given up on
        self._tries = 0
        self._things: list[dict[str, Any]] = []         # what can be opened, and what each is called
        self._names: list[str] = []
        self._loading: asyncio.Task[None] | None = None
        self._doing: set[asyncio.Task[None]] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._rests_until = 0.0         # the microphone is let go until then (let_go)
        self._reading = False           # what the recogniser was last set up for
        self._model: Any = None
        self._sound: deque[tuple[bytes, float]] = deque()       # the last of what was heard, each piece with when it ended
        self.noted: deque[dict[str, Any]] = deque(maxlen=NOTED)
        self._undo: tuple[str, float, Any] | None = None        # what was done last, until when it can be undone, and what to
        routes = server.app.router
        routes.add_get("/voice-control", self._handle)
        routes.add_post("/voice-control", self._handle_save)
        routes.add_post("/control", self._handle_control)

    # ------------------------------------------------------------ on and off

    def state(self) -> dict[str, Any]:
        return {"on": self.on, "ready": self.listener is not None, "problem": self.problem, "done": list(self.noted)[::-1],
                "commands": [{"say": PHRASES[what][0], "or": list(PHRASES[what][1:]), "does": does} for what, does in HELP]}

    def begin(self) -> None:
        """The prompter has started."""
        if self.on and self._loading is None:
            self._loading = asyncio.create_task(self._load())

    async def _load(self) -> None:
        self._loop, self.problem = asyncio.get_running_loop(), ""
        try:
            self._model = await self._loop.run_in_executor(None, self.load)
            if self._model is None:
                self.problem = "Voice control needs a Vosk speech model. Choose one under Speech model."
            elif self.on:
                self.listener = self.listen()
                self.listener.on_words = self._heard
        except Exception as e:  # noqa: BLE001 - the prompter goes on without it
            print(f"[SPOKEN] {e}")
            self.problem = "Voice control couldn’t start: the speech model didn’t load."
        finally:
            self._loading = None
        await self._tell()

    def listen(self) -> Any:
        """The recogniser: for the commands, for the names there are, or for anything at all while a new name is asked for."""
        from vosk import KaldiRecognizer
        model = self._model

        def make() -> Any:
            if self.asking == "new_project":
                recogniser = KaldiRecognizer(model, 16000)
            else:
                recogniser = KaldiRecognizer(model, 16000, grammar(self._names if self.asking in QUESTIONS else None, self._reading))
            recogniser.SetWords(True)
            return recogniser
        return Listener(make, unknown=True)

    async def close(self) -> None:
        if self._loading is not None:
            self._loading.cancel()
            self._loading = None
        listener, self.listener, self._model = self.listener, None, None
        self.asking = ""
        if listener is not None:
            listener.on_words = None
            await asyncio.get_running_loop().run_in_executor(None, listener.stop)

    async def again(self) -> None:
        """Another speech model was chosen."""
        await self.close()
        self.begin()

    async def switch(self, on: bool) -> bool:
        config = load_config()
        config["voice_control"] = {**(config.get("voice_control") or {}), "on": on, "wanted": on}
        if not save_config(config):
            return False
        if on != self.on:
            self.on, self.problem = on, ""
            await self.again()
        await self._tell()
        return True

    # ---------------------------------------------------------------- hearing

    def wants_mic(self) -> bool:
        """Between reads: whether the microphone is to be open for this. Never over something else that uses the sound."""
        s = self.server
        return bool(self.on and self.listener is not None and not s.practice.screen and not s.review_player.playing and not s.sounding
                    and time.monotonic() >= self._rests_until)

    async def let_go(self) -> None:
        """Shut the microphone for a moment, so that one plugged in since can be looked for."""
        if self.wants_mic() and not self.server.reading():
            self._rests_until = time.monotonic() + 1.5
            for _ in range(20):
                if self.server.audio_idle():
                    return
                await asyncio.sleep(0.05)

    def feed(self, chunk: bytes, at: float | None = None) -> None:
        """The microphone's sound, from the main loop."""
        if self.listener is None or not (self.server.is_prompting or self.wants_mic()):
            return
        if self._reading != bool(self.server.is_prompting):
            self._reading = not self._reading
            self.listener.reset()       # it is given the other commands
        now = time.monotonic() if at is None else at
        self._sound.append((chunk, now))
        while now - self._sound[0][1] > KEPT:
            self._sound.popleft()
        self.listener.feed(chunk, at)

    async def _sounds(self, start: float, end: float) -> str:
        """That stretch of sound again, with the full vocabulary. "" when there is none of it."""
        model, sound = self._model, b"".join(c for c, at in list(self._sound) if at >= start - ROUND and at - len(c) / 32000 <= end + ROUND)
        if model is None or not sound:
            return ""

        def work() -> str:
            from vosk import KaldiRecognizer
            ear, said = KaldiRecognizer(model, 16000), []
            for i in range(0, len(sound), 8000):
                if ear.AcceptWaveform(sound[i:i + 8000]):
                    said.append(json.loads(ear.Result()).get("text", ""))
            return " ".join([*said, json.loads(ear.FinalResult()).get("text", "")]).strip()
        return await asyncio.get_running_loop().run_in_executor(None, work)

    def _heard(self, words: list[Heard], final: bool) -> None:
        """On the listener's thread."""
        if final and words and self._loop is not None:
            self._loop.call_soon_threadsafe(self._soon, words)

    def _soon(self, words: list[Heard]) -> None:
        task = asyncio.ensure_future(self._take(words))
        self._doing.add(task)
        task.add_done_callback(self._doing.discard)

    async def _take(self, words: list[Heard]) -> None:
        try:
            await self.hear(words)
        except Exception as e:  # noqa: BLE001 - logged: a command must never end a read
            print(f"[SPOKEN] {type(e).__name__}: {e}")

    async def hear(self, words: list[Heard]) -> None:
        """A finished stretch of speech."""
        if self.server.practice.screen:
            return
        if self.asking and time.monotonic() > self._until:
            self._ask("")
        if self.asking in QUESTIONS and self.server.reading():
            self._ask("")               # started by hand meanwhile
        reading, awake = bool(self.server.is_prompting), self.asking == "wake" and not self.server.is_prompting
        found = command_in(words, awake)
        if self.asking in QUESTIONS and found is None:
            await self._answer(" ".join(w.word for w in words if w.word != UNKNOWN))
            return
        if found is None or self._in_the_script():
            self._ask("")
            return
        what, began = found
        sounded = await self._sounds(began, words[-1].end)
        if not agrees(words, sounded, self._near(), awake):
            print(f"[SPOKEN] Left alone: it sounded like “{' '.join(w.word for w in words)}”, and was “{sounded}”")
            return
        self._ask("")
        if reading and what in ("wake", "unclear"):
            await self.say("Didn’t catch that. Say it all in one go, like “Hey Studio, stop”")
        elif what in ("wake", "unclear"):
            self._ask("wake", WAITS)
            await self.say("Listening…" if what == "wake" else "Didn’t catch that. Say the command again", WAITS)
        elif what in QUESTIONS:
            if self.server.reading():
                await self.say("Stop the read first")
                return
            self._find(what)
            if what != "new_project" and not self._names:
                await self.say("There are no projects yet" if what == "open_project" else "There are no scripts yet")
                return
            self._tries = 0
            self._ask(what, ANSWERS)
            await self.say(QUESTIONS[what], ANSWERS)
        else:
            undo = self._to_undo(what)
            done, told = await self.do(what, began)
            if not done:
                await self.say(told)
                return
            phrase = " ".join(w.word for w in words if w.start >= began)
            sure = round(min(w.conf for w in words if w.start >= began), 2)
            self.server.line_check.note_press("voice", did=what, heard=phrase, sure=sure, sounded=sounded)
            self.noted.append({"did": what, "at": round(time.time()), "heard": phrase, "sounded": sounded, "sure": sure,
                               "line": self.server.take_log.position if reading else None})
            print(f"[SPOKEN] {datetime.now().strftime('%H:%M:%S')} {what}: heard “{phrase}” (sure {sure:.0%}), “{sounded}” the second time")
            self._undo = (undo[0], time.monotonic() + UNDO, undo[1]) if undo else None
            await self.say(f"{told.split('. ')[0]}: heard “{phrase[0].upper() + phrase[1:]}”", UNDO if undo else 4.0, bool(undo))
            await self._tell()

    def _to_undo(self, what: str) -> tuple[str, Any] | None:
        """What takes a command back, as things are before it."""
        s, at = self.server, self.server.take_log.position
        if s.free.on or what == "freestyle":
            return None
        return {"pause": ("resume", None), "resume": ("pause", None), "start": ("stop", None), "stop": ("start", at),
                "again": ("jump", at), "top": ("jump", at) if s.is_prompting else ("stop", None)}.get(what)

    async def undo(self) -> tuple[bool, str]:
        """The last command taken back, while it can be."""
        undo, self._undo = self._undo, None
        if undo is None or time.monotonic() > undo[1]:
            return False, "There’s nothing to undo now"
        what, _, at = undo
        s = self.server
        if what == "jump":
            if not s.is_prompting:
                return False, "The read has ended"
            await s._on_jump_to_message(None, {"wordIndex": at})
            return True, "Back where you were"
        if what == "start":
            for _ in range(40):                 # the stop is still being tidied away
                if not s.stop_prompting_requested:
                    break
                await asyncio.sleep(0.05)
            s.take_log.position = at
        done, told = await self.do(what)
        return done, "Undone" if done else told

    def _near(self) -> str:
        """The script about here, when it is being read."""
        s = self.server
        if not s.is_prompting or s.free.on or s.parsed_script is None:
            return ""
        at = s.take_log.position
        return " ".join(t.text for t in s.parsed_script.raw_tokens[max(0, at - 2 * NEAR):at + 2 * NEAR])

    def _ask(self, what: str, seconds: float = 0.0) -> None:
        other = what != self.asking and (what in QUESTIONS or self.asking in QUESTIONS)
        self.asking, self._until = what, time.monotonic() + seconds
        if other and self.listener is not None:
            self.listener.reset()       # it is given the other vocabulary

    def _find(self, what: str) -> None:
        """The projects or scripts there are to open."""
        if what == "open_project":
            self._things = self.server.projects.state()["projects"]
        else:
            found = self.server._get_sample_scripts()
            self._things = [x for group in ("saved", "extras", "samples") for x in found[group]]
        self._names = [str(x["name"] if what == "open_project" else x["title"]) for x in self._things]

    def _in_the_script(self) -> bool:
        """Whether the script itself says "Hey Studio" about here."""
        s = self.server
        if not s.is_prompting or s.free.on or s.parsed_script is None:
            return False
        at = s.take_log.position
        words = [re.sub(r"\W", "", t.text.lower()) for t in s.parsed_script.raw_tokens[max(0, at - NEAR):at + NEAR]]
        return any(a in (*HEY, "ok") and b.startswith(STUDIO) for a, b in zip(words, words[1:], strict=False))

    async def _tell(self) -> None:
        await self.server.broadcast({"type": "voice_control", **self.state()})

    async def say(self, text: str, seconds: float = 4.0, undo: bool = False) -> None:
        """On the prompter, large, for somebody standing back from it. undo: with a button that takes it back."""
        await self.server.broadcast({"type": "heard", "say": text, "seconds": seconds, **({"undo": True} if undo else {})})

    # ------------------------------------------------------------------ doing

    async def do(self, what: str, began: float | None = None, sound: bool = False) -> tuple[bool, str]:
        """
        One of the commands that needs no answer, as its button does it. Whether it did, and what to tell the person.
        sound: a freestyle with no cameras, whatever Record is set to.
        """
        s = self.server
        no: Any = None                  # the page that pressed it: none
        s.last_activity = time.monotonic()
        if what in ("stop", "pause", "resume", "again") and not s.is_prompting:
            return False, "Nothing is recording"
        if s.free.on and what != "stop":
            return False, "Only stop works while you record without a script"
        if what == "start":
            if s.is_prompting:
                return False, "Already recording. To end it, say “Hey Studio, stop”"
            return await self._start()
        if what == "stop":
            if s.free.on:
                s.free.cut = began      # the command is no part of what was said
            await s._on_stop_prompting_message(no, {})
            return True, "Stopped"
        if what == "top":
            going = s.is_prompting
            if s.redos is not None:
                return False, "Finish the retakes first, or stop"
            await s._on_reset_message(no, {})
            if going:
                if s.is_paused:
                    await s._on_pause_message(no, {"paused": False})
                return True, "Fresh take, from the top"
            return await self._start("Fresh take, from the top")
        if what == "again":
            word = self._line_start()
            if word is None:
                return False, "There’s no line to go back to"
            await s._on_redo_message(no, {"wordIndex": word})
            if s.is_paused:
                await s._on_pause_message(no, {"paused": False})
            return True, "Take that line again"
        if what in ("pause", "resume"):
            await s._on_pause_message(no, {"paused": what == "pause"})
            return True, "Paused. Say “Hey Studio, carry on”" if what == "pause" else "Carry on"
        if what == "freestyle":
            if s.is_prompting:
                return False, "Stop the read first"
            await s._on_start_freestyle_message(None, {"sound": sound})
            return (True, "Recording sound only, without a script" if s.free.sound_only else "Recording without a script") if s.free.on else (False, "Still working on the last one. Try again in a moment")
        return False, "That isn’t one of the commands"

    async def _start(self, told: str = "Starting") -> tuple[bool, str]:
        s = self.server
        if not (s.script_text or "").strip():
            return False, "There’s no script on the prompter. Say “Hey Studio, open a script”"
        await s._on_start_prompting_message(None, {})  # type: ignore[arg-type]
        return True, told

    def _line_start(self) -> int | None:
        """The start of the line being read, or of the one just finished when this has only just begun."""
        at = self.server.take_log.position
        lines = [line for line in self.server.line_check.sentences if not line.header]
        begun = [line for line in lines if line.first_raw <= at]
        if not begun:
            return lines[0].first_raw if lines else None
        if len(begun) > 1 and at - begun[-1].first_raw < 2 and at < begun[-1].last_raw:
            begun.pop()
        return int(begun[-1].first_raw)

    async def _answer(self, said: str) -> None:
        """The name that was asked for."""
        if len(said) < 3:
            return
        what = self.asking
        self._tries += 1
        if said in NEVER_MIND:
            self._ask("")
            await self.say("Never mind")
            return
        if what == "new_project":
            if len(said.split()) > LONGEST_NAME:
                await self._once_more(f"That’s a long name. {QUESTIONS[what]}")
                return
            self._ask("")
            done, told = await self.new_project(said[0].upper() + said[1:])
            await self.say(told)
            return
        s, names = self.server, self._names
        like = closest(said, names)
        if len(like) != 1:
            few = " or ".join(f"“{names[i]}”" for i in like[:3])
            await self._once_more(f"Which one: {few}?" if like else "Didn’t catch the name. Say it again, or “cancel”")
            return
        self._ask("")
        thing = self._things[like[0]]
        if what == "open_project":
            s.projects.choose(thing["id"])
            await s._projects_changed()
        else:
            text = s._load_sample_script(thing["filename"], thing["source"])
            if text is None:
                await self.say("That script couldn’t be opened")
                return
            await s._open_script(text, thing["filename"], thing["source"])
        await self.say(f"Opened “{names[like[0]]}”")

    async def _once_more(self, told: str) -> None:
        """The question again, but not for ever: it may be somebody talking to somebody else."""
        if self._tries >= TRIES:
            self._ask("")
            await self.say("Leaving that for now")
            return
        self._ask(self.asking, ANSWERS)
        await self.say(told, ANSWERS)

    async def new_project(self, name: str) -> tuple[bool, str]:
        """Make a project and go to it. One of that name already there is gone to."""
        s = self.server
        there = s.projects.named(name) is not None
        made = s.projects.make(name)
        if made is None or not s.projects.choose(made):
            return False, "The project couldn’t be made"
        await s._make_in_studio(made)
        await s._projects_changed()
        return True, f"{'Opened' if there else 'New project'}: “{(s.projects.get(made) or {}).get('name', name)}”"

    # ------------------------------------------------------------- the pages

    async def _handle(self, _request: web.Request) -> web.Response:
        return web.json_response(self.state(), headers={"Cache-Control": "no-store"})

    @staticmethod
    async def _body(request: web.Request) -> dict[str, Any]:
        try:
            data = await request.json()
        except ValueError:
            data = None
        return data if isinstance(data, dict) else {}

    async def _handle_save(self, request: web.Request) -> web.Response:
        on = (await self._body(request)).get("on")
        if not isinstance(on, bool):
            return web.json_response({"error": "Bad request"}, status=400)
        if not await self.switch(on):
            return web.json_response({"error": "Couldn't save the settings"}, status=500)
        return web.json_response(self.state())

    async def _handle_control(self, request: web.Request) -> web.Response:
        """
        The same commands for the suite's other apps: {"do": one of PHRASES}, and {"do": "new_project", "name": …}. With
        {"do": "freestyle", "sound_only": true} that one is made with no cameras, and Record stays as it is set.
        """
        data = await self._body(request)
        what = str(data.get("do") or "")
        more: dict[str, Any] = {}
        if what == "new_project":
            name = data.get("name")
            if not isinstance(name, str) or not name.strip():
                return web.json_response({"error": "A project needs a name"}, status=400)
            if self.server.reading():
                return web.json_response({"error": "Somebody is reading. Stop first"}, status=409)
            done, told = await self.new_project(name)
            mine = self.server.projects.get(self.server.projects.current) or {}
            more = {"id": mine.get("id", ""), "studio": mine.get("studio") or ""}
        elif what == "undo":
            done, told = await self.undo()
        elif what in PHRASES and what not in QUESTIONS:
            self.server.line_check.note_press("asked by another app", did=what)
            done, told = await self.do(what, sound=data.get("sound_only") is True)
            if done and (what == "start" or what == "freestyle" or what == "top"):
                more = await self.server.assist.begun()     # said to have begun only once sound is being kept
            elif done and what == "stop":
                more = {"recording": self.server.line_check.stamp}
        else:
            return web.json_response({"error": "No such command"}, status=400)
        if done:
            await self.say(told)
        return web.json_response({"told": told, **more} if done else {"error": told}, status=200 if done else 409)
