"""
A freestyle shoot from start to finish (freestyle.py has the shaping).

Three ways (`mode`): a new freestyle; added to an earlier freestyle (its
recording carries on and the lines go on the end of its script); or put
into the script on screen, before the line the reader had reached (the lines
go in there under a heading of their own, in the same recording, and the
reader carries on from that line).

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
TWICE = 1.5         # seconds after the start in which a stop from a button is the same press again: ignored
CAPTIONS_KEEP = 40.0
CAPTIONS_SHOWN = 8
MODES = ("new", "add", "insert")
RECENT = 8          # earlier freestyles offered to add to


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
        self.cut: float | None = None   # monotonic: stopped by voice, and the command began here (spoken.py)
        self._cut_at: float | None = None               # the same, in the mic track
        self.mode = "new"
        self.sound_only = False         # this one is made with no cameras: asked for, or Record is set to sound only
        self.target = ""                # add: the freestyle's file (Freestyle/<name>.md)
        self._insert: dict[str, Any] | None = None     # insert: the line it goes before, as it read
        self.next_name = ""             # what the next one is to be called ("" is Freestyle with its date)
        self.name = ""                  # and this one, or the last
        self.made: dict[str, str] | None = None        # the script made of the last one
        self.stamp = ""                 # its recording

    # ------------------------------------------------------------ the state

    def state(self) -> dict[str, Any]:
        return {"type": "freestyle", "on": self.on, "phase": self.phase, "by": self.by,
                "started": round(self.started, 3), "marks": len(self.marks), "lines": self.lines,
                "detail": self.detail, "captions": self.phrases[-CAPTIONS_SHOWN:],
                "mode": self.mode, "sound": self.sound_only, "recent": self.recent(), "insertAt": self.insert_line(),
                "next": self.next_name, "name": self.name, "last": self.stamp if self.made else ""}

    async def call(self, name: object, which: str = "") -> bool:
        """
        A name for the next freestyle ("next"), or for the one being made or just made. Pressing Record never waits
        for one: it can be given before, while it records, or after.
        """
        name = self.server.clean_name(name)
        if which == "next" or not (self.on or self.stamp):
            self.next_name = name
        elif self.made is None:
            if self.mode != "new":
                return False            # it goes into a script that has its name
            self.name = name
            if self.on:
                self.server.line_check.script_name = name or "Freestyle"
        elif not name or not await self.server.rename_recording(self.stamp, name):
            return False
        await self._tell()
        return True

    def moved(self, old: dict[str, str], new: dict[str, str], name: str) -> None:
        """A script was renamed, here or in the library."""
        if self.made == old:
            self.made, self.name = new, name

    def recent(self) -> list[dict[str, str]]:
        """The latest freestyles, newest first: what can be added to."""
        folder = getattr(self.server, "saved_dir", None)
        if folder is None or not (folder / "Freestyle").is_dir():
            return []
        try:
            files = sorted((folder / "Freestyle").glob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True)
        except OSError:
            return []
        return [{"filename": "Freestyle/" + p.name, "title": p.stem} for p in files[:RECENT]]

    def _line_at(self) -> Any:
        """The script's line the reader has reached (the one an insert goes before), or None at the end."""
        s = self.server
        sentences = getattr(s.line_check, "sentences", None) or []
        position = int(getattr(s.take_log, "position", 0) or 0)
        for sentence in sentences:
            if not getattr(sentence, "header", False) and sentence.last_raw >= position:
                return sentence
        return None

    def insert_line(self) -> dict[str, Any] | None:
        """Where an insert would go: None with no script on screen."""
        s = self.server
        if not (getattr(s, "script_text", "") or "").strip() or not getattr(s.line_check, "sentences", None):
            return None
        sentence = self._line_at()
        return {"text": sentence.text if sentence is not None else "", "end": sentence is None}

    async def _tell(self) -> None:
        await self.server.broadcast(self.state())

    # ------------------------------------------------------- start and stop

    async def start(self, by: str = "prompter", mode: str = "new", target: str = "", sound: bool = False, call: Any = None) -> bool:
        """
        Begin a shoot. sound: this one with no cameras, whatever Record is set to. False if a read or another shoot is
        under way, or what it was to go into is gone. call: the interview by link it is of (interview.py).
        """
        s = self.server
        if s.is_prompting or self.on or self.phase in ("transcribing", "tidying"):
            return False
        mode = mode if mode in MODES else "new"
        await s._review_stop_for_read()
        check = s.line_check
        self._insert = None
        heard_of = self._take_so_far(check.events) if by == "multicam" and call is not None else []
        if mode == "add":
            names = {r["filename"] for r in self.recent()}
            in_hand = call is not None and check.stamp == call.stamp and (check.script_ref or {}).get("filename") == target
            target = target if target in names else (self.recent()[0]["filename"] if names else "")
            path = s.saved_dir / target if target else None
            if path is None or not path.is_file():
                mode = "new"
            elif not in_hand:
                # Its script on screen with its recording, which carries on
                await s._open_script(path.read_text(encoding="utf-8"), target, "saved", carry_on=True)
        if mode == "insert":
            at = self.insert_line()
            if at is None:
                mode = "new"
            else:
                sentence = self._line_at()
                spoken = [x for x in check.sentences if not getattr(x, "header", False)]
                before = sum(1 for x in spoken if sentence is not None and x.index < sentence.index) \
                    if sentence is not None else len(spoken)
                self._insert = {"text": at["text"], "spoken": before,
                                "near": (sentence.index / max(1, len(check.sentences))) if sentence is not None else 1.0}
        self.mode, self.target = mode, (target if mode == "add" else "")
        before = check.now()
        kept = self._take_so_far(check.events) if by == "multicam" and mode == "new" else []
        if heard_of and not any(e in check.events for e in heard_of):
            kept = heard_of                 # an interview's recording, opened again
        if mode == "new":
            check.close()
            if call is not None:
                self.name = call.name
            else:
                self.name, self.next_name = self.next_name, ""
            check.script_ref, check.script_name = None, self.name or "Freestyle"
        check.keep_master = True
        self.sound_only = by != "multicam" and (sound or s.mode_now() == "audio")       # multicam is filming already
        check.record_as("audio" if self.sound_only else "video", fresh=(mode == "new"))
        check.start_session(fresh=(mode == "new"))
        self.made, self.stamp = None, check.stamp
        if call is not None:
            check.into, call.stamp = str(call.folder), check.stamp
        by_new = check.now() - before               # the recording has a clock of its own: they are put on it
        check.events.extend({**e, "t": round(e["t"] + by_new, 3)} if abs(by_new) > 0.5 else e for e in kept)
        self.on, self.phase, self.by, self.detail = True, "recording", by, ""
        self.cut = self._cut_at = None
        self.mono = self.clock()
        self.started = check.now() if self.wall is time.time else self.wall()
        self.marks, self.lines, self.phrases, self._words = [], 0, [], []
        s.is_paused = False
        s.is_prompting = True
        s.start_prompting_requested = True
        s.loop_wake.set()
        if by != "multicam" and not self.sound_only:
            s._roll_soon(True)
        await s.broadcast({"type": "prompting_state", "prompting": True, "paused": False,
                           "wordIndex": s.take_log.position, "freestyle": True, "sound": self.sound_only})
        await s.broadcast({"type": "line_check_state", **check.state()})
        await self._tell()
        print(f"[FREE] Freestyle shoot started (by {by}, {mode})")
        return True

    async def stop(self, cameras: bool = True) -> None:
        """End the shoot (the main loop then hands over what was heard: heard())."""
        if not self.on:
            return
        self.on = False
        s = self.server
        self.wants_heard = True
        s.stop_prompting_requested = True
        s.loop_wake.set()
        s.is_prompting = False
        s.is_listening = False
        s.is_paused = False
        if cameras and not self.sound_only:
            s._roll_soon(False)
        await s.broadcast({"type": "prompting_state", "prompting": False, "paused": False, "freestyle": True})
        self.phase = "transcribing"
        await self._tell()
        print("[FREE] Freestyle shoot stopped")

    def _take_so_far(self, events: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """
        What was logged of the multicam take this shoot follows. multicam says the take has begun a moment
        before it says the cameras are recording, which is what starts the shoot: so its start (with the
        camera that was live) and any cut since are already in the recording being put away.
        """
        for n in range(len(events) - 1, -1, -1):
            if events[n].get("event") == "take_ended":
                break
            if events[n].get("event") == "take_started":
                return events[n:] if self._now() - events[n]["t"] < 60 else []      # an old one never ended: not this take
        return []

    def _now(self) -> float:
        """The time of day the recording's events are stamped with."""
        now = getattr(getattr(self.server, "line_check", None), "now", None)
        return float(now()) if self.wall is time.time and now is not None else float(self.wall())

    async def cameras_recording(self, on: bool) -> None:
        """The cameras were started or stopped in multicam itself: the shoot follows."""
        if on and not self.server.is_prompting and not self.server.room.on:     # a podcast is a shoot of its own, made by Studio
            call = self.server.interview if getattr(self.server.recorder, "record_source", "") == "interview" else None
            if call is not None and call.script:            # Record pressed again in the same call: the same recording carries on
                await self.start("multicam", "add", call.script, call=call)
            else:
                await self.start("multicam", call=call)
        elif not on and self.on and not self.sound_only:        # cameras that are no part of it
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
        """
        That went wrong, at a time of day (seconds since 1970): a mark made in multicam. It is told at once, so it
        goes by how long ago that was, which a clock put right in the middle of the shoot does not change.
        """
        if self.on:
            ago = self.wall() - float(when)
            at = self.clock() - (ago if 0 <= ago <= 60 else 0.0)
            await self.mark(max(0.0, at - self.mono))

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
            self._cut_at = tape.position(self.cut) if self.cut is not None else None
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
            if self.phase == "failed" and self.server.line_check.keep_unlined():
                self.detail += ". The session is kept, and listed, as one whole piece"
                await self.server._scripts_changed()
            self.server._shoot_folder_soon(self.server.line_check.stamp)       # with its lines in it now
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
        """The whole mic track, transcribed properly: online, or else by the accurate engine on this computer (None with neither)."""
        words = await self._online(master)
        return words if words is not None else await self.server.local_words.words(self.server.line_check.out_dir / master["file"])

    async def _online(self, master: dict[str, Any]) -> list[freestyle.Word] | None:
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
        if self._cut_at is not None:
            words = [w for w in words if (w[1] + w[2]) / 2 < self._cut_at]
        lines = freestyle.shape(words, self._marks_at)
        if not lines:
            self.phase, self.detail = "failed", "Nothing was heard to make lines from"
            return
        if self.mode == "new":
            title = self.name or "Freestyle " + datetime.fromtimestamp(self.started).strftime("%d %b %Y %H.%M")
            folder = s.saved_dir / "Freestyle"
            folder.mkdir(parents=True, exist_ok=True)
            target = s._new_saved_file(title, folder)
            text = freestyle.script_of(lines, target.stem)
            target.write_text(text, encoding="utf-8", newline="\n")
            ref = s._saved_ref(target)
            self.made, self.name = ref, target.stem
            if s.interview is not None and s.interview.stamp == check.stamp:
                s.interview.script = ref["filename"]
            s.projects.put_script(ref, check.project)
            s.script_text = text
            s._set_loaded(ref["filename"], "saved")
            s.take_log.position = 0
            await s._render_and_broadcast_script()
            sentence_of = freestyle.sentences_for(lines, check.sentences)
        else:
            sentence_of = await self._put_in(lines)
        takes = check.add_free_takes(lines, sentence_of, master, accurate)
        self.lines = len(takes)
        self.detail = "" if accurate else "Rough words: no accurate transcript could be had"
        await s.broadcast({"type": "line_check_state", **check.state()})
        await s._scripts_changed()
        if accurate and check.director.can_ask():   # the rough words are not sure enough to cut by
            self.phase = "tidying"
            await self._tell()
            await self._tidy(takes)
        self.phase = "done"
        print(f"[FREE] {self.lines} lines made ({'accurate' if accurate else 'rough'} words)")

    async def _put_in(self, lines: list[dict[str, Any]]) -> list[int | None]:
        """
        Add or insert: the lines go into the script on screen (kept as any
        edit is), and which of its sentences each line became.
        """
        from . import script_diff
        s = self.server
        check = s.line_check
        body = freestyle.body_of(lines)
        spoken_before = [x for x in check.sentences if not getattr(x, "header", False)]
        base = s.script_text or ""
        if self.mode == "insert" and self._insert is not None:
            heading = "## Freestyle " + datetime.fromtimestamp(self.started).strftime("%H.%M")
            block = heading + "\n\n" + body
            start = int(self._insert["spoken"])
            text = None
            if self._insert.get("text"):
                text = script_diff.insert_before_line(base, self._insert["text"], block, float(self._insert["near"]))
            if text is None:        # the end of the script, or the line no longer found
                text = base.rstrip("\n") + "\n\n" + block + "\n"
                start = len(spoken_before)
        else:
            text = base.rstrip("\n") + "\n\n" + body + "\n"
            start = len(spoken_before)
        s.script_text = text
        listing = s._autosave(text)
        await s._render_and_broadcast_script()
        if listing:
            await s._scripts_changed()
        spoken = [x for x in check.sentences if not getattr(x, "header", False)]
        kept = sum(1 for line in lines if freestyle.line_text(line["words"]))
        if self.mode == "insert" and start + kept < len(spoken):
            # The reader carries on from the line the block went in front of
            s.take_log.position = spoken[start + kept].first_raw
            await s.broadcast({"type": "jump_to", "wordIndex": s.take_log.position})
        return freestyle.sentences_for(lines, spoken[start:start + kept])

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
                takes[n]["cut"], takes[n]["cutByHand"], takes[n]["tidied"] = sorted(cut), sorted(cut), True
        check._save()
        await self.server.broadcast({"type": "line_check_state", **check.state()})
