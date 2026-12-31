"""
What happens to a recording after it is shot, on the prompter itself:
its sound is cleaned (clean), its footage is brought in (ingest), the
edit is made (conform), every camera and recorder is lined up for the
editor to cut by hand (sync, by AnySync), and the lot is sent somewhere
(deliver). One job
per recording, a stage for each, each done by a worker that is plugged
in here: this module only keeps the queue, saves it, and says when a
worker may run.

One stage runs at a time, and none while the prompter is running: the
voice tracking comes first. Only the copying has a turn of its own, beside
the others: a card is waited for by a person, and must not wait for an
edit. A recording's own edit, sync and upload never go beside its copying,
as they use the clips; its sound may be cleaned meanwhile. Jobs are kept in jobs.json, so a restart
picks up where it was. Each shoot's own folder has a list of how far the
work on it is, for the suite's other apps (jobslist.py).
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import json
import logging
import os
import re
import threading
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from . import jobslist, suite

logger = logging.getLogger(__name__)

STAGES = ("clean", "enhance", "ingest", "conform", "sync", "deliver")
# Stages the later ones neither wait for nor ask for: a recording is edited and sent whether or not
# its sound was cleaned. Such a stage is done only when it is asked for itself, or when it is in
# `Pipeline.wanted` and a later stage is asked for (it then goes first, as the stages go in order).
OPTIONAL = frozenset({"clean", "enhance"})
# The sync goes by itself after the edit, where AnySync is there to do it (`Pipeline.auto`). It is the other way
# into the same shoot: neither one's failure stops the other, and with either one done the shoot can be sent
BESIDE = "sync"
STATES = ("waiting", "running", "done", "failed", "skipped")
# What is being done, for a sentence of its own: "Its clips are being copied"
DOING = {"clean": "Its sound is being cleaned", "enhance": "Its sound is being made better", "ingest": "Its clips are being copied",
         "conform": "Its edit is being made", "sync": "It is being synced", "deliver": "It is being uploaded"}
CLEARED = "That session was cleared off the prompter: it is on Google Drive"     # nothing can be made of it here, nor should be (clearing.py)
LANES = ("copying", "rest")         # what goes side by side: footage coming in, and everything else
OVER = ("done", "skipped")          # a stage that the next one need not wait for

# A worker does one stage of one job. It is given the job and the queue
# (for progress and for waiting while the prompter runs), and returns a
# few words on what it did. Raising Skip says there was nothing to do.
Worker = Callable[[dict[str, Any], "Pipeline"], Awaitable[str | None]]


def in_words(e: Exception) -> str:
    """What went wrong, for the person. The system's own words ("[Errno 2] No such file…") say nothing to them: the log has those."""
    if not isinstance(e, OSError) or e.errno is None or not str(e).startswith("["):
        return str(e) or type(e).__name__
    if e.errno == errno.ENOSPC:
        return "There is no room left to work in"
    name = Path(os.fsdecode(e.filename)).name if isinstance(e.filename, (str, bytes)) else ""
    what = {errno.ENOENT: "couldn't be found", errno.EACCES: "couldn't be opened: it isn't allowed",
            errno.EPERM: "couldn't be opened: it isn't allowed"}.get(e.errno, "couldn't be read or written")
    return f"{name or 'Something it needs'} {what}"


def reworded(said: str) -> tuple[str, bool]:
    """
    A failure kept from before in_words, in its words, and whether it goes again by itself: on an iPad the edit was a program
    of its own, which iOS refuses. That is put right, and the failure would otherwise stay on the screen after the update.
    """
    raw = re.match(r"\[Errno (\d+)\] ([^:]*)(?:: '(.*)')?", said)
    if raw is None:
        return said, False
    number, what, name = int(raw[1]), raw[2], raw[3]
    return in_words(OSError(number, what, name) if name else OSError(number, what)), \
        suite.one_program() and number == errno.ENOENT and Path(name or "").parent.suffix == ".app"


