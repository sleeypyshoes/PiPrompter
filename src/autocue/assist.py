"""
What GORILLAGEAR Studio's connector asks of the prompter, for an AI that
runs a read with somebody: what is on the screen and whether sound is
really being recorded (`GET /assist`), the microphone (`/assist/sound`),
what is right and wrong with a recording (`/assist/recording/<stamp>`),
and the few things that had a button and no address (`POST /assist/do`).

Everything done here is done as its button does it. Nothing is ever
written over or deleted without a copy: a script changed or deleted from
here is kept as it was in `scripts_before`, beside the takes.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import re
import time
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
from aiohttp import web

from . import allsettings, bestwords, correct, soundcheck, suite
from .bin import Refused as BinRefused
from .camera_access import HERE, clean_name
from .judge import Heard, align, choose_words, same_word, sentence_at
from .linecheck import LineCheck
from .review_player import pieces_from
from .script_parser import normalize_word
from .soundpage import MUTED, Refused
from .suite import one_program
from .wavs import read_wav

if TYPE_CHECKING:
    from .server import WebServer

BEFORE = "scripts_before"
BEFORE_KEPT = 300           # copies of scripts as they were: the oldest go first
HEARD = "heard.json"        # what was made out in each run, kept beside the run
STARTS_IN = 25.0            # seconds a read is given to begin: a Pi takes its time over the speech model
VIEW_IN = 5.0               # and a screen is given to come into view and say so
CLIPPED = 0.999
PAUSE = 2.5                 # seconds with nobody speaking that are worth a mention, in the middle of a line
UNSURE = 0.5                # the recogniser's own confidence in a word, under which a difference is only a maybe
ABOUT_MOST, ABOUT_WORDS = 20, 80         # recordings told of at once, and the words given of each
FEW = 5                     # threes of words under which a recording is too short to say what it is of
FITS = 0.6                  # how much of a line has to be heard in one place for that to be the line
ASK_FOR = 600               # seconds a question of an AI stands, as in Studio (requests.go)
SHOWN_FOR = 6.0             # seconds since a screen last said what it shows, after which it isn't believed
REMOTE_FOR = 25.0           # and since a remote last said that it is in view, which it does every ten

# What may be set of how the script looks: the name here, the setting's own, and what it may be
LOOK: dict[str, tuple[str, Any]] = {
    "text_size": ("fontSize", (20, 160)), "line_height": ("lineHeight", (1.0, 3.0)), "eye_line": ("eyeLine", (5, 80)),
    "side_margin": ("sideMargin", (0, 40)), "mirror": ("mirrorHorizontal", bool), "upside_down": ("mirrorVertical", bool)}


def key_of(html: str) -> str:
    """Which script a screen shows: what it is given with the script, and says again once that is what is on it."""
    return hashlib.sha1((html or "").encode("utf-8")).hexdigest()[:12]


def device_kind(agent: str, touch: bool) -> str:
    """What a browser says it runs on, as deviceName() in camera-access.js has it. An iPad says that it is a Mac, one worked with a finger."""
    if re.search(r"GorillagearTV/|\bAFT[A-Z0-9]+\b|\bGoogle TV\b|\bAndroid TV\b|SMART-TV|Web0S", agent):
        return "TV"
    if "iPhone" in agent:
        return "iPhone"
    if "iPad" in agent or ("Macintosh" in agent and touch):
        return "iPad"
    if "Android" in agent:
        return "Android phone" if "Mobile" in agent else "Android tablet"
    kinds = {"Windows": "Windows computer", "Macintosh": "Mac", "CrOS": "Chromebook", "Linux": "Linux computer"}
    return next((name for word, name in kinds.items() if word in agent), "A device")


def threes(text: str) -> set[tuple[str, ...]]:
    """Every three words in a row, to tell which script something was read from, whatever was misheard or left out."""
    words = re.sub(r"[^\w\s']", " ", text.lower()).split()
    return set(zip(words, words[1:], words[2:], strict=False))


def compare(check: LineCheck, line: int, heard: list[Heard]) -> dict[str, Any]:
    """
    A line of the script beside what was heard about there: {missed, changed, added, exact, right (how much of it was said, 0 to 1),
    said, at, ends}. Of words that go on before and after the line, only its own stretch counts.
    """
    whole, heard = heard, bestwords.spoken(heard, bestwords.words_of([check.sentences[line]]))
    said = [normalize_word(h.word) for h in heard]
    script = [w for w, _slot in choose_words(check.sentences[line], said)]
    pairs, _cost = align(script, said)
    missed: list[dict[str, Any]] = []
    added: list[dict[str, Any]] = []
    changed: list[dict[str, Any]] = []
    right = 0
    for s, h in pairs:
        where = {} if h is None else {"at": round(heard[h].start, 2), "sure": heard[h].conf >= UNSURE}
        if h is None:
            missed.append({"word": script[s or 0]})
        elif s is None:
            added.append({"word": heard[h].word, **where})
        elif same_word(script[s], said[h]):
            right += 1
        else:
            changed.append({"script": script[s], "said": heard[h].word, **where})
    its = [h for _s, h in pairs if h is not None]
    stretch = [h for h in whole if h.end > heard[min(its)].start and h.start < heard[max(its)].end] if its else []
    return {"missed": missed, "changed": changed, "added": added, "exact": not (missed or changed or added), "right": round(right / max(1, len(script)), 2),
            "said": " ".join(h.word for h in stretch), "at": round(stretch[0].start, 2) if stretch else None, "ends": round(stretch[-1].end, 2) if stretch else None}


def sound_of(path: Path, start: float = 0.0, seconds: float | None = None) -> dict[str, Any]:
    """How a stretch of a recording sounds: levels in dB below full scale, clipping, and long silences, with times in seconds."""
    rate, x = read_wav(path, max(0.0, start), seconds)
    if not rate or not len(x):
        return {"problems": ["There is no sound in it"]}
    step = max(1, rate // 10)
    whole = len(x) // step * step
    tenths = np.abs(x[:whole]).reshape(-1, step).max(axis=1) if whole else np.zeros(0)
    power = (x[:whole].astype(np.float64).reshape(-1, step) ** 2).mean(axis=1) if whole else np.zeros(0)
    found = {"seconds": round(len(x) / rate, 2), "peak": round(float(20 * np.log10(max(1e-6, np.abs(x).max()))), 1)}
    heard = power[power > 1e-12]
    floor = speech = None
    if len(heard):
        db = 10 * np.log10(heard)
        floor, speech = round(float(np.percentile(db, 10)), 1), round(float(np.percentile(db, 95)), 1)
        found.update(room=floor, voice=speech)
    clipped = [round(start + i / 10, 1) for i in np.flatnonzero(tenths >= CLIPPED)]
    silences: list[dict[str, float]] = []
    if floor is not None and speech is not None and speech - floor > soundcheck.NO_SPEECH:
        quiet = 10 * np.log10(np.maximum(power, 1e-12)) < max(floor + 6.0, speech - 30.0)
        began = None
        for i, q in enumerate([*quiet, False]):
            if q and began is None:
                began = i
            elif not q and began is not None:
                if began > 0 and i < len(quiet) and (i - began) / 10 >= PAUSE:
                    silences.append({"at": round(start + began / 10, 1), "seconds": round((i - began) / 10, 1)})
                began = None
    problems = soundcheck.warnings(None, {"speech": speech, "peak": found["peak"], "floor": floor}, [])
    if speech is not None and floor is not None and speech - floor < soundcheck.NO_SPEECH or speech is None:
        problems = ["No speech was heard. Was the microphone on?"]
    if clipped:
        problems.insert(0, f"It clips {len(clipped)} time{'' if len(clipped) == 1 else 's'}: the loudest sound is cut off")
    return {**found, "clipped_at": clipped[:40], "long_pauses": silences[:40], "problems": problems}


class Assist:
    def __init__(self, server: WebServer) -> None:
        self.server = server
        self.trouble = ""               # what is wrong with the microphone, in the words the screens were given
        self.starts_in = STARTS_IN
        self._listening: dict[str, asyncio.Task[Any]] = {}      # recordings being made out, by stamp
        self._ear = asyncio.Lock()      # one at a time: it is heavy work
        self._page: dict[str, Any] = {}             # what a page last said it was playing
        self.view_in = VIEW_IN
        self.asks: list[dict[str, Any]] = []        # what an AI wants a yes for, as Studio last said

    def mount(self, routes: web.UrlDispatcher) -> None:
        routes.add_get("/assist", self._handle_now)
        routes.add_get("/assist/sound", self._handle_sound)
        routes.add_post("/assist/sound", self._handle_sound_save)
        routes.add_get("/assist/recording/{stamp}", self._handle_recording)
        routes.add_post("/assist/about", self._handle_about)
        routes.add_get("/assist/look", self._handle_look)
        routes.add_post("/assist/look", self._handle_look_save)
        routes.add_get("/assist/settings", self._handle_settings)
        routes.add_post("/assist/settings", self._handle_settings_save)
        routes.add_post("/assist/do", self._handle_do)
        routes.add_put("/assist/asks", self._handle_asks)
        routes.add_post("/assist/answer", self._handle_answer)

    def told(self, message: dict[str, Any]) -> None:
        """Everything the screens are told passes here: of it, only how the microphone is."""
        if message.get("type") == "audio_status":
            self.trouble = "" if message.get("ok") else str(message.get("message") or "The microphone isn't working")

    # ------------------------------------------------------- what is going on

    def screens(self) -> list[dict[str, Any]]:
        """What each open screen of the prompter says is on it."""
        out, now = [], time.monotonic()
        for ws in list(self.server.websockets):
            said = getattr(ws, "showing", None)
            if said is not None and not ws.closed:
                fresh = now - said["heard"] < SHOWN_FOR
                out.append({**self._device(ws), "in_view": said["seen"], "reading_view": said["reading"], "right_script": said["key"] == key_of(self.server.script_html),
                            "line": said["line"], "answering": fresh, "awake": said["seen"] and fresh})
            elif (tablet := self.server.prompters.known.get(ws)) is not None and not ws.closed:
                # A phone or tablet that is a prompter: the server moves its script, so it has the right one
                out.append({**self._device(ws), "name": tablet["name"], "in_view": tablet["ready"], "reading_view": True, "right_script": True,
                            "line": "", "answering": True, "awake": tablet["ready"], "stays_awake": tablet["awake"]})
        return out

    def _device(self, ws: Any) -> dict[str, Any]:
        """What a screen is: the name it has on the list of devices, if it is there, and its kind."""
        access = self.server.camera_access
        kind = device_kind(getattr(ws, "agent", ""), getattr(ws, "touch", False))
        known = access.device(access.screens.get(ws, "")) if not getattr(ws, "here", False) else None
        return {"name": "This computer" if getattr(ws, "here", False) else clean_name(known["name"]) if known and known.get("name") else kind, "type": kind}

    def remotes(self) -> list[dict[str, Any]]:
        """The remotes that are open: none of them shows the script to read from."""
        now = time.monotonic()
        return [{**self._device(ws), "awake": now - ws.remote_seen < REMOTE_FOR} for ws in list(self.server.websockets)
                if getattr(ws, "remote_seen", -99.0) > 0 and getattr(ws, "showing", None) is None and not ws.closed]

    async def seen(self, ws: Any, data: dict[str, Any]) -> None:
        """A screen says what is on it. One with another script than it should have is given the right one again."""
        s, key = self.server, str(data.get("key") or "")
        ws.touch = data.get("touch") is True
        ws.showing = {"key": key, "line": " ".join(str(data.get("line") or "").split())[:300], "reading": data.get("reading") is True,
                      "seen": data.get("seen") is True, "heard": time.monotonic()}
        right = key_of(s.script_html)
        if data.get("reading") is True and key != right and getattr(ws, "mended", "") != right:
            ws.mended = right           # once for each script: a screen that can't show it isn't sent it for ever
            print("[SCREEN] It showed another script than the one on the prompter: sent again")
            await ws.send_json({"type": "script_updated", "script": s.script_text, "scriptHtml": s.script_html, "totalWords": s.total_words,
                                "wordIndex": s.take_log.position, "loadedScript": s._loaded_script_info()})

    def _script(self) -> dict[str, Any] | None:
        s = self.server
        if not s.script_text.strip():
            return None
        at = sentence_at(s.line_check.sentences, s.take_log.position)
        lines = [x for x in s.line_check.sentences if not x.header and x.slots]
        return {"title": s._script_display() or "Untitled", **(s._loaded_script_info() or {}), "lines": len(lines),
                "line": lines.index(at) + 1 if at in lines else 0, "line_says": at.text if at is not None else ""}

    def recording(self) -> dict[str, Any]:
        """Whether sound is being kept at this moment, and in what."""
        s, tape = self.server, self.server.line_check.master
        if tape is None:
            return {"on": False}
        return {"on": tape.seconds > 0 and not tape.failed, "seconds": round(tape.seconds, 1), "file": str(tape.path), "recording": s.line_check.stamp,
                "run": len(s.line_check.masters) + 1, "rate": tape.rate, **({"problem": tape.failed} if tape.failed else {})}

    def _in_view(self) -> bool:
        return any(x["reading_view"] and x["in_view"] for x in self.screens())

    def now(self) -> dict[str, Any]:
        s = self.server
        screens = self.screens()
        doing = "recording without a script" if s.free.on else "stopped" if not s.is_prompting else "paused" if s.is_paused \
            else "reading" if s.is_listening else "starting"
        problems = []
        sound = self.recording()
        if self.trouble and (s.reading() or not sound["on"]):
            problems.append(self.trouble)
        if s.reading() and s.is_listening and not sound["on"]:
            problems.append("The read is on, but no sound is being recorded")
        looked = [x for x in screens if x["reading_view"] and x["answering"]]
        if looked and not all(x["right_script"] for x in looked):
            problems.append("A screen still shows another script")
        if s.is_prompting and not self._in_view():
            problems.append("The prompter isn't in view on any screen: open it in Studio, or on the tablet that shows the script")
        if s.ear.shut and not s.ear.met and not s.room.on:
            problems.append("The input level inside the microphone's adapter is " + ("muted" if s.ear.shut == MUTED else "at 0")
                            + ", so nothing can be heard. While nothing is being recorded, offer to turn it up: set_microphone with level 70")
        elif s.ear.waiting and not s.room.on:
            problems.append("The microphone chosen has heard no voice since it was plugged in: it may be a socket with no mic in it. "
                            "Have the person check it and say something, then look at audio_status, before anything is recorded")
        if doing == "stopped" and (quiet := s.quiet_mic.says()):
            problems.append(quiet)
        return {"doing": doing, "sound": sound, "script": self._script(), "screens": screens, "remotes": self.remotes(), "sound_only": s.mode_now() == "audio",
                "cameras": self._cameras(), "filming": s.projects.filmed_for(), "playing": self.playing(), "problems": problems}

    def _cameras(self) -> dict[str, Any]:
        s = self.server
        if s.mode_now() == "audio":
            return {"wanted": False}
        found = s._recorder_state()
        return {"wanted": True, "connected": sum(1 for c in found.get("cameras") or [] if c.get("connected"))}

    async def _handle_now(self, _request: web.Request) -> web.Response:
        return web.json_response(self.now(), headers={"Cache-Control": "no-store"})

    async def begun(self) -> dict[str, Any]:
        """After Start: waits until sound is being kept, or it is plain that none will be, and says which."""
        s, until = self.server, time.monotonic() + self.starts_in
        while time.monotonic() < until and s.reading():
            if self.recording()["on"] or (s.is_listening and self.trouble):
                break
            await asyncio.sleep(0.1)
        until = time.monotonic() + self.view_in
        while self.recording()["on"] and time.monotonic() < until and s.is_prompting and not self._in_view():
            await asyncio.sleep(0.1)
        now = self.now()
        cameras = now["cameras"]
        warn = [] if not cameras["wanted"] or cameras["connected"] else ["No camera is connected, so this is sound only"]
        if quiet := s.quiet_mic.says():
            warn.append(quiet)
        return {"sound": now["sound"], "sound_only": now["sound_only"], "script": now["script"], "problems": now["problems"], "warnings": warn, "doing": now["doing"]}

    # ------------------------------------------------------------- the microphone

    async def _sound(self, listen: float = 0.0) -> dict[str, Any]:
        s = self.server
        await s.sound_page.look()
        level, until = s.level(), time.monotonic() + listen
        while listen and time.monotonic() < until + (2.0 if level.get("state") == "Listening" else 0.0):     # it had just opened
            s._keep_mic_open()
            await asyncio.sleep(0.1)
            level = s.level()
            if level["missing"] or level.get("state") not in ("", "Listening") and time.monotonic() > until - listen / 2:
                break
        page = await s.sound_page.state()
        told = {"now": level["now"], "peak": level["peak"], "average": level["average"], "clipping": level["clipping"], "says": level.get("state", ""),
                "advice": level.get("say", ""), "open": level["open"], "heard": bool(level["open"] and (s.room.on or s.ear.met))}
        return {"microphone": page["mic"], "microphones": [{"id": m["index"], "name": m["name"], "chosen": m["on"]} for m in page["mics"]],
                "level": told, "locked": page["locked"], "problem": self.trouble if not level["open"] else "",
                "last_recording": s.quiet_mic.says() or "Nothing to say about its level"}

    async def _handle_sound(self, _request: web.Request) -> web.Response:
        return web.json_response(await self._sound(3.0), headers={"Cache-Control": "no-store"})

    async def _handle_sound_save(self, request: web.Request) -> web.Response:
        """Another microphone ({mic: its id}), its input level ({level: per cent}) or the prompter's own gain ({gain: decibels})."""
        data = await self._body(request)
        try:
            for name, do in (("mic", "mic"), ("level", "input"), ("gain", "gain")):
                if data.get(name) is not None:
                    await self.server.sound_page.do({"do": do, "to": data[name]})
        except Refused as e:
            return web.json_response({"error": str(e)}, status=409)
        await self.server.broadcast({"type": "sound_page", **await self.server.sound_page.state()})
        return web.json_response(await self._sound(3.0))

    # ---------------------------------------------------------- one recording

    async def _handle_recording(self, request: web.Request) -> web.Response:
        """A recording, line by line: ?words=1 also has what was said made out and set beside the script, ?sound=1 how it sounds."""
        stamp = request.match_info["stamp"]
        if self.server.line_check.read_recording(stamp) is None:
            return web.json_response({"error": "There's no recording with that id"}, status=404)
        if stamp == self.server.line_check.stamp and self.server.reading():
            return web.json_response({"error": "It's still being recorded. Stop first"}, status=409)
        try:
            check = await self.server._check_of(stamp)
        except RuntimeError as e:
            return web.json_response({"error": str(e)}, status=409)
        words: dict[str, list[Heard]] | None = None
        said: dict[str, Any] = {}
        if request.query.get("words"):
            words, why = await self.words(stamp, check)
            said = {"words_state": why or "ready"}
        out = await asyncio.to_thread(self.report, check, stamp, words, bool(request.query.get("sound")))
        return web.json_response({**out, **said}, headers={"Cache-Control": "no-store"})

    async def _handle_about(self, request: web.Request) -> web.Response:
        """
        What recordings are of, by the words said in them: {recordings: [stamps], scripts: [{key, filename, source}], listen}. Of each:
        its length, how many words, the first of them, and in `fits` how much of what was said each script has in it, 0 to 1.
        With listen, those nobody has made the words out of yet are begun on, one after another, and are there another time.
        """
        data = await self._body(request)
        stamps = [str(x) for x in data.get("recordings") or [] if isinstance(x, str)][:ABOUT_MOST]
        scripts: dict[str, set[tuple[str, ...]]] = {}
        for x in data.get("scripts") or []:
            text = self.server._load_sample_script(str(x.get("filename") or ""), str(x.get("source") or "saved")) if isinstance(x, dict) else None
            if text:
                scripts[str(x.get("key") or "")] = threes(text)
        out = {}
        for stamp in stamps:
            about = await asyncio.to_thread(self.server.line_check.read_recording, stamp)
            if about is None or stamp == self.server.line_check.stamp and self.server.reading():
                continue
            with contextlib.suppress(RuntimeError):
                out[stamp] = await self._about(stamp, await self.server._check_of(stamp), scripts, data.get("listen") is True)
        return web.json_response({"recordings": out}, headers={"Cache-Control": "no-store"})

    async def _about(self, stamp: str, check: LineCheck, scripts: dict[str, set[tuple[str, ...]]], listen: bool) -> dict[str, Any]:
        runs = self._runs(check)
        words = await asyncio.to_thread(self._kept, check.audio_dir / HEARD, runs) if check.audio_dir is not None and runs else None
        if words is not None:
            words = bestwords.best(check, words)
            said = " ".join(h.word for name in runs for h in words[name])
        else:       # what was noted while it was read, if that was on
            said = " ".join(str(line["best"].get("heard") or "") for line in check.lines() if line["best"])
        out: dict[str, Any] = {"seconds": round(sum(float(m.get("seconds") or 0) for m in check.masters), 1), "words": len(said.split())}
        if said.strip():
            mine = threes(said)
            first = said.split()
            out.update(begins=" ".join(first[:ABOUT_WORDS]) + ("…" if len(first) > ABOUT_WORDS else ""),
                       fits={key: round(len(mine & theirs) / max(1, len(mine)), 2) for key, theirs in scripts.items()} if len(mine) >= FEW else {})
        elif words is not None:
            out["note"] = "Nobody is heard speaking in it"
        elif not runs:
            out["note"] = "There is no sound kept of this recording"
        else:
            out["note"] = "Its words haven't been made out yet"
            if listen and not self.server.reading():
                out["note"] = "Its words are being made out now. Ask again in a minute"
                self._begin(stamp, check.audio_dir / HEARD, runs)       # type: ignore[operator]
        return out

    def report(self, check: LineCheck, stamp: str, words: dict[str, list[Heard]] | None, sound: bool) -> dict[str, Any]:
        about = check.read_recording(stamp) or {}
        runs, files = [], {}
        for m in check.masters:
            path = check.out_dir / str(m["file"])
            files[str(m["file"])] = path
            run = {"file": str(path), "there": path.is_file(), "seconds": m.get("seconds"), "started": m.get("started")}
            if path.is_file() and sound:
                with contextlib.suppress(OSError, ValueError):
                    run["sound"] = sound_of(path)
            if words is not None:
                run["words"] = [[h.word, round(h.start, 2), round(h.end, 2), round(h.conf, 2)] for h in words.get(str(m["file"]), [])]
            runs.append(run)
        wanted, lines, shown = set(check.redo_lines()), [], [x for x in check.sentences if not x.header and x.slots]
        where = correct.played(check)
        found = correct.goes(check, words) if words is not None else []
        read = {line["sentence"]: line for line in check.lines()}
        passed = {x.index for x in check.unread_lines(passed=True)}
        for n, sentence in enumerate(shown, start=1):
            line = read.get(sentence.index)
            best = line["best"] if line else None
            entry: dict[str, Any] = {"line": n, "script": sentence.text, "takes": len(line["takes"]) if line else 0,
                                     "read_again": sentence.index in wanted, "why": self.why(line, sentence.index in wanted)}
            if gone := line["out"] if line else sentence.index in passed:
                entry["left_out"] = True
            if line and len(whole := [t for t in line["takes"] if not t.get("falseStart")]) > 1:
                entry["reads"] = [{"take": t["take"], "seconds": t.get("duration"), "heard": t.get("heard") or "", "in_use": t is best} for t in whole]
            false = sum(1 for t in line["takes"] if t.get("falseStart")) if line else 0
            goes = (best or {}).get("restarts") or 0
            if false or goes:
                entry["false_starts"] = false + goes
            if best is not None:
                begins, ends = self._place(best, where)
                seconds = round(ends - begins, 3)
                run = files.get(str(best.get("master") or ""))
                entry.update(take=best["take"], seconds=seconds, file=str(run) if run else "", at=round(begins, 2), ends=round(ends, 2),
                             own_file=str(check.out_dir / best["audio"]) if best.get("audio") else "")
                if best.get("heard"):
                    entry["heard"] = best["heard"]
                if sound and run is not None and run.is_file():
                    with contextlib.suppress(OSError, ValueError):
                        entry["sound"] = {k: v for k, v in sound_of(run, begins, seconds).items() if k != "seconds"}
            free = bool(best and best.get("freestyle"))
            if free:
                entry["freestyle"] = True       # there was no script to get wrong, and saying a thing twice is how people talk
            elif words is not None and not gone:
                self._beside(check, sentence.index, best, words, entry, where)
                self._cut_wrong(entry, correct.faults(check, found, sentence.index, best, where), found, sentence.index)
                self._said_twice(entry, correct.said_twice(sentence, correct.said_in(best, words, where)) if best else [])
            if best is not None and best.get("madeGood"):
                entry["marked_good"] = True         # a person has settled it: what the recogniser made of it is no matter
                entry.pop("check", None)
            lines.append(entry)
        ending = check.ending()
        number = {sentence.index: n for n, sentence in enumerate(shown, start=1)}
        return {**({"ending": {"lines": [number[x] for x in ending["lines"] if x in number], "says": ending["says"]}} if ending else {}),
                "recording": stamp, "name": check.script_name if about.get("named") is None else about.get("name") or check.script_name,
                "sound_only": self.server.sound_only(stamp), "script": about.get("script"), "for": about.get("for"), "runs": runs, "lines": lines,
                "read_again": [x["line"] for x in lines if x["read_again"]], "seconds": round(sum(float(r["seconds"] or 0) for r in runs), 1)}

    @staticmethod
    def _place(take: dict[str, Any], where: dict[int, tuple[str, float, float]]) -> tuple[float, float]:
        """From when until when a take plays in the edit, in seconds into its run."""
        if take["id"] in where:
            return where[take["id"]][1:]
        begins = float(take.get("masterAt") or 0.0) + float(take.get("audioLead") or 0.0)
        return begins, begins + float(take.get("duration") or 0.0)

    @staticmethod
    def _cut_wrong(entry: dict[str, Any], wrong: dict[str, Any] | None, found: list[correct.Go], line: int) -> None:
        """What the words heard in the whole recording say of where this line was cut, and how often it was begun."""
        left = sum(1 for g in found if g.line == line and not g.whole)
        if left:
            entry["false_starts"] = max(left, entry.get("false_starts", 0))
        if wrong is None:
            return
        entry["cut_wrong"] = wrong
        if not wrong["kept"]:
            entry["read_again"], entry["why"] = False, ""
            entry["check"] = "It was read, but no take was kept of it. Correct it to fit the words, and it is in the edit"
        elif wrong["lost"]:
            entry["check"] = f"The take leaves out words that were said: {' '.join(wrong['lost'])}. Correct it to fit the words"
        else:
            entry["check"] = "It was begun again, and the take has the first go in it too. Correct it to fit the words"

    @staticmethod
    def _said_twice(entry: dict[str, Any], twice: list[dict[str, Any]]) -> None:
        """Words said again in the take the edit uses: which, and where the go to cut out begins and ends."""
        if twice:
            entry["said_twice"] = twice
            if "cut_wrong" not in entry:
                entry["check"] = " ".join(f"“{x['words']}” is said, and then begun again." for x in twice) + " Cut the first go out, or read the line again"

    @classmethod
    def _beside(cls, check: LineCheck, line: int, best: dict[str, Any] | None, words: dict[str, list[Heard]], entry: dict[str, Any],
                where: dict[int, tuple[str, float, float]]) -> None:
        """What was heard of a line, beside its script: where its take is, or where in the sound it fits far better."""
        name, found = str((best or {}).get("master") or ""), None
        if best is not None:
            begins, ends = cls._place(best, where)
            found = compare(check, line, correct.said_in(best, words, where) if best.get("cut")
                            else [h for h in words.get(name, []) if begins <= (h.start + h.end) / 2 <= ends])
        if found is None or not found["exact"]:
            # The prompter can be a line out about where a take lies. The sound itself says
            for other, said in words.items():
                there = compare(check, line, said)
                if there["right"] >= FITS and there["right"] > (found["right"] if found else 0.0) + 0.2:
                    found, name = there, other
        if found is None:
            return
        entry["heard"], entry["compared"] = found.pop("said"), found
        found["run_file"] = str(check.out_dir / name)
        if best is None:
            entry["check"] = "No take was kept of it, but it is in the sound"
        elif not found["exact"] and not entry["why"]:
            entry["check"] = "The words heard aren't all the script's. The recogniser makes mistakes too, so listen before reading it again"

    @staticmethod
    def why(line: dict[str, Any] | None, wanted: bool) -> str:
        """Why a line wants reading again, plainly, or ""."""
        if not wanted:
            return ""
        if line is None or not line["takes"]:
            return "It wasn't read, though lines after it were"
        if line["best"] is None:
            return "Marked no good" if any(t.get("rating") == "ng" for t in line["takes"]) else "It was begun and never finished"
        if line["redo"] and line["best"].get("unfinished"):
            return "It wasn't read to its end as it is written. What was said is in the edit until it is read again"
        if line["redo"]:
            return "Flagged to read again"
        return "The script has changed since it was read" if line["retake"] else "It wants another go"

    async def words(self, stamp: str, check: LineCheck) -> tuple[dict[str, list[Heard]] | None, str]:
        """
        What was said in each run of a recording, with how sure the recogniser is of each word. Made out once and kept. Where
        there is an accurate transcript, its words are the ones given (bestwords.py).
        It is given a while; if that isn't enough it goes on by itself, and is there the next time it is asked for.
        """
        if check.audio_dir is None or not check.masters:
            return None, "There is no sound kept of this recording"
        if self.server.reading():
            return None, "Somebody is reading: it is made out after that"
        kept, runs = check.audio_dir / HEARD, self._runs(check)
        have = await asyncio.to_thread(self._kept, kept, runs)
        if have is not None:
            return bestwords.best(check, have), ""
        try:
            await asyncio.wait_for(asyncio.shield(self._begin(stamp, kept, runs)), 30.0)
        except asyncio.TimeoutError:
            return None, "Still being made out. Ask again in a minute"
        except RuntimeError as e:
            return None, str(e)
        have = await asyncio.to_thread(self._kept, kept, runs)
        return have and bestwords.best(check, have), ""

    @staticmethod
    def _runs(check: LineCheck) -> dict[str, Path]:
        """The sound files of a recording that are there."""
        runs = {str(m["file"]): check.out_dir / str(m["file"]) for m in check.masters}
        return {name: path for name, path in runs.items() if path.is_file()}

    def _begin(self, stamp: str, kept: Path, runs: dict[str, Path]) -> asyncio.Task[Any]:
        """Has a recording's words made out, unless that is going on already."""
        task = self._listening.get(stamp)
        if task is None or task.done():
            task = self._listening[stamp] = asyncio.ensure_future(self._make_out(kept, runs))
            task.add_done_callback(lambda t: t.cancelled() or t.exception())        # whoever asked may have gone
        return task

    @staticmethod
    def _kept(kept: Path, runs: dict[str, Path]) -> dict[str, list[Heard]] | None:
        try:
            found = json.loads(kept.read_text(encoding="utf-8"))
            if set(found) != set(runs) or any(found[n]["size"] != p.stat().st_size for n, p in runs.items()):
                return None
            return {name: [Heard(str(w), float(a), float(b), float(c)) for w, a, b, c in x["words"]] for name, x in found.items()}
        except (OSError, ValueError, KeyError, TypeError):
            return None

    async def _make_out(self, kept: Path, runs: dict[str, Path]) -> None:
        async with self._ear:
            found = {name: {"size": path.stat().st_size, "words": await self.hear(path)} for name, path in runs.items()}
            await asyncio.to_thread(kept.write_text, json.dumps(found, ensure_ascii=False), "utf-8")

    @staticmethod
    async def hear(path: Path) -> list[list[Any]]:
        """hear.py, in a process of its own and out of the prompter's way (on a thread where that can't be)."""
        words: list[list[Any]] = []
        wrong = ["The words couldn't be made out"]

        def heard(said: dict[str, Any]) -> None:
            words.extend(said.get("words") or [])
            if said.get("error"):
                wrong[0] = f"The words couldn't be made out: {said['error']}"
            if said.get("done"):
                wrong[0] = ""

        from . import hear
        if one_program():
            await asyncio.to_thread(hear.within, path, heard)
            if wrong[0]:
                raise RuntimeError(wrong[0])
            return words
        await hear.apart([str(path)], heard)
        if wrong[0]:
            raise RuntimeError(wrong[0])
        return words

    # ------------------------------------------------------ how the script looks

    def look(self) -> dict[str, Any]:
        s = self.server
        return {**{name: s.settings.get(key) for name, (key, _) in LOOK.items()},
                "moves": "steady" if s.mover.steady else "voice", "words_a_minute": s.mover.speed}

    async def _handle_look(self, _request: web.Request) -> web.Response:
        return web.json_response(self.look(), headers={"Cache-Control": "no-store"})

    async def _handle_look_save(self, request: web.Request) -> web.Response:
        """Any of LOOK, `moves` (voice or steady) and `words_a_minute`. Kept, as from the settings."""
        data, new = await self._body(request), {}
        for name, value in data.items():
            if name in ("moves", "words_a_minute") or value is None:
                continue
            key, may = LOOK.get(name, ("", None))
            if isinstance(value, bool) if may is bool else isinstance(may, tuple) and isinstance(value, (int, float)) and not isinstance(value, bool) \
                    and may[0] <= value <= may[1]:
                new[key] = value
            else:
                return web.json_response({"error": f"{name.replace('_', ' ')}: " + (f"from {may[0]} to {may[1]}" if isinstance(may, tuple) else "that can't be set")}, status=400)
        s, wpm, moves = self.server, data.get("words_a_minute"), data.get("moves")
        if moves not in (None, "voice", "steady") or wpm is not None and (isinstance(wpm, bool) or not isinstance(wpm, (int, float))):
            return web.json_response({"error": "It moves by voice, or steady at so many words a minute"}, status=400)
        if new:
            await s._on_settings_message(None, {"settings": new})  # type: ignore[arg-type]
            await s._handle_save_config(request)
        if moves or wpm is not None:
            await s._on_mover_message(None, {"how": moves or "", "wpm": wpm})
        return web.json_response(self.look())

    # ------------------------------------------------------------------- every setting there is

    async def _handle_settings(self, _request: web.Request) -> web.Response:
        return web.json_response({"settings": allsettings.listed(self.server), "not_here": allsettings.NOT_HERE}, headers={"Cache-Control": "no-store"})

    async def _handle_settings_save(self, request: web.Request) -> web.Response:
        """{id, value}: one of them, as from the screen it is on."""
        data = await self._body(request)
        try:
            return web.json_response(await allsettings.change(self.server, str(data.get("id") or ""), data.get("value")))
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=409)

    # ------------------------------------------------------------------- what an AI wants a yes for

    def _waiting(self) -> list[dict[str, Any]]:
        """The questions that still stand. Studio says so when one is answered; if it was closed, they end by themselves."""
        now = time.time() * 1000
        self.asks = [a for a in self.asks if now - a["asked"] < ASK_FOR * 1000]
        return self.asks

    async def tell_asks(self, ws: Any = None) -> None:
        """The questions, to the screens that may let somebody in, as only they may answer (camera_access.py)."""
        access = self.server.camera_access
        anyone = not access.signins.needed()
        message = {"type": "studio_asks", "asks": self._waiting()}
        for screen, who in list(access.screens.items()) if ws is None else [(ws, access.screens.get(ws, ""))]:
            if who == "own" or access.device(who) or anyone and not getattr(screen, "away", False):
                with contextlib.suppress(ConnectionError, RuntimeError):
                    await screen.send_json(message)

    async def _handle_asks(self, request: web.Request) -> web.Response:
        """Studio, on this same computer, says what an AI waits for a yes to: {asks: [{id, by, what, note, asked}]}. It shows in the corner here too."""
        s = self.server
        if request.remote not in ("127.0.0.1", "::1") or request.url.host not in HERE or "Origin" in request.headers or (
                s.gate is not None and s.gate.is_public(request)):
            return web.json_response({"error": "Only Studio on this computer can do that"}, status=403)
        listed = (await self._body(request)).get("asks")
        self.asks = [{"id": str(a["id"])[:40], "by": str(a.get("by") or "An AI")[:60], "what": str(a.get("what") or "")[:200],
                      "note": str(a.get("note") or "")[:300], "asked": float(a.get("asked") or 0)}
                     for a in listed if isinstance(a, dict) and a.get("id")][:9] if isinstance(listed, list) else []
        await self.tell_asks()
        return web.json_response({})

    async def _handle_answer(self, request: web.Request) -> web.Response:
        """The person's yes or no, {id, yes}, passed on to Studio, which does the thing."""
        access = self.server.camera_access
        if not access.may_look(request):
            return web.json_response({"error": "This device can't do that"}, status=403)
        data = await self._body(request)
        id_ = str(data.get("id") or "")
        if not isinstance(data.get("yes"), bool) or not any(a["id"] == id_ for a in self._waiting()):
            return web.json_response({"error": "That isn't waiting any more"}, status=409)
        self.asks = [a for a in self.asks if a["id"] != id_]
        await self.tell_asks()
        _said, why = await suite.ask_studio(f"requests/{id_}", {"yes": data["yes"]})
        return web.json_response({"error": why} if why else {}, status=409 if why else 200)

    # ------------------------------------------------------------------- doing

    @staticmethod
    async def _body(request: web.Request) -> dict[str, Any]:
        try:
            data = await request.json()
        except ValueError:
            data = None
        return data if isinstance(data, dict) else {}

    async def _handle_do(self, request: web.Request) -> web.Response:
        """{"do": clear, bring_up, line, redo, use_take, correct, play, edit_script, put_script, copy_script, delete_script or restore_script, ...}: each a method below."""
        data = await self._body(request)
        act = {"clear": self.clear, "bring_up": self.bring_up, "line": self.to_line, "redo": self.redo, "use_take": self.use_take, "correct": self.correct, "play": self.play, "edit_script": self.edit_script, "put_script": self.put_script, "copy_script": self.copy_script, "delete_script": self.delete_script,
               "restore_script": self.restore_script, "delete_project": self.delete_project,
               "restore_project": self.restore_project}.get(str(data.get("do")))
        if act is None:
            return web.json_response({"error": "No such command"}, status=400)
        try:
            return web.json_response(await act(data))
        except Refused as e:
            return web.json_response({"error": str(e)}, status=409)

    def _free(self) -> None:
        if self.server.reading():
            raise Refused("Somebody is reading. Stop first")

    async def clear(self, _data: dict[str, Any]) -> dict[str, Any]:
        """Take the script off the prompter. Its file stays."""
        self._free()
        await self.server.close_script()
        return {"cleared": True}

    async def bring_up(self, _data: dict[str, Any]) -> dict[str, Any]:
        """Bring the script that is loaded up on every screen, to be seen before the read. Nothing records until Start."""
        self._free()
        if not self.server.script_text.strip():
            raise Refused("There's no script on the prompter")
        await self.server.broadcast({"type": "look_through"})
        until = time.monotonic() + 1.5      # for a screen to draw it and say so
        while time.monotonic() < until and not self._in_view():
            await asyncio.sleep(0.05)
        return self.now()

    async def _open(self, stamp: str) -> None:
        """The recording is the one in hand, with its script up."""
        s = self.server
        if stamp and (stamp != s.line_check.stamp or not s.line_check.results):
            if s.line_check.read_recording(stamp) is None:
                raise Refused("There's no recording with that id")
            await s._on_open_recording_message(None, {"stamp": stamp})

    def _lines(self, numbers: Any) -> list[int]:
        """Lines as people count them, by their places among the script's sentences."""
        shown = [x for x in self.server.line_check.sentences if not x.header and x.slots]
        numbers = numbers if isinstance(numbers, list) else [numbers]
        if not numbers or any(isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= len(shown) for n in numbers):
            raise Refused(f"The script has lines 1 to {len(shown)}" if shown else "There's no script on the prompter")
        return sorted({shown[n - 1].index for n in numbers})

    async def to_line(self, data: dict[str, Any]) -> dict[str, Any]:
        """Go to a line of the script on screen, in a read or before one: what is read next is another take of it."""
        s = self.server
        if s.free.on:
            raise Refused("Finish what is being recorded first")
        if s.redos is not None:
            line = self._lines(data.get("line"))[0]
            await s.redo_from(line)
            return {"line": data.get("line"), "says": s.line_check.sentences[line].text, "left": len(s.redos or []) - s.redo_at}
        await self._open(str(data.get("recording") or "")) if not s.is_prompting else None
        sentence = s.line_check.sentences[self._lines(data.get("line"))[0]]
        s._opened_by_hand = s._opened_by_hand or bool(data.get("recording"))
        await s._on_redo_message(None, {"wordIndex": sentence.first_raw})  # type: ignore[arg-type]
        return {"line": data.get("line"), "says": sentence.text}

    async def redo(self, data: dict[str, Any]) -> dict[str, Any]:
        """Read lines again, one after the other: those given, or every one that wants it. Each new take is the line's own."""
        self._free()
        s = self.server
        await self._open(str(data.get("recording") or ""))
        check = s.line_check
        if not check.results or check.stale:
            raise Refused("Open the recording whose lines are to be read again")
        lines = self._lines(data["lines"]) if data.get("lines") else check.redo_lines()
        if not lines:
            raise Refused("No line wants reading again")
        s._opened_by_hand = True        # these are takes of the recording in hand, whatever part is being filmed
        await s.start_redos(lines)
        return {"lines": len(lines), "first": check.sentences[lines[0]].text, **await self.begun()}

    async def use_take(self, data: dict[str, Any]) -> dict[str, Any]:
        """Which read of a line goes in the edit, in place of the prompter's own choice, until the line is read again."""
        self._free()
        s = self.server
        await self._open(str(data.get("recording") or ""))
        check = s.line_check
        if not check.results or check.stale:
            raise Refused("Open the recording the line is in")
        index = self._lines(data.get("line"))[0]
        takes = [r for r in check.results if r["sentence"] == index and not r.get("falseStart")]
        chosen = next((r for r in takes if r["take"] == data.get("take")), None)
        if chosen is None:
            there = ", ".join(str(r["take"]) for r in takes)
            raise Refused(f"That line has these reads: {there}" if there else "That line wasn't read")
        await s._on_use_take_message(None, {"id": chosen["id"]})
        return {"line": data.get("line"), "take": chosen["take"], "says": check.sentences[index].text}

    # ---- where the takes were cut

    async def correct(self, data: dict[str, Any]) -> dict[str, Any]:
        """
        Put takes right ({how}): "fit" to the words heard ({lines}, or all that were cut wrong), "times" ({line, start, end}, and
        {run} where there are several), "split" ({line, at, to: the line the rest belongs to}), "join" ({line, takes}), "cut" ({line, from,
        until}: what is said between them goes), "repeats" ({lines, or all}: the first go at words said twice goes), "flag" ({lines, again:
        false for good as it is, whatever is thought wrong with it}), "leave_out" or "put_back" ({lines}: whole lines out of the edit, or in it
        again), or "undo" ({undo: the code}). The recording and the takes there were are kept.
        """
        self._free()
        s, how = self.server, str(data.get("how") or "")
        await self._open(str(data.get("recording") or ""))
        check = s.line_check
        if not check.results or check.stale:
            raise Refused("Open the recording the line is in")
        await asyncio.to_thread(s.review_player.stop)
        act = {"fit": self._fit, "times": self._times, "split": self._split, "join": self._join, "flag": self._flag,
               "cut": self._cut, "repeats": self._repeats, "leave_out": self._leave_out, "put_back": self._put_back}.get(how)
        try:
            if how == "undo":
                correct.undo(check, str(data.get("undo") or ""))
                out: dict[str, Any] = {"undone": True}
            elif act is None:
                raise Refused("It can be fit, times, split, join, cut, repeats, leave_out, put_back, flag or undo")
            else:
                words, why = await self.words(check.stamp or "", check)
                change = correct.Correction(check, words)
                try:
                    if words is None and how in ("fit", "cut", "repeats"):
                        raise Refused(why)
                    changed = act(change, data)
                except (Refused, correct.Wrong):
                    change.back()
                    raise
                if not changed:
                    return {"recording": check.stamp, "changed": [], "says": "No words are said twice" if how == "repeats" else "Every take has the whole of its line already"}
                out = {"changed": self._changed(check, changed), "undo": change.keep()}
        except correct.Wrong as e:
            raise Refused(str(e)) from e
        await s.broadcast({"type": "line_check_state", **check.state()})
        out["edit_behind"] = await s.edit_behind()
        return {"recording": check.stamp, **out}

    def _changed(self, check: LineCheck, lines: list[int]) -> list[dict[str, Any]]:
        where, shown = correct.played(check), [x for x in check.sentences if not x.header and x.slots]
        out = []
        for line in check.lines():
            best = line["best"]
            if line["sentence"] in lines and best is not None:
                a, b = self._place(best, where)
                number = next((n for n, x in enumerate(shown, start=1) if x.index == line["sentence"]), 0)
                out.append({"line": number, "take": best["take"], "at": round(a, 2), "ends": round(b, 2), "heard": best.get("heard") or "",
                            "read_again": bool(line["redo"] or line["retake"]), **({"left_out": " ".join(str(best["words"][i][0]) for i in best["cut"])}
                                                                                   if best.get("cut") else {})})
        gone = {x["sentence"] for x in check.lines() if x["out"]} | {x.index for x in check.unread_lines(passed=True)}
        out += [{"line": n, "out_of_the_edit": True} for n, x in enumerate(shown, start=1) if x.index in lines and x.index in gone]
        return sorted(out, key=lambda x: x["line"])

    @staticmethod
    def _seconds(data: dict[str, Any], *names: str) -> list[float]:
        out = [data.get(n) for n in names]
        if any(isinstance(x, bool) or not isinstance(x, (int, float)) or x < 0 for x in out):
            raise Refused(f"Give {' and '.join(names)} in seconds into the full recording")
        return [float(x) for x in out if x is not None]

    def _take(self, line: int, number: Any = None) -> dict[str, Any]:
        """A take of a line: the one the edit uses, unless told which."""
        found = next((x for x in self.server.line_check.lines() if x["sentence"] == line), None)
        take = found and (found["best"] if number is None else next((t for t in found["takes"] if t["take"] == number), None))
        if not take:
            raise Refused("That line has no such read" if number is not None else "That line has no read to correct")
        return dict(take)

    def _fit(self, change: correct.Correction, data: dict[str, Any]) -> list[int]:
        check, where = change.check, correct.played(change.check)
        found, best = correct.goes(check, change.words), {x["sentence"]: x["best"] for x in check.lines() if not x["out"]}
        gone = {x["sentence"] for x in check.lines() if x["out"]} | {x.index for x in check.unread_lines(passed=True)}
        asked, done = self._lines(data["lines"]) if data.get("lines") else [], []
        for line in asked or [x.index for x in check.sentences if not x.header and x.slots]:
            if not asked and line in gone:
                continue            # it was taken out on purpose
            take = best.get(line)
            if not asked and take and take.get("freestyle"):
                continue            # it was made of the words that were said
            wrong = correct.faults(check, found, line, take, where)
            if wrong is None and asked:
                go = correct.last_whole(found, line, *((where[take["id"]][0], where[take["id"]][1:]) if take and take["id"] in where else ()))
                if go is None:
                    raise Refused("The line can't be found in what was heard. Give the times it is at instead")
                wrong = {"run": go.run, "at": go.cut[0], "ends": go.cut[1]}
            if wrong is not None:
                change.cut(check.sentences[line], wrong["run"], wrong["at"], wrong["ends"], by_hand=False)
                done.append(line)
        if not asked:               # and what was said, and is in no take the edit uses
            done += [line for line in change.keep_lost() if line not in done]
        return done

    def _times(self, change: correct.Correction, data: dict[str, Any]) -> list[int]:
        """Only one end need be given for a line that has a take. For one that has none, this makes its take."""
        line = self._lines(data.get("line"))[0]
        run, start, end = str(data.get("run") or ""), data.get("start"), data.get("end")
        if start is None or end is None or not run:
            has = next((x["best"] for x in change.check.lines() if x["sentence"] == line), None)
            if has is not None and (not run or change.run(run) == has.get("master")):
                its = correct.span_of(has)
                run, start, end = its[0], its[1] if start is None else start, its[2] if end is None else end
        a, b = self._seconds({"start": start, "end": end}, "start", "end")
        if b <= a:
            raise Refused("The end has to come after the start")
        change.cut(change.check.sentences[line], change.run(run), a, b)
        return [line]

    def _split(self, change: correct.Correction, data: dict[str, Any]) -> list[int]:
        line = self._lines(data.get("line"))[0]
        run, a, b = correct.span_of(self._take(line, data.get("take")))
        at = self._seconds(data, "at")[0]
        if not a < at < b:
            raise Refused(f"That read runs from {a:.2f} to {b:.2f} seconds: split it between those")
        shown = [x.index for x in change.check.sentences if not x.header and x.slots]
        after = shown[shown.index(line) + 1:][:1]
        to = self._lines(data["to"])[0] if data.get("to") else after[0] if after else None
        if to is None:
            raise Refused("Say which line the second part is")
        sentences = change.check.sentences
        if to == line:                      # two goes at one line: the second is used, the first is there to choose
            change.cut(sentences[line], run, a, at)
            change.cut(sentences[line], run, at, b)
            return [line]
        change.cut(sentences[line], run, a, at)
        change.cut(sentences[to], run, at, b)
        return [line, to]

    def _join(self, change: correct.Correction, data: dict[str, Any]) -> list[int]:
        line, numbers = self._lines(data.get("line"))[0], data.get("takes")
        if not isinstance(numbers, list) or len(numbers) < 2:
            raise Refused("Say which two reads of the line to join")
        spans = [correct.span_of(self._take(line, n)) for n in numbers]
        if len({x[0] for x in spans}) != 1:
            raise Refused("Those reads are in different runs of the recording, so they can't be one")
        change.cut(change.check.sentences[line], spans[0][0], min(x[1] for x in spans), max(x[2] for x in spans))
        return [line]

    def _flag(self, change: correct.Correction, data: dict[str, Any]) -> list[int]:
        """To be read again, or not after all."""
        check, lines, again = change.check, self._lines(data.get("lines") or data.get("line")), data.get("again") is not False
        wants = set(check.redo_lines())
        for line in lines:
            best = next((x["best"] for x in check.lines() if x["sentence"] == line), None)
            if not again:
                change.make_good(check.sentences[line])
                continue
            if best is None and line not in wants:
                raise Refused("That line hasn't been read yet")
            if best is None:
                continue
            best["redo"] = True
        return lines

    def _leave_out(self, change: correct.Correction, data: dict[str, Any], out: bool = True) -> list[int]:
        """Whole lines out of the edit."""
        lines = self._lines(data.get("lines") or data.get("line"))
        for line in lines:
            change.leave_out(change.check.sentences[line], out)
        return lines

    def _put_back(self, change: correct.Correction, data: dict[str, Any]) -> list[int]:
        return self._leave_out(change, data, out=False)

    def _cut(self, change: correct.Correction, data: dict[str, Any]) -> list[int]:
        """A stumble out of the middle of a take, or off its ends."""
        line = self._lines(data.get("line"))[0]
        a, b = self._seconds(data, "from", "until")
        if b <= a:
            raise Refused("It has to end after it begins")
        change.take_out(change.check.sentences[line], self._take(line), [(a, b)])
        return [line]

    def _repeats(self, change: correct.Correction, data: dict[str, Any]) -> list[int]:
        check, where, done = change.check, correct.played(change.check), []
        asked = self._lines(data["lines"]) if data.get("lines") else None
        for line in check.lines():
            if line["best"] is None or line["out"] or line["retired"] or line["sentence"] not in (asked or [line["sentence"]]):
                continue
            if asked is None and line["best"].get("freestyle"):
                continue
            sentence = check.sentences[line["sentence"]]
            twice = correct.said_twice(sentence, correct.said_in(line["best"], change.words, where))
            if twice:
                change.take_out(sentence, line["best"], [(x["at"], x["until"]) for x in twice])
                done.append(sentence.index)
        return done

    async def good(self, sentence: int, on: bool) -> str:
        """Good take, pressed on a page for a line that is to be read again, or taken back. Returns why it can't be, or ""."""
        s, check = self.server, self.server.line_check
        if s.reading():
            return "Stop first, then change the lines"
        if check.stale or not any(x.index == sentence and not x.header and x.slots for x in check.sentences):
            return "That line isn't in this recording"
        if not on:
            correct.not_good(check, sentence)
        else:
            has = next((x for x in check.lines() if x["sentence"] == sentence), None)
            words = None
            if has is None:
                words, why = await self.words(check.stamp or "", check)
                if words is None:
                    return why
            try:
                change = correct.Correction(check, words)
                change.make_good(check.sentences[sentence])
            except correct.Wrong as e:
                return str(e)
            check._save()
        await s.broadcast({"type": "line_check_state", **check.state()})
        await s.edit_behind()
        return ""

    # ---- hearing it back, on the prompter's own speakers

    async def play(self, data: dict[str, Any]) -> dict[str, Any]:
        """
        {what}: "read" (all of it with the reads in use, from {line} on if one is given, or from {at} seconds in), "where" (what is being
        played now, with how loud it is all the way along if {shape} is given; it changes nothing), "line" ({line}, and {take} for another than
        the one in use), "pause", "carry_on", "next" and "back" (a line), or "stop".
        """
        s, what = self.server, str(data.get("what") or "read")
        player = s.review_player
        if what == "where":
            now = self.playing()
            if data.get("shape") and player.pieces:
                now["shape"] = await asyncio.to_thread(player.shape)
            return now
        if what in ("pause", "stop"):
            await asyncio.to_thread(player.stop)
            if what == "stop":
                player.pieces = []
            await s.broadcast({"type": "review_player", **player.state()})
            return self.playing()
        self._free()
        if what in ("carry_on", "next", "back"):
            if not player.pieces:
                raise Refused("Nothing is being played")
            pieces, state = player.pieces, player.state()
            at = state["at"]
            if what != "carry_on":
                starts = [p["at"] for i, p in enumerate(pieces) if i == 0 or p["sentence"] != pieces[i - 1]["sentence"]]
                now = max([x for x in starts if x <= at + 0.001], default=0.0)
                later, sooner = [x for x in starts if x > now], [x for x in starts if x < now]
                if what == "next" and not later:
                    raise Refused("That was the last line")
                at = later[0] if what == "next" else sooner[-1] if sooner else 0.0
            await s.play_pieces(pieces, at)
            return await self._heard_playing()
        if what not in ("read", "line"):
            raise Refused("It can be read, line, where, pause, carry_on, next, back or stop")
        await self._open(str(data.get("recording") or ""))
        check = s.line_check
        if not check.results or check.stale:
            raise Refused("There's no recording open to play")
        line = self._lines(data["line"])[0] if data.get("line") is not None else None
        if what == "line" and line is None:
            raise Refused("Say which line")
        if what == "line" and data.get("take") is not None:
            pieces = await asyncio.to_thread(s._take_piece, self._take(line or 0, data["take"])["id"])
        else:
            pieces = await asyncio.to_thread(lambda: pieces_from(check.timeline(), check.audio_file))
        at = 0.0
        if line is not None and data.get("take") is None:
            its = [p for p in pieces if p["sentence"] == line]
            if not its:
                raise Refused("That line has no read to hear")
            at = its[0]["at"]
            if what == "line":
                pieces, at = [{**p, "at": round(p["at"] - at, 3)} for p in its], 0.0
        if what == "read" and line is None and isinstance(data.get("at"), int | float):
            at = max(0.0, float(data["at"]))
        if not await s.play_pieces(pieces, at):
            raise Refused("No sound was kept of it")
        return await self._heard_playing()

    async def _heard_playing(self) -> dict[str, Any]:
        await asyncio.sleep(0.3)            # long enough for a player that can't start to say so
        if self.server.review_player.problem:
            raise Refused(self.server.review_player.problem)
        return self.playing()

    def heard_on_page(self, data: dict[str, Any]) -> None:
        """A page says what is being played on it, a few times while it plays and as it stops."""
        self._page = {"on": data.get("on") is True, "id": data.get("id"), "at": data.get("at"), "recording": str(data.get("recording") or "")[:40],
                      "told": time.monotonic()}

    def playing(self) -> dict[str, Any]:
        """What is being played back, whoever pressed play: on these speakers, or on a page."""
        s = self.server
        state, check = s.review_player.state(), s.line_check
        page = self._page
        if not state["playing"] and page.get("on") and time.monotonic() - page["told"] < SHOWN_FOR:
            if page["recording"]:
                return {"playing": True, "on": "a page", "recording": page["recording"], "at": page["at"], "what": "the full recording"}
            record = next((r for r in check.results if r["id"] == page["id"]), None)
            return {"playing": True, "on": "a page", "recording": check.stamp, "at": page["at"], **self._line_of(record)}
        if not s.review_player.pieces:
            return {"playing": False}
        now = next((p for p in reversed(s.review_player.pieces) if p["at"] <= state["at"] + 0.001), None)
        record = next((r for r in check.results if now and r["id"] == now["id"]), None)
        return {"playing": state["playing"], **({} if state["playing"] else {"paused": state["at"] > 0}), "on": "the prompter's speakers",
                "recording": check.stamp, "at": state["at"], "of": state["total"], **self._line_of(record),
                **({"problem": state["problem"]} if state["problem"] else {})}

    def _line_of(self, record: dict[str, Any] | None) -> dict[str, Any]:
        if record is None:
            return {}
        shown = [x.index for x in self.server.line_check.sentences if not x.header and x.slots]
        return {"line": shown.index(record["sentence"]) + 1 if record["sentence"] in shown else 0, "take": record["take"], "says": record["text"]}

    # ---- scripts, never without a copy of how they were

    def _before(self) -> Path:
        return Path(self.server.saved_dir).parent / BEFORE

    def _keep(self, target: Path) -> str:
        """A copy of a script as it is now. Returns what to ask for to have it back."""
        folder = self._before()
        folder.mkdir(parents=True, exist_ok=True)
        stem, n = f"{datetime.now().strftime('%Y-%m-%d_%H-%M-%S')} {target.stem}", 1
        path = folder / f"{stem}.md"
        while path.exists():
            n += 1
            path = folder / f"{stem} ({n}).md"
        path.write_bytes(target.read_bytes())
        for old in sorted(folder.glob("*.md"))[:-BEFORE_KEPT]:
            old.unlink(missing_ok=True)
        return path.name

    def _mine(self, data: dict[str, Any]) -> Path:
        target = self.server._saved_file(data.get("filename")) if data.get("source", "saved") == "saved" else None
        if target is None:
            raise Refused("Only a script saved in PiPrompter can be changed or deleted. One from Google Drive is changed there")
        return target

    async def edit_script(self, data: dict[str, Any]) -> dict[str, Any]:
        """New words ({text}) or another name ({name}) for a saved script. On screen, it changes there too.

        With {edited} (seconds), new words keep the date they were last changed on the machine they were copied from."""
        s, target = self.server, self._mine(data)
        text, name = data.get("text"), str(data.get("name") or "").strip()
        was = s._saved_ref(target)
        loaded = (s._loaded_script_info() or {}) == was
        if not (isinstance(text, str) and text.strip()) and not name:
            raise Refused("Give the new words, or a new name")
        if isinstance(text, str) and len(text) > 200_000:
            raise Refused("That script is too long")
        if loaded:
            self._free()
        out: dict[str, Any] = {}
        try:
            if isinstance(text, str) and text.strip():
                out["before"] = await asyncio.to_thread(self._keep, target)
                if loaded:
                    await s._on_script_message(None, {"text": text})  # type: ignore[arg-type]
                else:
                    target.write_text(text, encoding="utf-8", newline="\n")
                    s.projects.edited(was)
                s.date_script(target, data.get("edited"))
            if name:
                await s._on_rename_script_message(None, {"filename": was["filename"], "name": name})
                there = target.with_name(f"{s.clean_name(name)}.md")
                target = target if target.is_file() else there if there.is_file() else self._newest(target.parent)
        except OSError as e:
            raise Refused("The script couldn't be saved") from e
        await s._scripts_changed()
        return {**s._saved_ref(target), "title": target.stem, **out}

    @staticmethod
    def _newest(folder: Path) -> Path:
        return max(folder.glob("*.md"), key=lambda p: p.stat().st_ctime)

    def _project(self, data: dict[str, Any]) -> str:
        """The project that is named, by its id here or in Studio. "" for none."""
        asked, projects = str(data.get("project") or ""), self.server.projects
        found = projects.get(asked) or projects.by_studio(asked)
        if asked and found is None:
            raise Refused("There's no project with that id")
        return found["id"] if found else ""

    def _listed(self, data: dict[str, Any]) -> dict[str, str]:
        """A script in the lists: {filename, source}."""
        ref = {"filename": str(data.get("filename") or ""), "source": str(data.get("source") or "saved")}
        if ref["source"] not in ("saved", "extras", "samples") or self.server._load_sample_script(**ref) is None:
            raise Refused("There's no script like that")
        return ref

    async def put_script(self, data: dict[str, Any]) -> dict[str, Any]:
        """A script into another project, or into none. Only its label changes: the file stays where it is. `was` is the project it was in."""
        s, ref, to = self.server, self._listed(data), self._project(data)
        was = s.projects.of_script(ref)
        if not s.projects.put_script(ref, to):
            raise Refused("That script can't be put in a project")
        await s._projects_changed()
        return {**ref, "project": to, "was": was}

    async def copy_script(self, data: dict[str, Any]) -> dict[str, Any]:
        """Another of a script, saved here: in the same project, or in the one given ("" for none)."""
        ref = self._listed(data)
        made = await self.server.copy_script(**ref, project=self._project(data) if "project" in data else None)
        if made is None:
            raise Refused("The script couldn't be copied")
        return {**made, "title": Path(made["filename"]).stem}

    async def delete_script(self, data: dict[str, Any]) -> dict[str, Any]:
        s, target = self.server, self._mine(data)
        was = s._saved_ref(target)
        project = s.projects.of_script(was)
        if (s._loaded_script_info() or {}) == was:
            self._free()
        try:
            before = await s.put_script_away(was["filename"])
        except BinRefused as e:
            raise Refused(str(e)) from e
        except OSError as e:
            raise Refused("The script couldn't be deleted") from e
        await s._scripts_changed()
        return {"deleted": was["filename"], "before": f"{before}.md", "project": project}

    async def delete_project(self, data: dict[str, Any]) -> dict[str, Any]:
        """A project that is only here into the bin, with its scripts and recordings (bin.py). `undo` is for restore_project."""
        s, pid = self.server, str(data.get("project") or "")
        self._free()
        if s.projects.get(pid) is None:
            raise Refused("There's no project with that id")
        try:
            went = await s.bin.delete_project(pid)
        except (BinRefused, OSError) as e:
            raise Refused(str(e) if isinstance(e, BinRefused) else "The project couldn't be deleted") from e
        await s._projects_changed()
        await s._jobs_changed()
        return {"deleted": went["name"], "scripts": went["scripts"], "recordings": went["recordings"], "undo": pid}

    async def restore_project(self, data: dict[str, Any]) -> dict[str, Any]:
        """The project {undo} from delete_project, with what was in it, but for what has been put in another project since."""
        s, pid = self.server, str(data.get("undo") or "")
        if pid in s.bin.data["projects"]:
            await s.bin.restore_project(pid)
            await s._projects_changed()
            await s._jobs_changed()
            return {"project": pid, "name": (s.projects.get(pid) or {}).get("name")}
        kept = self._before() / f"project_{pid}.json"           # deleted by a version from before the bin
        if not re.fullmatch(r"\w+", pid) or not kept.is_file():
            raise Refused("There's no deleted project with that id")
        if not s.projects.put_back(json.loads(kept.read_text(encoding="utf-8"))):
            raise Refused("That project is there already")
        await s._projects_changed()
        return {"project": pid, "name": (s.projects.get(pid) or {}).get("name")}

    async def restore_script(self, data: dict[str, Any]) -> dict[str, Any]:
        """
        A script as it was: {before} from edit_script or delete_script. Deleted, it is there again. Changed ({filename}), its
        old words are back in it, and the words they take the place of are kept in turn.
        """
        s, name = self.server, str(data.get("before") or "")
        if s.bin.script(name.removesuffix(".md")) and not data.get("filename"):
            try:
                ref = await s.bin.restore_script(name.removesuffix(".md"))
            except (BinRefused, OSError) as e:
                raise Refused(str(e) if isinstance(e, BinRefused) else "The script couldn't be put back") from e
            await s._scripts_changed()
            return {**ref, "title": Path(ref["filename"]).stem}
        kept = self._before() / name
        if not re.fullmatch(r"[^/\\]+\.md", name) or not kept.is_file():
            raise Refused("There's no copy with that name")
        text = kept.read_text(encoding="utf-8")
        if data.get("filename"):
            return await self.edit_script({"filename": data["filename"], "text": text})
        stem = re.sub(r" \(\d+\)$", "", kept.stem[20:]) or "Script"
        s.saved_dir.mkdir(parents=True, exist_ok=True)
        target = s._new_saved_file(stem)
        target.write_text(text, encoding="utf-8", newline="\n")
        s.projects.put_script(s._saved_ref(target), str(data.get("project") or ""))
        await s._scripts_changed()
        return {**s._saved_ref(target), "title": target.stem}
