"""
"Test my cameras": every camera and the microphone recorded together for
ten seconds, stopped again, and what came of it said in plain rows (chosen on
2026-12-22).

It starts the cameras only when it is asked to, and always stops them: at the
end, when it is cancelled, when a read begins, and after a restart in the
middle. A camera that goes on recording is said loudly until it has stopped.

A test makes a real clip on each camera's card. Which clips are a test's is
worked out here (`Tests.is_test`), so that none is ever put with a recording
or in an edit. One sent over Wi-Fi is kept with the test until Delete is
pressed. Nothing on a card is ever touched.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import time
from collections.abc import Awaitable, Callable, Iterable
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np

from .conform import cameras as bodies
from .conform.live import is_model
from .multicam_link import TEST_SOURCE

logger = logging.getLogger(__name__)

SECONDS = 10.0          # how long the cameras record
REMEMBERED = 200        # tests remembered, for the clips they left on the cards
SHORTER, LONGER = 4.0, 6.0      # seconds a clip may be shorter or longer than the camera said it recorded
CLOSE = 20.0            # seconds: how near a clip's end must be to the test's, by a clock that is known
ZONE = 1800.0           # a camera's clock that is not known is most often out by whole time zones
ZONE_CLOSE = 30.0       # and then this near to them
ZONES = 26 * 3600.0
FRESH = 30 * 60.0       # a clip that arrives this soon after a test, and is as long, is the test's
CLOCK_RIGHT = 10.0      # seconds a camera's clock may be out and be called right
LOW_CARD = 30           # minutes left on a card that want looking at
GOOD, CHECK, WAIT, BAD = "good", "check", "wait", "bad"


def about_time(seconds: float) -> str:
    """A length of time as a person says it: "1 hour", "3 minutes", "20 seconds"."""
    seconds = abs(seconds)
    if seconds < 90:
        n, what = round(seconds), "second"
    elif seconds < 5400 and abs(seconds - 3600) > 90:
        n, what = round(seconds / 60), "minute"
    elif seconds < 36 * 3600:
        hours, minutes = divmod(round(seconds / 60), 60)
        if minutes in (0, 1):
            n, what = hours, "hour"
        elif minutes == 59:
            n, what = hours + 1, "hour"
        else:
            return f"{hours} h {minutes} min"
    else:
        n, what = round(seconds / 86400), "day"
    return f"{n} {what}{'' if n == 1 else 's'}"


def room(minutes: int | None) -> str:
    """Card time left: "6 h 6 min"."""
    if minutes is None:
        return ""
    return f"{minutes // 60} h {minutes % 60} min" if minutes >= 60 else f"{minutes} min"


def when(at: float, now: float | None = None) -> str:
    """When a test was: "today, 16:40", "yesterday, 09:05", "15 December"."""
    then, today = datetime.fromtimestamp(at), datetime.fromtimestamp(time.time() if now is None else now).date()
    days = (today - then.date()).days
    if days == 0:
        return f"today, {then:%H:%M}"
    return f"yesterday, {then:%H:%M}" if days == 1 else f"{then.day} {then:%B}"


def listed(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1] if names else ""


class Tests:
    """The tests made, and which clips are theirs. Kept in `<folder>/tests.json`; the clips and sound lie beside it."""

    def __init__(self, folder: Path) -> None:
        self.folder = Path(folder)
        self.file = self.folder / "tests.json"
        self.tests: list[dict[str, Any]] = []       # the newest last
        self.clocks: dict[str, float] = {}          # a camera's body -> how far ahead its clock was, by its last test clip
        self.busy = False                           # one is being made: whose clips are whose is not known yet
        self.version = 0                            # goes up whenever which clips are a test's may have changed
        self.runs: Callable[[], Iterable[tuple[float, float]]] = lambda: ()     # the recordings' own (rolled, stopped)
        try:
            kept = json.loads(self.file.read_text(encoding="utf-8"))
            self.tests = [t for t in kept.get("tests") or [] if isinstance(t, dict) and isinstance(t.get("cameras"), list)]
            self.clocks = {str(k): float(v) for k, v in (kept.get("clocks") or {}).items()}
        except (OSError, ValueError, AttributeError, TypeError):
            pass

    def save(self) -> None:
        self.version += 1
        self.tests = self.tests[-REMEMBERED:]
        self.folder.mkdir(parents=True, exist_ok=True)
        partial = self.file.with_suffix(".new")
        partial.write_text(json.dumps({"tests": self.tests, "clocks": self.clocks}, indent=1), encoding="utf-8")
        os.replace(partial, self.file)

    @property
    def last(self) -> dict[str, Any] | None:
        return self.tests[-1] if self.tests else None

    def place(self, test: dict[str, Any]) -> Path:
        return self.folder / str(test["id"])

    def files(self) -> list[Path]:
        """Every clip and sound the tests have left on the prompter."""
        return [p for t in self.tests for p in self.place(t).rglob("*") if p.is_file()] if self.tests else []

    def delete(self) -> int:
        """Remove what the tests left on the prompter. That they were made is remembered: their clips are still on the cards."""
        gone = 0
        for test in self.tests:
            if self.place(test).is_dir():
                gone += sum(1 for p in self.place(test).rglob("*") if p.is_file())
                shutil.rmtree(self.place(test), ignore_errors=True)
            test["deleted"] = True
        self.save()
        return gone

    # ------------------------------------------------------- whose clip is it

    def is_test(self, clip: Path, offset: float | None = None, arrived: bool = False) -> dict[str, Any] | None:
        """
        The test a clip is from, or None. It must be as long as that camera
        recorded, and end when it stopped: by the camera's clock where how far
        that is out is known (`offset`, or from its last test), else by one
        that is out by whole time zones and by no recording that would do as
        well. One just `arrived` over Wi-Fi straight after a test goes by its
        length alone, unless something was recorded since.
        """
        from .ingest import clip_seconds
        if not self.tests:
            return None
        seconds = clip_seconds(clip)
        if seconds is None or seconds > SECONDS + 20 + LONGER:
            return None
        try:
            ended = clip.stat().st_mtime
        except OSError:
            return None
        known = [o for o in (offset, self.clocks.get("/".join(bodies.body(clip)))) if o is not None]

        def long_enough(run: tuple[float, float]) -> bool:
            return -SHORTER <= seconds - (run[1] - run[0]) <= LONGER

        def zoned(stop: float) -> bool:
            out = ended - stop
            return abs(out) <= ZONES and abs(out - round(out / ZONE) * ZONE) <= ZONE_CLOSE
        fits = [(t, c) for t in reversed(self.tests) for c in t["cameras"]
                if c.get("rolled") and c.get("stopped") and long_enough((c["rolled"], c["stopped"]))]
        for test, camera in fits:
            if any(abs(ended - camera["stopped"] - o) <= CLOSE for o in known):
                return test
        if not fits:
            return None
        real = [run for run in self.runs() if long_enough(run)]
        if not known:
            for test, camera in fits:
                if zoned(camera["stopped"]) and not any(zoned(run[1]) for run in real):
                    return test
        if arrived:
            test, camera = fits[0]
            if test is self.last and 0 <= time.time() - camera["stopped"] <= FRESH and not any(run[1] >= test["at"] for run in self.runs()):
                return test
        return None

    def whose(self, test: dict[str, Any], clip: Path, account: str = "") -> dict[str, Any] | None:
        """Which of a test's cameras a clip is from: by the login it came with, by its model, or the only one it can be."""
        by = [c for c in test["cameras"] if account and c["id"] == account]
        model = bodies.body(clip)[0]
        by = by or [c for c in test["cameras"] if model and is_model(c["name"], model)]
        left = [c for c in test["cameras"] if c.get("rolled") and not c.get("clip")]
        return by[0] if len(by) == 1 else left[0] if not by and len(left) == 1 else None

    def take(self, test: dict[str, Any], files: list[Path], account: str = "") -> None:
        """Keep a test's clip that came over Wi-Fi (with its proxy and sidecar) with the test, out of the way of the recordings."""
        main, camera = files[0], self.whose(test, files[0], account)
        came, ended, body = time.time(), main.stat().st_mtime, "/".join(bodies.body(main))
        base = self.place(test) / bodies.folder_name(camera["name"] if camera else "Camera")
        for path in files:
            target, n = base / path.name, 2
            while target.exists() and not bodies.replaces(path, target):
                target, n = base / f"{path.stem} {n}{path.suffix}", n + 1
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(path), str(target))
            if path == main and camera is not None and not camera.get("clip"):       # its proxy may come after it
                camera["clip"] = {"file": str(target.relative_to(self.folder)), "came": came, "ended": ended}
        if camera is not None and body.strip("/") and camera.get("stopped"):
            self.clocks[body] = ended - camera["stopped"]
        test.pop("deleted", None)
        self.save()


