"""
A freestyle shoot from start to finish (freestyle.py has the shaping).

Start (the ready screen's Freestyle, the remote, or REC ALL pressed in
multicam): a fresh recording, the mic recorded whole, the cameras rolled
(unless multicam rolled them), the second recogniser on for live captions,
no script and no tracking. Marks come in while it runs. Stop: the words
heard are turned to times in the mic track, and then, at the prompter's
own pace: the accurate transcript of the whole track if the online one is
on (the rough words if not, or if it fails), lines, a saved script in
"Freestyle", one take a line, and Tidy if a Claude key is saved.

The screens get {"type": "freestyle", ...} (in `init` too) and
{"type": "captions", "phrases": [...]} while it runs.
"""
from __future__ import annotations

import asyncio
import time
from datetime import datetime
from typing import TYPE_CHECKING, Any

from . import freestyle

if TYPE_CHECKING:
    from .judge import Heard

PIECE = 60.0        # seconds of the mic track read at a time, for the online transcript
CAPTIONS_KEEP = 40.0
CAPTIONS_SHOWN = 8


class FreestyleRun:
    def __init__(self, server: Any, clock: Any = time.monotonic, wall: Any = time.time) -> None:
        self.server = server
        self.clock, self.wall = clock, wall
        self.on = False                 # recording now
        self.phase = "idle"             # idle, recording, transcribing, tidying, done, failed
        self.by = ""                    # who started it: prompter or multicam
        self.detail = ""
        self.started = 0.0              # time of day it began
        self.mono = 0.0                 # and on the monotonic clock
        self.marks: list[float] = []    # monotonic
        self.lines = 0
        self.phrases: list[dict[str, Any]] = []
        self._words: list[freestyle.Word] = []
        self._marks_at: list[float] = []
        self._tape: str = ""
        self._task: asyncio.Future[None] | None = None
        self._caption_at = 0.0
        self.wants_heard = False        # the main loop is to hand over what was heard (heard())

    # ------------------------------------------------------------ the state

    def state(self) -> dict[str, Any]:
        return {"type": "freestyle", "on": self.on, "phase": self.phase, "by": self.by,
                "started": round(self.started, 3), "marks": len(self.marks), "lines": self.lines,
                "detail": self.detail, "captions": self.phrases[-CAPTIONS_SHOWN:]}

    async def _tell(self) -> None:
        await self.server.broadcast(self.state())

    # ------------------------------------------------------- start and stop

    async def start(self, by: str = "prompter") -> bool:
        """Begin a shoot. False if a read or another shoot is under way."""
        s = self.server
        if s.is_prompting or self.on or self.phase in ("transcribing", "tidying"):
            return False
        await s._review_stop_for_read()
        check = s.line_check
        check.close()
        check.script_ref, check.script_name = None, "Freestyle"
        check.keep_master = True
        check.start_session(fresh=True)
        self.on, self.phase, self.by, self.detail = True, "recording", by, ""
        self.started, self.mono = self.wall(), self.clock()
        self.marks, self.lines, self.phrases, self._words = [], 0, [], []
        s.is_paused = False
        s.is_prompting = True
        s.start_prompting_requested = True
        if by != "multicam":
            s._roll_soon(True)
        await s.broadcast({"type": "prompting_state", "prompting": True, "paused": False,
                           "wordIndex": s.take_log.position, "freestyle": True})
        await s.broadcast({"type": "line_check_state", **check.state()})
        await self._tell()
        print(f"[FREE] Freestyle shoot started (by {by})")
        return True

    async def stop(self, cameras: bool = True) -> None:
        """End the shoot (the main loop then hands over what was heard: heard())."""
        if not self.on:
            return
        self.on = False
        s = self.server
        self.wants_heard = True
        s.stop_prompting_requested = True
        s.is_prompting = False
        s.is_listening = False
        s.is_paused = False
        if cameras:
            s._roll_soon(False)
        await s.broadcast({"type": "prompting_state", "prompting": False, "paused": False, "freestyle": True})
        self.phase = "transcribing"
        await self._tell()
        print("[FREE] Freestyle shoot stopped")

    async def cameras_recording(self, on: bool) -> None:
        """The cameras were started or stopped in multicam itself: the shoot follows."""
        if on and not self.server.is_prompting:
            await self.start("multicam")
        elif not on and self.on:
            await self.stop(cameras=False)

    async def mark(self, at: object = None) -> None:
        """That went wrong: `at` is seconds since the start (a caption tapped), else now."""
        if not self.on:
            return
        moment = self.mono + float(at) if isinstance(at, (int, float)) and not isinstance(at, bool) \
            else self.clock()
        self.marks.append(moment)
        await self._tell()

    async def mark_wall(self, when: float) -> None:
        """That went wrong, at a time of day (seconds since 1970): a mark made in multicam."""
        if self.on:
            await self.mark(max(0.0, float(when) - self.started))

    # ---------------------------------------------------- while it records

    async def caption(self, words: list[Heard]) -> None:
        """The words heard so far (monotonic times): the live captions, at most once a second."""
        now = self.clock()
        if not self.on or now - self._caption_at < 1.0:
            return
        self._caption_at = now
        phrases = freestyle.captions([(h.word, h.start - self.mono, h.end - self.mono) for h in words],
                                     now - self.mono, CAPTIONS_KEEP)
        if phrases != self.phrases:
            self.phrases = phrases
            await self.server.broadcast({"type": "captions", "phrases": phrases[-CAPTIONS_SHOWN:]})

    # -------------------------------------------------------- after the stop

    def heard(self, words: list[Heard], tape: Any) -> None:
        """
        From the main loop as the shoot stops, while the mic track is still
        open: what the Pi heard and where the marks are, in its seconds.
        """
        self._tape = ""
        self._words, self._marks_at = [], []
        if tape is not None and getattr(tape, "path", None) is not None:
            self._tape = tape.path.name
            for h in words:
                a, b = tape.position(h.start), tape.position(h.end)
                if a is not None and b is not None:
                    self._words.append((h.word, max(0.0, a), max(0.0, b)))
            self._marks_at = [p for p in (tape.position(m) for m in self.marks) if p is not None]
        self._task = asyncio.ensure_future(self._finish())

    async def _finish(self) -> None:
        try:
            await self._make_lines()
        except Exception as e:  # noqa: BLE001 - the recording is on disk whatever happens here
            self.phase, self.detail = "failed", f"Couldn't make the lines: {e}"
            print(f"[FREE] {self.detail}")
        finally:
            self.server.line_check.keep_master = False
            await self._tell()

    async def _master(self) -> dict[str, Any] | None:
        """The shoot's mic track, once it has been closed and noted (a few seconds after the stop)."""
        check = self.server.line_check
        for _ in range(150):
            found = next((m for m in check.masters if str(m.get("file", "")).endswith("/" + self._tape)), None)
            if found is not None and found.get("started") is not None:
                return found
            await asyncio.sleep(0.2)
        return None

    async def _accurate(self, master: dict[str, Any]) -> list[freestyle.Word] | None:
        """The whole mic track through the online transcript, if it is on (None if not, or it failed)."""
        online = self.server.online
        if not online.active:
            return None
        from .wavs import read_wav, wav_info
        path = self.server.line_check.out_dir / master["file"]

        def read() -> bytes:
            rate, seconds = wav_info(path)
            pieces, at = [], 0.0
            while at < seconds:
                r, samples = read_wav(path, at, PIECE)
                pieces.append(freestyle.to_16k(r, samples))
                at += PIECE
            return b"".join(pieces)

        pcm = await asyncio.to_thread(read)
        done: asyncio.Future[Any] = asyncio.get_running_loop().create_future()

        async def back(result: Any) -> None:
            if not done.done():
                done.set_result(result)
        if not online.submit(pcm, 16000, [], back):
            return None
        result = await done
        if not result:
            return None
        return [(w, a / 1000, b / 1000) for w, a, b in result[1]]

    async def _make_lines(self) -> None:
        s = self.server
        check = s.line_check
        master = await self._master() if self._tape else None
        if master is None:
            self.phase, self.detail = "failed", "No sound was recorded (is a microphone plugged in?)"
            return
        await self._tell()
        words = await self._accurate(master)
        accurate = words is not None
        if words is None:
            words = self._words
        lines = freestyle.shape(words, self._marks_at)
        if not lines:
            self.phase, self.detail = "failed", "Nothing was heard to make lines from"
            return
        title = "Freestyle " + datetime.fromtimestamp(self.started).strftime("%d %b %Y %H.%M")
        text = freestyle.script_of(lines, title)
        folder = s.saved_dir / "Freestyle"
        folder.mkdir(parents=True, exist_ok=True)
        target = s._new_saved_file(title, folder)
        target.write_text(text, encoding="utf-8", newline="\n")
        ref = s._saved_ref(target)
        s.script_text = text
        s._set_loaded(ref["filename"], "saved")
        s.take_log.position = 0
        await s._render_and_broadcast_script()
        takes = check.add_free_takes(lines, freestyle.sentences_for(lines, check.sentences), master, accurate)
        self.lines = len(takes)
        self.detail = "" if accurate else "Rough words: the online transcript is off or couldn't be had"
        await s.broadcast({"type": "line_check_state", **check.state()})
        await s._scripts_changed()
        if accurate and check.director.can_ask():   # the rough words are not sure enough to cut by
            self.phase = "tidying"
            await self._tell()
            await self._tidy(takes)
        self.phase = "done"
        print(f"[FREE] {self.lines} lines made ({'accurate' if accurate else 'rough'} words)")

    async def _tidy(self, takes: list[dict[str, Any]]) -> None:
        """Claude cuts the false starts and the goes given up on, keeping the last (director.tidy_free)."""
        check = self.server.line_check
        tidy = getattr(check.director, "tidy_free", None)
        if tidy is None or not takes:
            return
        answer = await tidy([{"words": [w[0] for w in t["words"]], "marked": bool(t.get("marked"))} for t in takes])
        if not answer:
            return
        for n in answer.get("drop", []):
            if 0 <= n < len(takes) and takes[n].get("rating") != "good":
                takes[n]["rating"], takes[n]["ratedAt"], takes[n]["tidied"] = "bad", takes[n]["at"], True
        for n, cut in (answer.get("cut") or {}).items():
            if 0 <= n < len(takes) and cut:
                takes[n]["cut"], takes[n]["cutByHand"], takes[n]["tidied"] = sorted(cut), True, True
        check._save()
        await self.server.broadcast({"type": "line_check_state", **check.state()})
