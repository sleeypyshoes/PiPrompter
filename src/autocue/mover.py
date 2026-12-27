"""
What moves the script: the reader's voice, or a steady speed they set.

Steady speed is a regular teleprompter, and the fail-safe: the screens run it
by themselves, and nothing here waits for a microphone, a recogniser or the
main loop. The voice then moves nothing. It is still heard and recorded, and
what was read is worked out from the words that were heard, never from where
the script had got to.

The screen that shows the script knows where its rows are, so it says how far
it has come; with none open the place is reckoned from the speed.
"""
from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Callable
from typing import Any

from .config import load_config, save_config

VOICE, STEADY = "voice", "steady"
SLOWEST, FASTEST, USUAL = 40, 320, 140      # words a minute
STEP = 5
REPORT_KEEPS = 2.5          # seconds a screen's word on the place is good for
AFTER_MOVE = 0.4            # seconds after a move in which an older report is not believed
ROW_WORDS = 8               # a nudge with no screen open: about a row
LOST_AFTER = 20.0           # seconds of talk with the place not found, before Steady speed is offered
LOST_GAP = 4.0              # a silence this long is not talk
RECENT = 6.0                # seconds: heard on the script so lately, that is where the reader is
SAVE_AFTER = 1.5            # seconds after the last press before the speed is written down


def clamp(wpm: float) -> int:
    return round(min(FASTEST, max(SLOWEST, wpm)))