# ----------------------------------------------------------------- the sound

def lines_up(clip: Path, mic: Path, start: float, length: float) -> str:
    """
    Whether a camera heard what the microphone did: "yes", "no", or why it
    can't be told. `start` and `length`: the stretch of the microphone's
    sound, in seconds, that was recorded while the camera was rolling.
    """
    from .conform.media import RATE, clip_audio, probe, wav_audio
    from .conform.sync import SURE, find
    try:
        about = probe(clip)
        if about.channels <= 0:
            return "silent"
        heard, said = clip_audio(about), wav_audio(mic, max(0.0, start), length)
    except Exception as e:  # noqa: BLE001 - a clip of a kind that can't be read: said, never a failure
        logger.info("The sound of %s could not be read: %s", clip.name, e)
        return "unread"
    want = min(len(said), int(5 * RATE))
    if want < 2 * RATE:
        return "short"
    # The loudest five seconds: where there is most to go by
    energy = np.concatenate(([0.0], np.cumsum(said.astype(np.float64) ** 2)))
    at = int(np.argmax(energy[want:] - energy[:-want]))
    piece = said[at:at + want]
    if float(np.sqrt(np.mean(piece.astype(np.float64) ** 2))) < 30:       # -60 dB: nobody spoke
        return "quiet"
    found = find(piece, heard)
    return "yes" if found is not None and found.strength >= SURE else "no"