class NotYet(Exception):
    """Raised by a worker that was asked for too soon: it goes by itself once what it waits for (`waits`) is in (Pipeline.come)."""

    def __init__(self, said: str, waits: list[str], until: float | None = None) -> None:
        super().__init__(said)
        self.waits = waits
        self.until = until          # and when it goes all the same, though they have not come (seconds since 1970)


class Skip(Exception):
    """Raised by a worker: nothing for this stage to do (the reason is the message)."""


def fresh() -> dict[str, Any]:
    return {"state": "waiting", "asked": False, "progress": None, "message": ""}


def low_priority() -> None:
    """For a worker's own process (as its preexec_fn): out of the prompter's way, on the processor and the disk."""
    with contextlib.suppress(OSError, AttributeError):
        os.nice(15)
    with contextlib.suppress(OSError, AttributeError, ValueError):
        # ionice: the idle class (3), by the syscall itself (no such call in the os module)
        import ctypes
        ctypes.CDLL(None, use_errno=True).syscall(
            {"aarch64": 30, "x86_64": 251, "armv7l": 314}[os.uname().machine], 1, 0, 3 << 13)


def idle_priority() -> None:
    """
    Lower still (as a preexec_fn), for the sound cleaning: the processor's
    idle class, so it only ever has time nothing else wants. the user asked
    (2026-12-21) that the Pi put everything else first.
    """
    low_priority()
    with contextlib.suppress(OSError, AttributeError):
        os.sched_setscheduler(0, os.SCHED_IDLE, os.sched_param(0))


async def in_background(work: Callable[[], Any]) -> Any:
    """
    Run a piece of heavy work in a thread of its own at low priority,
    out of the prompter's way, and wait for what it returns. (A thread
    of its own: once lowered, a thread's priority cannot be put back.)
    """
    loop = asyncio.get_running_loop()
    done: asyncio.Future[Any] = loop.create_future()

    def settle(result: Any, error: BaseException | None) -> None:
        if done.cancelled():
            return
        if error is not None:
            done.set_exception(error)
        else:
            done.set_result(result)

    def run() -> None:
        with contextlib.suppress(OSError, AttributeError):
            os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 15)
        try:
            result = work()
        except BaseException as e:      # handed to whoever is waiting
            loop.call_soon_threadsafe(settle, None, e)
        else:
            loop.call_soon_threadsafe(settle, result, None)
    threading.Thread(target=run, name="pipeline-work", daemon=True).start()
    return await done