class Mover:
    def __init__(self, server: Any, clock: Callable[[], float] = time.monotonic) -> None:
        self.server, self.clock = server, clock
        self.how = VOICE
        self.wpm: int | None = None         # as set by a person; None: the reader's own pace, once it is known
        self.learned: int | None = None
        self.word = 0.0
        self._at = clock()                  # when `word` was right
        self._reported = -99.0
        self._moved = -99.0
        self._task: asyncio.Task[None] | None = None
        self._saving: asyncio.TimerHandle | None = None
        self._told = 0.0
        self.lost = False
        self._lost_since: float | None = None
        self._last_voice = -99.0

    def configure(self, tracking: dict[str, Any] | None) -> None:
        t = tracking or {}
        self.how = STEADY if t.get("mover") == STEADY else VOICE
        self.wpm = clamp(t["steady_wpm"]) if isinstance(t.get("steady_wpm"), (int, float)) else None
        self.learned = clamp(t["learned_wpm"]) if isinstance(t.get("learned_wpm"), (int, float)) else None

    @property
    def steady(self) -> bool:
        return self.how == STEADY

    @property
    def speed(self) -> int:
        return self.wpm or self.learned or USUAL

    @property
    def running(self) -> bool:
        return self.steady and self.server.is_prompting and not self.server.is_paused

    def state(self) -> dict[str, Any]:
        return {"how": self.how, "wpm": self.speed, "learned": self.wpm is None and self.learned is not None,
                "running": self.running, "word": round(self.word, 2), "lost": self.lost}

    async def tell(self, why: str = "") -> None:
        await self.server.broadcast({"type": "mover", **self.state(), "why": why})

    # --------------------------------------------------------------- the place

    def reckon(self) -> None:
        """Where a steady script has got to, if no screen has said."""
        now = self.clock()
        if self.running and now - self._reported > REPORT_KEEPS:
            last = max(0, int(getattr(self.server, "total_words", 0) or 0) - 1)
            self._put(min(float(last), self.word + (now - self._at) * self.speed / 60))
        self._at = now

    def _put(self, word: float) -> None:
        self.word = max(0.0, word)
        self._at = self.clock()
        if self.steady:
            self.server.take_log.position = int(self.word)
            self.server.camera_marks.reached(int(self.word))

    def moved(self, word: float) -> None:
        """Someone put the script somewhere (a jump, Back to the top, another script)."""
        self.word, self._at = max(0.0, float(word)), self.clock()
        self._moved = self._at

    def report(self, word: float) -> bool:
        """A screen says how far its script has come. Whether it was believed."""
        now = self.clock()
        if not self.steady or not self.server.is_prompting or now - self._moved < AFTER_MOVE:
            return False
        self._reported = now
        self._put(word)
        return True

    # -------------------------------------------------------------- the choice

    async def choose(self, how: str) -> None:
        if how not in (VOICE, STEADY) or how == self.how:
            return
        self.reckon()
        if how == STEADY:
            self.moved(self.server.take_log.position)
        self.how = how
        follower = self.server.follower
        if follower is not None and self.steady:
            follower.resume()       # a pause of the script is no reason not to listen
        elif follower is not None:
            # Heard all along: the voice says where the reader is. If it said nothing lately, they are where the script is
            if not follower.place.on or follower.clock() - follower.place.at > RECENT:
                follower.jump(int(self.word))
            if self.server.is_paused:
                follower.pause()
        self.lost, self._lost_since = False, None
        self.server.line_check.steady = self.steady
        self.server.line_check.note_press("steady speed" if self.steady else "follow my voice", word=int(self.word))
        self.server.apply_requested.add("mover")
        self.server.loop_wake.set()
        self._save_soon()
        self.start()
        await self.tell("choice")

    async def set_speed(self, wpm: float) -> None:
        self.reckon()
        self.wpm = clamp(wpm)
        self._save_soon()
        await self.tell("speed")

    async def nudge(self, rows: int) -> None:
        """A row back or on. A screen that shows the script moves by its own rows and says where that was."""
        if not self.steady or not rows:
            return
        rows = max(-20, min(20, rows))
        self.reckon()
        if self.clock() - self._reported > REPORT_KEEPS:
            self._put(self.word + rows * ROW_WORDS)
        await self.server.broadcast({"type": "nudge", "rows": rows, "word": round(self.word, 2)})

    def start(self) -> None:
        """While a steady read is on: keep the place, and tell the other screens now and then."""
        if not self.running:
            return
        self._at = self.clock()
        if self._task is None or self._task.done():
            self._task = asyncio.ensure_future(self._run())

    async def _run(self) -> None:
        while self.running:
            await asyncio.sleep(0.5)
            self.reckon()
            if self.clock() - self._told > 1.0:
                self._told = self.clock()
                with contextlib.suppress(Exception):        # a screen that went away is no reason to stop
                    await self.server.broadcast({"type": "steady_at", "word": round(self.word, 2)})

    # ------------------------------------------------------- learning, and loss

    def learn(self, wpm: float | None) -> None:
        """The reader's own pace, from what was heard: where Steady speed starts from until someone sets it."""
        if wpm and SLOWEST <= wpm <= FASTEST and self.learned != clamp(wpm):
            self.learned = clamp(wpm)
            self._save_soon()

    async def heard(self, on: bool) -> None:
        """Something was heard while following the voice. Long talk with no place found: Steady speed is offered, never taken."""
        now = self.clock()
        if now - self._last_voice > LOST_GAP:
            self._lost_since = None
        self._last_voice = now
        if on or self.steady:
            self._lost_since = None
        elif self._lost_since is None:
            self._lost_since = now
        lost = self._lost_since is not None and now - self._lost_since >= LOST_AFTER
        if lost != self.lost:
            self.lost = lost
            await self.tell("lost" if lost else "found")

    # ------------------------------------------------------------------ saving

    def _save_soon(self) -> None:
        if self._saving is not None:
            self._saving.cancel()
        with contextlib.suppress(RuntimeError):
            self._saving = asyncio.get_running_loop().call_later(SAVE_AFTER, self.save)

    def save(self) -> None:
        self._saving = None
        config = load_config()
        kept = config.setdefault("tracking", {})        # type: ignore[typeddict-item]
        now = {"mover": self.how, "steady_wpm": self.wpm, "learned_wpm": self.learned}
        if any(kept.get(k) != v for k, v in now.items()):
            kept.update(now)                            # type: ignore[typeddict-item]
            save_config(config)
