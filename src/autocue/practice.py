"""
"Show me how": a practice for someone who has never used the prompter, asked for on 2026-12-25 ("the first time someone
uses it, there needs to be some kind of demo or instruction mode"). It opens by itself the first time, and from a button
on the front page after that, for whoever hires the prompter or sits down at it in a studio.

They read a script of its own and learn by doing. The practice is kept here, so the prompter's screen and the remote
show the same step and either can press it; both draw it with static/show-me.js. The words are in practice.json.

It has its own script, place and text size, and its own listener. It never touches the script that is loaded, the takes,
the line check, a recording, the cameras or the uploads, and a real Start ends it at once. All that is kept is that it
has been seen. The owner's five questions (`setup`) do change settings, and are apart from the practice for that reason.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from aiohttp import web

from .config import load_config, save_config, update_config_display
from .follow import Follower
from .listener import Listener

if TYPE_CHECKING:
    from .server import WebServer

TICK = 0.1
STEADY = 0.4            # seconds a word, when there is no voice to follow
QUIET = 10.0            # seconds of a read with nothing followed before it asks whether it can be heard
LEFT = 10 * 60.0        # and with nothing pressed or read before the practice puts itself away
SIZES = (-2, 6)         # how far the text can be made smaller and bigger, in steps

LESSON: dict[str, Any] = json.loads((Path(__file__).parent / "practice.json").read_text(encoding="utf-8"))
FILES = {"/show-me.js": "text/javascript; charset=utf-8", "/show-me.css": "text/css; charset=utf-8"}

NO_MIC = "No microphone was found, so the words move by themselves this time."
NO_MODEL = "The prompter can't listen just now, so the words move by themselves this time."
ASKED = "The words move by themselves now, a little slower than most people talk."
NOT_HEARD = "Can't hear you yet. Is the microphone switched on? Or press Move the words for me."


class Practice:
    """Args: server. main.py gives `load`, which returns the speech model (on a thread; None when it can't follow a voice)."""

    def __init__(self, server: WebServer) -> None:
        self.server = server
        self.steps: list[dict[str, Any]] = LESSON["steps"]
        self.titles = list(dict.fromkeys(s["title"] for s in self.steps))
        words = [line.split() for line in LESSON["lines"]]
        self.starts = [sum(len(w) for w in words[:i]) for i in range(len(words) + 1)]      # and the end, last
        self.load: Callable[[], Any] = lambda: None
        self.listen: Callable[[Any], Any] = Listener.for_vosk
        self.screen = ""            # "" (shut), welcome, front, scripts, read, done or setup
        self.step = -1              # of the lesson; -1 outside it
        self.resume = 0             # where it was left, until the prompter is restarted
        self._clean()
        self.listener: Any = None
        self.follower: Follower | None = None
        self._loading: asyncio.Task[None] | None = None
        self._running: asyncio.Task[None] | None = None
        self._told = ""
        routes = server.app.router
        routes.add_get("/practice", self._handle)
        routes.add_post("/practice", self._handle_do)
        for path in FILES:
            routes.add_get(path, self._handle_file)

    def _clean(self) -> None:
        self.word = self.size = self.question = 0
        self.rec = self.menu = False
        self.steady = False         # the words move by themselves: no microphone, or it was asked for
        self.tip = ""
        self.until = 0              # the word a "keep reading" step ends at
        self._touched = self._moved = time.monotonic()

    # ------------------------------------------------------------ what is shown

    @property
    def now(self) -> dict[str, Any] | None:
        return self.steps[self.step] if self.step >= 0 else None

    def state(self) -> dict[str, Any]:
        step = self.now
        return {"screen": self.screen, "step": self.step, "part": self.titles.index(step["title"]) + 1 if step else 0,
                "word": self.word, "size": self.size, "rec": self.rec, "menu": self.menu, "tip": self.tip,
                "ready": self.steady or self.listener is not None, "steady": self.steady, "deaf": self.tip == NOT_HEARD, "question": self.question,
                "resume": self.resume > 0, "chosen": self.step > 1, **(self._answers() if self.screen == "setup" else {})}

    def _answers(self) -> dict[str, Any]:
        """How the owner's five things stand now."""
        kept = load_config().get("show_me") or {}
        return {"glass": bool(self.server.settings.get("mirrorHorizontal")), "after": self.server._after()["after"],
                "greet": bool(kept.get("greet"))}

    async def tell(self) -> None:
        state = self.state()
        said = json.dumps(state)
        if said != self._told:
            self._told = said
            await self.server.broadcast({"type": "practice", **state})

    # --------------------------------------------------------- opening and shutting

    def first(self) -> bool:
        """Whether nobody has used this prompter yet: the practice was never opened, and nothing was ever recorded."""
        kept = load_config().get("show_me") or {}
        return not kept.get("seen") and not any(Path(self.server.media_dir).glob("session_*.json"))

    async def greet(self) -> None:
        """At a start-up: the welcome, the first time ever, or every time where the owner asked for that."""
        if (load_config().get("show_me") or {}).get("greet") or self.first():
            await self._show("welcome")

    def _keep(self, **what: bool) -> bool:
        config = load_config()
        kept = {**(config.get("show_me") or {}), "seen": True, **what}
        if kept == config.get("show_me"):
            return True
        config["show_me"] = kept
        return bool(save_config(config))

    async def _show(self, screen: str) -> None:
        """One of the screens outside the lesson."""
        self._quiet()
        self._clean()
        self.screen, self.step = screen, -1
        if self._running is None or self._running.done():
            self._running = asyncio.create_task(self._run())
        await self.tell()

    async def end(self) -> None:
        """Shut, whatever it was doing: Leave, Skip, or a real read begun from anywhere."""
        if not self.screen:
            return
        if self.step >= 0:
            self.resume = self.step
        self._quiet()
        self._clean()
        self.screen, self.step = "", -1
        await self.tell()

    async def close(self) -> None:
        """The prompter is stopping."""
        self._quiet()
        if self._running is not None:
            self._running.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._running

    # ------------------------------------------------------------------ hearing

    @property
    def hearing(self) -> bool:
        """Whether the microphone is wanted: only on the script."""
        return self.screen == "read" and not self.steady

    def feed(self, chunk: bytes, at: float | None = None) -> None:
        """The microphone's sound, from the main loop. It goes to the recogniser and nowhere else."""
        if self.listener is not None and self.hearing:
            self.listener.feed(chunk, at)

    def _listen(self) -> None:
        if self._loading is None and self.listener is None and not self.steady:
            self._loading = asyncio.create_task(self._load())

    async def _load(self) -> None:
        from .server import render_script_with_word_indices
        try:
            model = await asyncio.get_running_loop().run_in_executor(None, self.load)
        except Exception as e:  # noqa: BLE001 - the practice goes on without it
            print(f"[PRACTICE] No speech model: {e}")
            model = None
        self._loading = None
        if self.step < 0:
            return                          # left while it was loading
        if model is None:
            self._by_itself(NO_MODEL)
        else:
            self.follower = Follower(render_script_with_word_indices("\n\n".join(LESSON["lines"]))[2], at=self.word)
            self.listener = self.listen(model)
            self.listener.on_words = self._heard
            self._moved = time.monotonic()
        await self.tell()

    def _heard(self, words: list[Any], final: bool) -> None:
        """On the listener's thread."""
        follower = self.follower
        if follower is not None and self.rec and not self.menu:
            follower.hear(words, final)

    def _quiet(self) -> None:
        """The recogniser and its model go: on a Pi they are the biggest thing in memory."""
        if self._loading is not None:
            self._loading.cancel()
            self._loading = None
        listener, self.listener, self.follower = self.listener, None, None
        if listener is not None:
            listener.on_words = None
            asyncio.get_running_loop().run_in_executor(None, listener.stop)

    def _by_itself(self, why: str) -> None:
        self.steady, self.tip = True, why
        self._quiet()

    # --------------------------------------------------------------- the reading

    def _line(self, word: int) -> int:
        return next(i for i in range(len(self.starts) - 1) if word < self.starts[i + 1] or i == len(self.starts) - 2)

    def _put(self, word: int) -> None:
        self.word = max(0, min(self.starts[-1] - 1, word))
        self._moved = time.monotonic()
        if self.follower is not None:
            self.follower.jump(self.word)

    async def _run(self) -> None:
        stepped = asked = 0.0
        while self.screen:
            await asyncio.sleep(TICK)
            try:
                now = time.monotonic()
                if self.server.reading():
                    await self.end()
                    return
                if self.step >= 0 and now - max(self._touched, self._moved) > LEFT:
                    await self.end()        # whoever it was has gone: the microphone is shut
                    return
                if self.hearing and now - asked > 1.0:
                    asked = now
                    self.server._keep_mic_open()
                    if self.server.level()["missing"]:
                        self._by_itself(NO_MIC)
                if self.rec and not self.menu:
                    if self.steady and now - stepped >= STEADY:
                        stepped = now
                        self._steady_step()
                    elif not self.steady:
                        self._voice_step(now)
                    await self._read_far_enough()
                await self.tell()
            except Exception as e:  # noqa: BLE001 - logged, and the practice goes on
                print(f"[PRACTICE] {type(e).__name__}: {e}")

    def _steady_step(self) -> None:
        """A word on, stopping where there is something to press."""
        step = self.now or {}
        stop = self.until if step.get("wait") else {"again": self.starts[3], "bigger": self.starts[5]}.get(step.get("do", ""), self.starts[-1])
        if self.word < min(stop, self.starts[-1] - 1):
            self.word += 1
            self._moved = time.monotonic()

    def _voice_step(self, now: float) -> None:
        place = self.follower.news() if self.follower is not None else None
        if place is not None and place.on and place.raw != self.word:
            self.word = min(place.raw, self.starts[-1] - 1)
            self._moved = now
            if self.tip == NOT_HEARD:
                self.tip = ""
        elif self.listener is not None and (self.now or {}).get("wait") and now - self._moved > QUIET:
            self.tip = NOT_HEARD

    async def _read_far_enough(self) -> None:
        # A word short will do: the last of a line is the one a recogniser is surest to miss
        if (self.now or {}).get("wait") and self.word >= min(self.until, self.starts[-1] - 1) - 1:
            await self._go(self.step + 1)

    async def _go(self, step: int) -> None:
        """To a step, with its scene set, so that any can be skipped, gone back to or carried on from."""
        if step >= len(self.steps):
            self.resume = 0
            await self._show("done")
            return
        self.step = step = max(0, step)
        now = self.steps[step]
        self.screen, self.menu, self.tip = now["screen"], False, self.tip if self.tip in (NO_MIC, NO_MODEL, ASKED) and "wait" in now else ""
        self._moved = time.monotonic()
        if self.screen == "read":
            reads = next(i for i, s in enumerate(self.steps) if s.get("do") == "record")
            self.rec = step > reads
            self._listen()
            if step <= reads + 1 and self.word:
                self._put(0)
            elif now.get("do") == "again" and self.word < self.starts[3] - 2:
                self._put(self.starts[3] - 1)
            elif step > reads + 3 and self.word < self.starts[3] - 2:
                self._put(self.starts[4])
            if now.get("wait"):
                self.until = self.starts[self._line(self.word) + 1 if now["wait"] == "line" else now["wait"]]
        else:
            self.rec, self.word = False, 0
        await self.tell()

    # -------------------------------------------------------------- the buttons

    async def do(self, what: str, to: Any = None) -> str:
        """A button on either screen. Returns why not, or ""."""
        self._touched = self._moved = time.monotonic()
        self.server.last_activity = self._touched
        if self.server.reading():
            return "Stop the prompter first"
        if what == "show":
            await (self._go_on() if self.resume and not self.screen else self._show("welcome") if not self.screen else self.tell())
        elif not self.screen:
            return "The practice was closed"
        elif what == "steady" and self.step >= 0:
            self._by_itself(ASKED)
            await self.tell()
        elif self.menu:
            await self._menu(what)
        elif self.step >= 0:
            await self._lesson(what)
        elif self.screen == "setup":
            return await self._setup(what, to)
        elif what == "lesson":
            self._keep()
            self.resume = 0
            await self._show("front")
            await self._go(0)
        elif what == "setup":
            self._keep()
            await self._show("setup")
        elif what in ("skip", "home", "back", "stop"):
            self._keep()
            await self.end()
        return ""

    async def _go_on(self) -> None:
        step, self.resume = self.resume, 0
        while "wait" in self.steps[step]:
            step -= 1
        await self._show("front")
        await self._go(step)

    async def _menu(self, what: str) -> None:
        if what in ("carry", "menu", "back", "stop"):
            self.menu = False
            await self.tell()
        elif what in ("prev", "next"):
            way = -1 if what == "prev" else 1
            step = self.step + way
            while 0 < step < len(self.steps) and "wait" in self.steps[step]:
                step += way
            await self._go(step)
        elif what == "leave":
            await self.end()

    async def _lesson(self, what: str) -> None:
        """The button the step waits for, or another: that does what is harmless, or says it comes later. Never lost."""
        step = self.now or {}
        on = self.screen == "read" and self.rec
        if what == step.get("do"):
            if what == "again":
                self._again()
            elif what == "bigger":
                self.size = min(SIZES[1], self.size + 1)
            await self._go(self.step + 1)
            return
        if what in ("menu", "stop", "back") and not (what == "back" and self.screen == "read"):
            self.menu = True
        elif what in ("bigger", "smaller") and self.screen == "read":
            self.size = max(SIZES[0], min(SIZES[1], self.size + (1 if what == "bigger" else -1)))
        elif what == "again" and on:
            self._again()
        elif what in ("back", "on") and self.screen == "read":
            line = self._line(self.word) + (1 if what == "on" else -1)
            self._put(self.starts[max(0, min(len(self.starts) - 2, line))])
        elif what == "record" and self.screen == "read":
            self.rec = not self.rec
            self._put(self.word)
        elif step.get("do") and what not in ("carry", "prev", "next", "leave", self.steps[max(0, self.step - 1)].get("do")):
            # (those are a press that came twice, before the screen had changed)
            self.tip = "That one comes later. " + step["say"]
        await self.tell()

    def _again(self) -> None:
        """Back to the start of the line, or of the one before when this one has only just begun."""
        line = self._line(self.word)
        if self.word - self.starts[line] < 2:
            line = max(0, line - 1)
        self._put(self.starts[line])

    async def _setup(self, what: str, to: Any) -> str:
        said = ""
        if what == "next" and self.question < len(LESSON["setup"]) - 1:
            self.question += 1
        elif what in ("back", "stop") and self.question:
            self.question -= 1
        elif what in ("next", "back", "stop"):
            await self._show("welcome")
            return ""
        elif what == "glass":
            # The menus too: they are read in the same glass
            await self.server._on_settings_message(None, {"settings": {"mirrorHorizontal": True, "mirrorMenus": True} if to else {"mirrorHorizontal": False}})  # type: ignore[arg-type]
            if not save_config(update_config_display(load_config(), self.server.settings)):
                said = "Couldn't save the settings"
        elif what == "greet" and not self._keep(greet=bool(to)):
            said = "Couldn't save the settings"
        await self.tell()               # "told" does only this: the microphone and After filming are changed where they always are
        return said

    # ---------------------------------------------------------------- the pages

    async def _handle(self, _request: web.Request) -> web.Response:
        return web.json_response({"lesson": LESSON, "state": self.state()}, headers={"Cache-Control": "no-store"})

    async def _handle_do(self, request: web.Request) -> web.Response:
        try:
            data = await request.json()
        except ValueError:
            data = None
        if not isinstance(data, dict) or not isinstance(data.get("do"), str):
            return web.json_response({"error": "Bad request"}, status=400)
        problem = await self.do(data["do"], data.get("to"))
        return web.json_response({"error": problem} if problem else self.state(), status=409 if problem else 200)

    async def _handle_file(self, request: web.Request) -> web.StreamResponse:
        return web.FileResponse(Path(__file__).parent / "static" / request.path[1:],
                                headers={"Content-Type": FILES[request.path], "Cache-Control": "no-cache"})