class Pipeline:
    """
    Args:
        folder: where jobs.json is kept (with the recordings)
        changed: called (and awaited) with the state whenever it changes
        busy: True while the prompter is running: nothing heavy then
    """

    def __init__(self, folder: Path | str, changed: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
                 busy: Callable[[], bool] | None = None, clock: Callable[[], float] = time.time) -> None:
        self.file = Path(folder) / "jobs.json"
        self.changed = changed
        self.busy = busy or (lambda: False)
        self.clock = clock
        self.workers: dict[str, Worker] = {}
        self.wanted: set[str] = set()       # optional stages to do whenever a later one is asked for
        self.also: Callable[[str, str], bool] = lambda stamp, stage: False      # and those one recording wants, whatever the rest do
        self.auto: set[str] = set()     # stages that begin by themselves once the one before is done
        self.jobs: dict[str, dict[str, Any]] = {}
        self.held: Callable[[dict[str, Any]], bool] = lambda job: False     # a recording not to be begun on yet (the others go on)
        self.hidden: Callable[[str], bool] = lambda stamp: False           # one that is archived or deleted: its job is kept, and not shown or done
        self.absent: Callable[[str], bool] = lambda stage: False            # a stage whose worker lacks what it needs: not offered
        self.old: Callable[[dict[str, Any]], bool] = lambda job: False      # one from before work was set to go by itself: all of it waits for the person
        self.manual: set[str] = set()       # stages the person starts themselves: said to be waiting for them
        self.unmade = False         # whether clips are sent by themselves where neither an edit nor a sync could be made of them
        self.lists = jobslist.Lists(STAGES)
        self.beat = 20.0                # seconds between looks at whether a shoot's list is to be saved again
        self.poll = 0.5                 # seconds between looks at whether the prompter has stopped
        self._task: asyncio.Future[None] | None = None
        self._work: dict[str, asyncio.Future[str | None]] = {}  # the piece of work each lane is doing now
        self._working: dict[str, tuple[str, str]] = {}          # and the recording it is for, and the stage
        self._dropped: set[str] = set()                         # the lanes whose piece was called off
        self._wake = asyncio.Event()
        self._told = 0.0
        self.visiting = False           # a drive's own list, opened only to look at or clear: another prompter may write to it too
        self._was = self._on_disk()     # its list as it was last read or written here
        self._load()

    # ------------------------------------------------------------ the jobs

    def _on_disk(self) -> tuple[int, int] | None:
        try:
            info = self.file.stat()
        except OSError:
            return None
        return info.st_size, info.st_mtime_ns

    def stale(self) -> bool:
        """Whether the list on the disk is another's since: the drive was in another prompter, or is gone."""
        return self._on_disk() != self._was

    def _load(self) -> None:
        try:
            kept = json.loads(self.file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        for stamp, job in (kept.get("jobs") or {}).items() if isinstance(kept, dict) else ():
            if not isinstance(job, dict):
                continue
            stages = {}
            for name in STAGES:
                stage = {**fresh(), **{k: v for k, v in (job.get("stages", {}).get(name) or {}).items() if k in fresh()}}
                if stage["state"] not in STATES:
                    stage = fresh()
                if (job.get("stages", {}).get(name) or {}).get("by_itself") is True:
                    stage["by_itself"] = True               # nobody was there to ask: its worker takes the safe way
                was = job.get("stages", {}).get(name) or {}
                if stage["state"] == "waiting" and isinstance(was.get("waits"), list) and was["waits"]:
                    stage["waits"] = [str(w) for w in was["waits"]]
                    if isinstance(was.get("until"), (int, float)):
                        stage["until"] = was["until"]
                if stage["state"] == "running":
                    # It was cut off by a restart: it goes again, and carries on from what it had done
                    stage.update(state="waiting", asked=True, message="Carrying on after a restart")
                elif stage["state"] == "failed":
                    stage["message"], again = reworded(str(stage["message"]))
                    if again:
                        stage.update(state="waiting", asked=True, progress=None, message="Trying again after an update")
                stages[name] = stage
            if BESIDE not in (job.get("stages") or {}) and stages["conform"]["state"] in OVER:
                stages[BESIDE].update(state="skipped", message="Made before there was a sync")      # not all of them at once, after an update
            self.jobs[str(stamp)] = {"stamp": str(stamp), "name": str(job.get("name") or "Untitled"),
                                     "stages": stages, "link": str(job.get("link") or ""),
                                     "facts": job.get("facts") if isinstance(job.get("facts"), dict) else {},
                                     "notes": {k: [str(n) for n in v] for k, v in (job.get("notes") if isinstance(job.get("notes"), dict) else {}).items()
                                               if isinstance(v, list)}}

    def save(self, sure: bool = False) -> bool:
        """Keep the jobs on the disk. False if they couldn't be. `sure`: only once the drive itself has them, for what is about to be deleted."""
        if self.visiting and self.stale():
            logger.warning("%s was changed by another prompter: left as it is", self.file)
            return False
        kept = True
        try:
            self.file.parent.mkdir(parents=True, exist_ok=True)
            partial = self.file.with_suffix(".json.part")
            with open(partial, "w", encoding="utf-8") as f:
                f.write(json.dumps({"jobs": self.jobs}, indent=1))
                if sure:
                    f.flush()
                    os.fsync(f.fileno())
            partial.replace(self.file)
            if sure:
                with contextlib.suppress(OSError):          # the new name too; Windows has no way to ask
                    at = os.open(self.file.parent, os.O_RDONLY)
                    try:
                        os.fsync(at)
                    finally:
                        os.close(at)
            self._was = self._on_disk()
        except OSError as e:
            logger.error("Couldn't save the jobs: %s", e)
            kept = False
        for job in self.jobs.values():
            self._list(job)
        return kept

    def _list(self, job: dict[str, Any]) -> None:
        """Say in the shoot's own folder how far it is."""
        auto, manual = {n for n in self.auto if n in self.workers and not self.absent(n)}, self.manual
        if self.old(job):
            manual = {"ingest", "conform"} | ({"deliver"} & (self.auto | self.manual))
            auto -= manual
        self.lists.put(job, auto, manual=manual)

    def sync(self, recordings: list[dict[str, Any]]) -> bool:
        """A job for every recording there is, and none for one that has gone. True if anything changed."""
        stamps = {str(r["stamp"]): str(r.get("name") or "Untitled") for r in recordings}
        into = {str(r["stamp"]): str(r.get("into") or "") for r in recordings}
        part = {str(r["stamp"]): str(r.get("part") or "") for r in recordings}
        changed = {str(r["stamp"]): 0 if r.get("cleared") else r.get("updated") or 0 for r in recordings}       # clearing one isn't a change
        before = json.dumps(self.jobs, sort_keys=True)
        for stamp, name in stamps.items():
            job = self.jobs.setdefault(stamp, {"stamp": stamp, "name": name, "link": "", "facts": {}, "notes": {},
                                               "stages": {s: fresh() for s in STAGES}})
            sent = job["stages"].get("deliver") or fresh()
            if job["name"] != name and (job["link"] or sent["asked"] or sent["state"] != "waiting"):
                job["facts"].setdefault("sent_as", job["name"])     # renamed since: more of it goes to the folder it has in the Drive
            job["name"] = name
            # Its project's folder, until some of it is sent: then it stays with the folder it has ("under", deliver.py).
            # One sent before there were projects has none, and keeps its place too
            facts = job["facts"]
            if "into" not in facts and (job["link"] or sent["asked"] or sent["state"] != "waiting"):
                facts["under"] = ""
            facts["into"] = into.get(stamp, "")
            # Its part's folder in its project's (projectfolder.py), the same in the Drive. Kept once it is known:
            # the folder never moves
            if part.get(stamp):
                facts["part"] = part[stamp]
            # When it last changed, for one that was found whole in the Drive: a change since then isn't in there
            if facts.get("backed_up"):
                facts["changed"] = changed.get(stamp, 0)
        for stamp in [s for s in self.jobs if s not in stamps]:
            if not any(st["state"] == "running" for st in self.jobs[stamp]["stages"].values()):
                del self.jobs[stamp]
        if json.dumps(self.jobs, sort_keys=True) == before:
            return False
        self.save()
        return True

    def state(self) -> dict[str, Any]:
        """For the screens."""
        return {"jobs": [{**job, "start": bool(self.to_start(job)), "outcome": jobslist.outcome(job, STAGES), "told": jobslist.notes(job, STAGES)}
                         for job in sorted(self.jobs.values(), key=lambda j: j["stamp"], reverse=True) if not self.hidden(job["stamp"])],
                "stages": list(STAGES), "available": [s for s in STAGES if s in self.workers and not self.absent(s)],
                "paused": self.busy() and any(self._next(False))}

    def unfinished(self) -> set[str]:
        """Recordings with work asked for and not yet done: nothing of theirs is to be cleared away."""
        return {stamp for stamp, job in self.jobs.items()
                if any(st["state"] == "running" or (st["asked"] and st["state"] in ("waiting", "failed") and not self.hidden(stamp))
                       for st in job["stages"].values())}

    def at_work(self, stamp: str) -> bool:
        """
        Whether something is being done for a recording, or is about to be (a failure is neither). What is queued for one
        that is archived or deleted isn't: the queue passes it by until it is restored.
        """
        job = self.jobs.get(stamp) or {"stages": {}}
        return any(st["state"] == "running" or (st["asked"] and st["state"] == "waiting" and not self.hidden(stamp)) for st in job["stages"].values())

    def doing(self, stamp: str) -> str:
        """What is being done for a recording this moment, in words: "Its edit is being made (40% done)". "" for nothing, whatever is queued."""
        job = self.jobs.get(stamp) or {"stages": {}}
        name, stage = next(((n, st) for n, st in job["stages"].items() if st["state"] == "running"), ("", {}))
        done = round(100 * (stage.get("progress") or 0))
        return DOING.get(name, "It is being worked on") + (f" ({done}% done)" if done else "") if name else ""

    # ------------------------------------------------------- asking for work

    def to_start(self, job: dict[str, Any]) -> str:
        """
        With everything waiting for the person, or in a shoot from before it all went by itself: the stage that Start asks for, which brings all the others with it
        (the sync goes by itself after the edit). "" where there is nothing to start, or something is under way or failed.
        """
        if job["facts"].get("cleared"):
            return ""
        by_hand = {"ingest", "conform"} <= self.manual and "deliver" not in self.auto
        by_itself = "conform" in self.auto and not {"ingest", "deliver"} & self.manual
        if not by_hand and not (by_itself and self.old(job)):
            return ""
        found = job["stages"]
        if any(st["state"] in ("running", "failed") or (st["state"] == "waiting" and (st["asked"] or st.get("waits"))) for st in found.values()):
            return ""
        last = "deliver" if "deliver" in self.manual | self.auto else "conform"
        return last if (found.get(last) or fresh())["state"] == "waiting" else ""

    def ask(self, stamp: str, stage: str) -> str:
        """
        Queue a stage (again, if it failed or was done before), or "all" of
        them (Start). The stages before it that have not been done are queued
        too. Returns "" or why not.
        """
        job = self.jobs.get(stamp)
        if job is not None and job["facts"].get("cleared"):
            return CLEARED
        if job is not None and stage == "all":
            stage = self.to_start(job)
            if not stage:
                return "There is nothing to start"
        if job is None or stage not in STAGES:
            return "No such session"
        for name in STAGES:                 # a job from before a stage was added gets it
            job["stages"].setdefault(name, fresh())
        if stage not in self.workers:
            return "Nothing is set up to do that yet"
        if job["stages"][stage]["state"] == "running":
            return "Already at it"
        for name in STAGES[:STAGES.index(stage)]:
            earlier = job["stages"][name]
            if name in OPTIONAL:
                if (name in self.wanted or self.also(stamp, name)) and name in self.workers and earlier["state"] != "running":   # cheap when there is nothing new
                    earlier.update(state="waiting", asked=True, progress=None, message="")
                continue
            if name == BESIDE:
                if name in self.auto and name in self.workers and earlier["state"] not in (*OVER, "running"):
                    earlier.update(state="waiting", asked=True, progress=None, message="")
                continue
            if earlier["state"] not in OVER and earlier["state"] != "running" and not earlier.get("waits"):
                if name in self.workers:
                    earlier.update(state="waiting", asked=True, progress=None, message="")
                else:
                    earlier.update(state="skipped", asked=False, progress=None, message="Not set up")
        job["stages"][stage].update(state="waiting", asked=True, progress=None, message="")
        job["stages"][stage].pop("by_itself", None)
        self.save()
        self._wake.set()
        return ""

    async def drop(self, stamp: str) -> None:
        """
        Call off everything for a recording that is being thrown away:
        what is queued for it, and the piece being done now if it is its.
        """
        job = self.jobs.get(stamp)
        if job is None:
            return
        for st in job["stages"].values():
            st["asked"] = False
        for lane in [lane for lane, (its, _stage) in self._working.items() if its == stamp]:
            work = self._work.get(lane)
            if work is None or work.done():
                continue
            self._dropped.add(lane)
            work.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await work
            await asyncio.sleep(0)          # the runner notes that it stopped
        self.save()

    async def pause(self, stamp: str) -> None:
        """
        One that has just been archived or deleted (`hidden`): the piece being done now is stopped, and what was asked for
        stays asked for, so that a restored one carries on.
        """
        job = self.jobs.get(stamp)
        if job is None:
            return
        asked = [name for name, st in job["stages"].items() if st["asked"] or st["state"] == "running"]
        await self.drop(stamp)
        for name in asked:
            if job["stages"][name]["state"] in ("waiting", "failed"):
                job["stages"][name]["asked"] = True
        self.save()

    def wake(self) -> None:
        """Look for work now: what held it back is over."""
        self._wake.set()

    def register(self, stage: str, worker: Worker) -> None:
        assert stage in STAGES, stage
        self.workers[stage] = worker
        self._wake.set()

    def come(self, stamp: str) -> None:
        """Something a recording's work may have been waiting for is in: what had stopped for it (NotYet) goes again."""
        for stage in self.jobs[stamp]["stages"].values():
            stage.pop("until", None)
            if stage.pop("waits", None) and stage["state"] == "waiting":
                stage.update(asked=True, message="")
                self._wake.set()

    # ---------------------------------------------------------- for workers

    def report(self, job: dict[str, Any], stage: str, progress: float | None = None, message: str | None = None) -> None:
        """From a worker: how far along it is (0 to 1) and a few words. Told to the screens a few times a second at most."""
        entry = job["stages"][stage]
        if progress is not None:
            entry["progress"] = round(min(1.0, max(0.0, progress)), 3)
            # About how long is left, from how long it has taken to get this far
            spent = time.time() - entry.get("started", time.time())
            if entry["progress"] >= 0.03 and spent >= 3:
                entry["eta"] = round(spent * (1 - entry["progress"]) / entry["progress"])
        if message is not None:
            entry["message"] = message
        now = time.monotonic()
        if now - self._told >= 0.3:
            self._told = now
            self._tell()

    def note(self, job: dict[str, Any], stage: str, text: str) -> None:
        """From a worker: something the person should know of, though nothing stopped for it. Kept until the stage goes again."""
        told = job.setdefault("notes", {}).setdefault(stage, [])
        if text not in told:
            told.append(text)

    async def clear(self) -> None:
        """For a worker, between pieces of work: returns once the prompter is not running."""
        told = False
        while self.busy():
            if not told:
                told = True
                self._tell()
            await asyncio.sleep(self.poll)
        if told:
            self._tell()

    # ------------------------------------------------------------ the runner

    def _tell(self) -> None:
        if self.changed is not None:
            asyncio.ensure_future(self.changed(self.state()))

    def _next(self, runnable: bool = True, lane: str = "") -> tuple[dict[str, Any], str] | tuple[()]:
        """
        The next stage to run (of a lane's, or any): the oldest recording's first, and a stage only once those before it
        are over. What can't go beside the other lane's work on the same recording is passed by.
        """
        for stamp in sorted(self.jobs):
            job = self.jobs[stamp]
            if self.held(job) or job["facts"].get("cleared") or self.hidden(stamp):
                continue
            for name in STAGES:
                stage = job["stages"].setdefault(name, fresh())
                if stage["state"] == "waiting" and stage.get("until") and self.clock() >= stage["until"]:
                    stage.pop("until")
                    stage.pop("waits", None)
                    stage["asked"] = True           # long enough: it goes with what there is
                if stage["state"] == "waiting" and stage["asked"] and (name in self.workers or not runnable) and self._may(job, name) \
                        and (not lane or ((name == "ingest") == (lane == "copying") and self._beside(stamp, name))):
                    return job, name
                if name in OPTIONAL or stage["state"] in OVER or (name == BESIDE and stage["state"] != "running"):
                    continue
                if name == "conform" and stage["state"] == "failed":
                    continue                # the sync can still be made of its clips, and that sent (see _may)
                break
        return ()

    def _beside(self, stamp: str, name: str) -> bool:
        """Whether a stage can go beside what is being done for the same recording: not two that use its clips."""
        return name in OPTIONAL or all(its != stamp or stage in OPTIONAL for its, stage in self._working.values())

    def _may(self, job: dict[str, Any], name: str) -> bool:
        """Whether a stage has what it needs: there is something to send once the edit or the sync is made, or can't be."""
        return name != "deliver" or job["stages"]["conform"]["state"] in OVER or job["stages"][BESIDE]["state"] == "done" \
            or (self.unmade and self.only_clips(job))

    @staticmethod
    def only_clips(job: dict[str, Any]) -> bool:
        """Whether its clips are in, and with nobody there neither an edit nor a sync could be made of them."""
        edit, beside = job["stages"]["conform"], job["stages"][BESIDE]
        return job["stages"]["ingest"]["state"] == "done" and edit["state"] in ("failed", "skipped") and bool(edit.get("by_itself")) \
            and beside["state"] != "done"

    def _to_send(self, job: dict[str, Any]) -> bool:
        """Whether a shoot is sent by itself: not when an edit someone asked for has failed, as they are there to say what then."""
        edit, beside = job["stages"]["conform"], job["stages"][BESIDE]
        if self.unmade and self.only_clips(job):
            return True
        return "done" in (edit["state"], beside["state"]) and (edit["state"] != "failed" or bool(edit.get("by_itself")))

    def _follow(self, job: dict[str, Any], name: str) -> None:
        """What goes by itself after a stage: the next one, if it is to (`auto`). The sync is passed over where there is none."""
        ended = job["stages"][name]["state"]
        if ended != "done" and name not in ("conform", BESIDE):
            return
        for after in STAGES[STAGES.index(name) + 1:]:
            stage = job["stages"][after]
            if after != BESIDE and self.old(job):
                return
            if after in self.auto and after in self.workers and not stage.get("waits") and self._may(job, after) \
                    and (after != "deliver" or self._to_send(job)):
                stage.update(state="waiting", asked=True, progress=None, message="", by_itself=True)
                return
            if after != BESIDE:
                return

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.ensure_future(self._run())

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self.save()

    async def _run(self) -> None:
        await asyncio.gather(*(self._lane(lane) for lane in LANES), return_exceptions=True)     # stopped: until both have put things away

    async def _lane(self, lane: str) -> None:
        while True:
            found = self._next(lane=lane)
            if not found:
                self._wake.clear()
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(self._wake.wait(), 5.0)
                continue
            job, name = found
            await self.clear()
            stage = job["stages"][name]
            if stage["state"] != "waiting" or name not in self.workers or job["stamp"] not in self.jobs \
                    or not self._beside(job["stamp"], name):
                continue                    # it changed while the prompter ran
            self._working[lane] = job["stamp"], name
            stage.update(state="running", progress=None, message="", started=time.time())
            stage.pop("behind", None)       # made from the lines as they are now
            stage.pop("waits", None)
            stage.pop("until", None)
            job.setdefault("notes", {}).pop(name, None)
            self.save()
            self._tell()
            try:
                work = self._work[lane] = asyncio.ensure_future(self.workers[name](job, self))
                while not (await asyncio.wait({work}, timeout=self.beat))[0]:
                    self._list(job)         # still at it, whatever the worker says or doesn't
                said = await work
                stage.update(state="done", progress=1.0, message=said or "")
            except Skip as e:
                stage.update(state="skipped", progress=None, message=str(e))
            except NotYet as e:                                 # nothing is wrong: it goes by itself when what it waits for is in
                stage.update(state="waiting", progress=None, message=str(e), waits=e.waits, **({"until": e.until} if e.until else {}))
            except asyncio.CancelledError:
                stage.pop("started", None)
                stage.pop("eta", None)
                if lane in self._dropped:                       # only this piece was called off: the queue goes on
                    self._dropped.discard(lane)
                    self._leave(lane)
                    stage.update(state="waiting", asked=False, progress=None, message="")
                    self.save()
                    self._tell()
                    continue
                work.cancel()                                   # stopped with the prompter: so is the work
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await work
                self._leave(lane)
                stage.update(state="waiting", asked=True)       # and it goes again
                self.save()
                raise
            except Exception as e:                              # a worker's failure is the job's, not the queue's
                logger.exception("The %s stage failed for %s", name, job["stamp"])
                stage.update(state="failed", message=in_words(e))
            self._leave(lane)
            if stage["state"] != "waiting":
                self._follow(job, name)
            stage["asked"] = stage["state"] == "failed"
            stage.pop("started", None)
            stage.pop("eta", None)
            self.save()
            self._tell()

    def _leave(self, lane: str) -> None:
        """A lane is done with its recording, which the other may have passed by."""
        self._work.pop(lane, None)
        self._working.pop(lane, None)
        self._wake.set()