# ------------------------------------------------------------------ the test

class CameraTest:
    """
    One test at a time. `phase`: idle, starting, recording, stopping, done.
    It is also what the main loop records the microphone into meanwhile
    (`want_path`, `started`, `ended`, `abandon` and `lost`, as SoundCheck has).
    """

    def __init__(self, tests: Tests, recorder: Callable[[], Any], changed: Callable[[], Awaitable[None]],
                 warn: Callable[[str], Awaitable[None]] | None = None) -> None:
        self.tests, self.recorder, self.changed, self.warn = tests, recorder, changed, warn
        self.phase = "idle"
        self.until = 0.0
        self.problem = ""
        self.seconds, self.settle = SECONDS, 2.0
        self.sends: Callable[[dict[str, Any]], bool] = lambda camera: False     # does this camera send its clips over Wi-Fi
        self._path: Path | None = None
        self._tape: Any = None
        self._mic_from = 0.0
        self._task: asyncio.Task[None] | None = None
        self._sound: asyncio.Task[None] | None = None
        self._end = asyncio.Event()
        self._hurry = False             # a read waits for the cameras

    # ------------------------------------------------------------ the mic

    def want_path(self) -> Path | None:
        return self._path

    def started(self, tape: Any) -> None:
        self._tape, self._mic_from = tape, time.time()

    def ended(self, tape: Any) -> None:
        if tape is self._tape:
            self._tape = None

    def abandon(self) -> None:
        """A read began: it has the microphone now."""
        self._path = self._tape = None
        self._end.set()

    async def lost(self) -> None:
        self._path = self._tape = None
        if self.busy() and self.tests.last:
            self.tests.last["mic"] = "lost"

    # ------------------------------------------------------------ the run

    def busy(self) -> bool:
        return self.phase in ("starting", "recording", "stopping")

    async def begin(self, mic: bool) -> None:
        """Start one (that it may is seen to by the page: camerapage.py)."""
        now, cams = time.time(), [c for c in self.recorder().cameras if c["connected"] and c.get("enabled", True)]
        ident = datetime.fromtimestamp(now).strftime("%Y-%m-%d %H%M%S")
        while any(t["id"] == ident for t in self.tests.tests):
            ident += "+"                # the clock was put back
        test = {"id": ident, "at": now, "seconds": self.seconds, "running": True, "mic": "" if mic else "none",
                "cameras": [{"id": c["id"], "name": c["name"], "sends": self.sends(c), "card": c.get("cardMinutes")} for c in cams]}
        self.tests.tests.append(test)
        self.tests.busy, self._hurry = True, False
        self.tests.save()               # before anything rolls: after a restart it is known that they are to be stopped
        self.phase, self.problem = "starting", ""
        self._end.clear()
        if mic:
            self.tests.place(test).mkdir(parents=True, exist_ok=True)
            self._path = self.tests.place(test) / "microphone.wav"
        self._task = asyncio.create_task(self._run(test))
        await self.changed()

    async def finish(self, hurry: bool = False) -> None:
        """End it now, and come back once the cameras have stopped: Stop was pressed, or (`hurry`) a read begins."""
        self._hurry = self._hurry or hurry
        self._end.set()
        if self._task is not None and not self._task.done() and self._task is not asyncio.current_task():
            await asyncio.wait([self._task])

    async def _run(self, test: dict[str, Any]) -> None:
        rec = self.recorder()
        try:
            for _ in range(20):         # the microphone first, so that it covers the whole of each clip
                if self._path is None or self._tape is not None or self._end.is_set():
                    break
                await asyncio.sleep(0.05)
            if not self._end.is_set():
                seen: dict[str, float] = {}
                await rec.test(True, seen)
                for c in test["cameras"]:
                    c["rolled"], c["error"] = seen.get(c["id"]), rec.errors.get(c["id"], "")
                self.phase, self.until = "recording", time.monotonic() + self.seconds
                await self.changed()
                if seen:
                    try:
                        await asyncio.wait_for(self._end.wait(), self.seconds)
                        test["cut"] = True
                    except asyncio.TimeoutError:
                        pass
        except Exception as e:  # noqa: BLE001 - whatever went wrong, the cameras are stopped
            logger.exception("The camera test failed")
            self.problem = f"The test went wrong: {str(e)[:120]}"
        finally:
            self.phase = "stopping"
            self._path = None
            stopping = asyncio.ensure_future(self._stop(test, rec))
            try:
                await asyncio.shield(stopping)
            except asyncio.CancelledError:
                await stopping          # even when the program is closing
                raise
            finally:
                self.phase, self.tests.busy = "done", False
        await self.changed()

    async def _stop(self, test: dict[str, Any], rec: Any) -> None:
        """Stop them, and look again: a camera slow to start may begin after it was told to stop."""
        await self.changed()
        seen: dict[str, float] = {}
        for go in range(3):
            try:
                await rec.test(False, seen)
            except Exception as e:  # noqa: BLE001 - tried again
                logger.warning("Couldn't stop the cameras: %s", e)
            if not self._hurry:             # a read stops them itself at its end
                await asyncio.sleep(self.settle if go == 0 else self.settle / 2)
            ids = {c["id"] for c in test["cameras"]}
            going = [c["id"] for c in rec.cameras if c["id"] in ids and c.get("recording")]
            if not going:
                break
        if test.get("mic") == "" and self._mic_from:
            test["mic_from"] = self._mic_from
        still = {c["id"]: c for c in rec.cameras}
        for c in test["cameras"]:
            c["stopped"] = seen.get(c["id"])
            there = still.get(c["id"], {})
            c["lost"] = bool(c.get("rolled")) and not there.get("connected")       # nobody can say what it is doing
            c["going"] = bool(there.get("recording")) and not c["lost"]
        test["running"] = any(c["going"] or c["lost"] for c in test["cameras"])
        test["ended"] = time.time()
        self.tests.save()
        await self.say_if_going(test)

    async def say_if_going(self, test: dict[str, Any]) -> None:
        names = [c["name"] for c in test["cameras"] if c.get("going")]
        if names and self.warn is not None:
            await self.warn(f"{listed(names)} {'is' if len(names) == 1 else 'are'} still recording after the test. Stop {'it' if len(names) == 1 else 'them'} on the camera")
        lost = [c["name"] for c in test["cameras"] if c.get("lost")]
        if lost and self.warn is not None:
            await self.warn(f"{listed(lost)} dropped off during the test and may still be recording. Look at the camera")

    async def stop_again(self) -> None:
        """Pressed when a camera did not stop."""
        test = self.tests.last
        if test is not None and not self.busy():
            await self._stop(test, self.recorder())
            await self.changed()

    async def after_restart(self) -> None:
        """The program stopped in the middle of a test: stop the cameras now, if they are still recording for it."""
        test = self.tests.last
        if test is None or not test.get("running"):
            return
        for _ in range(120):
            rec = self.recorder()
            if getattr(rec, "live", False) and rec.up:
                break
            await asyncio.sleep(0.5)
        else:
            return
        if self.busy():
            return
        take = getattr(rec, "take", None) or {}
        source = (take.get("started") or {}).get("source") or take.get("source")
        if source == TEST_SOURCE:
            await self._stop(test, rec)
            self.problem = "The prompter restarted in the middle of the test"
        else:
            test["running"] = False         # nothing is recording for it: somebody stopped them
            self.tests.save()
        self.phase = "done"
        await self.changed()

    def saw(self) -> bool:
        """The cameras as they are now: one that would not stop has stopped since. True if anything changed."""
        test = self.tests.last
        if self.busy() or test is None or not any(c.get("going") for c in test["cameras"]):
            return False
        now = {c["id"]: c for c in self.recorder().cameras}
        gone = [c for c in test["cameras"] if c.get("going") and now.get(c["id"], {}).get("connected") and now[c["id"]].get("recording") is False]
        for c in gone:
            c.update(going=False, stopped=time.time())
        if gone:
            test["running"] = any(c.get("going") for c in test["cameras"])
            self.tests.save()
        return bool(gone)

    # ------------------------------------------------------------ the sound

    def listen(self) -> None:
        """Compare the sound of the clips that are here with the microphone's, once each."""
        test = self.tests.last
        if test is None or self.busy() or (self._sound is not None and not self._sound.done()):
            return
        due = [c for c in test["cameras"] if c.get("clip") and "sound" not in c]
        if due:
            self._sound = asyncio.create_task(self._listen(test, due))

    async def _listen(self, test: dict[str, Any], due: list[dict[str, Any]]) -> None:
        mic = self.tests.place(test) / "microphone.wav"
        for c in due:
            if test.get("mic") or not mic.is_file() or not test.get("mic_from"):
                c["sound"] = "nomic"
                continue
            start = c["rolled"] + 1.5 - test["mic_from"]
            c["sound"] = await asyncio.to_thread(lines_up, self.tests.folder / c["clip"]["file"], mic, start, c["stopped"] - c["rolled"] - 2.0)
        self.tests.save()
        await self.changed()

    # ------------------------------------------------------------ in words

    def rows(self, now: float | None = None, synced: bool = True) -> list[dict[str, str]]:
        """What came of the last test: {name, say, state}."""
        test = self.tests.last
        if test is None or self.busy():
            return []
        out = []
        for c in test["cameras"]:
            name = c["name"]
            if c.get("going"):
                out.append({"name": f"{name} is still recording", "say": "It did not stop. Press Stop the cameras, or stop it on the camera", "state": BAD})
            elif not c.get("rolled"):
                why = c.get("error") or "It never said that it was recording"
                out.append({"name": f"{name} did not record", "say": why[:1].upper() + why[1:], "state": BAD})
            elif c.get("lost"):
                out.append({"name": f"{name} recorded, then dropped off", "say": "It may still be recording. Look at the camera", "state": BAD})
            elif c.get("clip"):
                took = max(1, round(c["clip"]["came"] - c["stopped"]))
                out.append({"name": f"{name} recorded and stopped", "say": f"Clip arrived over Wi-Fi in {about_time(took)}", "state": GOOD})
            elif c.get("sends") and not test.get("deleted"):
                out.append({"name": f"{name} recorded and stopped", "say": "Its clip is still on its way over Wi-Fi. It stays on the card too", "state": WAIT})
            else:
                out.append({"name": f"{name} recorded and stopped", "say": "Its clip stays on the card", "state": GOOD})
        ran = [c for c in test["cameras"] if c.get("rolled")]
        if ran:
            out.append(self._sound_row(test, ran))
            out += self._clock_rows(ran, synced)
        if test["cameras"]:
            out.append(self._room_row(test["cameras"]))
        return out

    @staticmethod
    def _sound_row(test: dict[str, Any], ran: list[dict[str, Any]]) -> dict[str, str]:
        here = [c for c in ran if c.get("clip")]
        if test.get("mic"):
            return {"name": "Sound not checked", "say": "The microphone dropped out" if test["mic"] == "lost" else "No microphone is plugged in", "state": CHECK}
        if not here:
            if any(c.get("sends") for c in ran) and not test.get("deleted"):
                return {"name": "Sound", "say": "Checked when a clip arrives", "state": WAIT}
            return {"name": "Sound not checked", "say": "It needs a clip sent over Wi-Fi to compare", "state": CHECK}
        if any("sound" not in c for c in here):
            return {"name": "Sound", "say": "Comparing it with your microphone", "state": WAIT}
        yes = [c["name"] for c in here if c["sound"] == "yes"]
        bad = next((c for c in here if c["sound"] != "yes"), None)
        if bad is None:
            return {"name": "Sound lines up", "say": f"{listed(yes)} {'matches' if len(yes) == 1 else 'match'} your microphone", "state": GOOD}
        say = {"quiet": "It was too quiet to tell. Say something while it records", "silent": f"The {bad['name']}'s clip has no sound",
               "unread": f"The {bad['name']}'s sound can't be read here", "short": "The test was too short to tell"}.get(
            bad["sound"], f"The {bad['name']} and your microphone don't match. Talk while it records, then test again")
        return {"name": "Sound not checked" if bad["sound"] != "no" else "Sound does not line up", "say": say, "state": CHECK}

    @staticmethod
    def _clock_rows(ran: list[dict[str, Any]], synced: bool) -> list[dict[str, str]]:
        out = []
        for c in (c for c in ran if c.get("clip") and c.get("stopped")):
            ahead = c["clip"]["ended"] - c["stopped"]
            if abs(ahead) <= CLOCK_RIGHT:
                out.append({"name": f"{c['name']} clock", "say": "Right", "state": GOOD})
            elif not synced:
                out.append({"name": f"{c['name']} clock", "state": CHECK, "say":
                            f"{about_time(ahead)} apart from the prompter's, which has had no internet to set it by"})
            else:
                out.append({"name": f"{c['name']} clock", "say": f"{about_time(ahead)} {'fast' if ahead > 0 else 'slow'}. Set it on the camera", "state": CHECK})
        return out

    @staticmethod
    def _room_row(cams: list[dict[str, Any]]) -> dict[str, str]:
        known = [c for c in cams if c.get("card") is not None]
        rest = [c["name"] for c in cams if c.get("card") is None]
        said = [f"{c['name']} has {room(c['card'])}" for c in known]
        say = ". ".join(filter(None, [", ".join(said), f"{listed(rest)}: not reported, so look at the camera" if rest else ""]))
        return {"name": "Room on the cards", "say": say, "state": CHECK if rest or any(c["card"] < LOW_CARD for c in known) else GOOD}

    def summary(self) -> str:
        """The page's own line under its name."""
        test = self.tests.last
        if self.phase == "starting":
            return "Starting your cameras"
        if self.phase == "recording":
            return "Recording. Say something, so the sound can be compared"
        if self.phase == "stopping":
            return "Stopping your cameras"
        if test is None:
            return "Records 10 seconds on each camera, and checks that all of it works."
        ran, all_of = [c for c in test["cameras"] if c.get("rolled")], len(test["cameras"])
        mic = "" if test.get("mic") else ", with your microphone"
        if self.problem:
            return self.problem
        if test.get("cut"):
            return f"Stopped early, {when(test['at'])}."
        if not ran:
            return "No camera recorded."
        who = {1: ran[0]["name"] if all_of == 1 else f"Only {ran[0]['name']}", 2: "Both"}.get(len(ran), f"All {len(ran)}") if len(ran) == all_of or len(ran) == 1 \
            else f"{len(ran)} of {all_of}"
        return f"{who} recorded for {round(test['seconds'])} seconds{mic}."

    def state(self, synced: bool = True) -> dict[str, Any]:
        test = self.tests.last
        return {"phase": self.phase if self.busy() else "done" if test else "idle", "busy": self.busy(), "say": self.summary(),
                "left": round(max(0.0, self.until - time.monotonic()), 1) if self.phase == "recording" else 0.0,
                "seconds": round(self.seconds), "rows": self.rows(synced=synced), "files": len(self.tests.files()),
                "going": [c["name"] for c in test["cameras"] if c.get("going")] if test and not self.busy() else [],
                "last": when(test["at"]) if test else ""}
