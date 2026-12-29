"""
jobs.json in a shoot folder: how far the work on that shoot is, for the
suite's other apps to show (GORILLAGEAR Studio). The queue keeps its own
memory elsewhere (pipeline.py): this file is written, never read back.

Whoever reads it believes a step that says it is running only while the
file goes on being saved: so it is saved at least once a minute then,
and says which start of this app is doing the work.
"""

from __future__ import annotations

import json
import os
import secrets
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from . import suite
from .safefile import write_safely

NAME = "jobs.json"
VERSION = 1
APPS = {"sync": "anysync"}          # whose work a step is, where it is not this app's own
START = secrets.token_hex(3)        # this start of the app


PRESSED = ("ingest", "conform", "deliver")      # the steps a person can have wait for them, in order


def _never(found: dict[str, Any], name: str) -> bool:
    """Whether a step that waits won't be done as things are: what it needs has failed."""
    state = {n: (found.get(n) or {}).get("state") for n in ("ingest", "conform", "sync")}
    if state["ingest"] == "failed" and name in ("conform", "sync", "deliver"):
        return True
    if name != "deliver" or state["conform"] != "failed" or state["sync"] in ("done", "running"):
        return False
    return not (state["sync"] == "waiting" and found["sync"]["asked"]) and not (found[name]["asked"] and found["conform"].get("by_itself"))


def _held(found: dict[str, Any], manual: set[str]) -> str:
    """With nothing under way: the step that waits for the person to press it, or ""."""
    begun = [n for n, name in enumerate(PRESSED) if name in found and found[name]["state"] != "waiting"]
    name = next(iter(PRESSED[begun[-1] + 1 if begun else 0:]), "")
    if name not in manual or name not in found or _never(found, name):
        return ""
    return name if name != "deliver" or "done" in (found["conform"]["state"], (found.get("sync") or {}).get("state")) else ""


def steps(job: dict[str, Any], stages: tuple[str, ...], expected: set[str], manual: set[str] = frozenset()) -> list[dict[str, Any]]:  # type: ignore[assignment]
    """
    The steps asked for or done, and those that will follow by themselves (`expected`) while something is under way. One
    that won't be done because an earlier one failed is "skipped", so that nobody waits for it; one that waits for the
    person to press something (`manual`) is "held".
    """
    found = job["stages"]
    never = {name for name in stages if name in found and found[name]["state"] == "waiting" and _never(found, name)}
    going = [n for n, name in enumerate(stages) if name in found and name not in never and (found[name]["state"] == "running" or
             (found[name]["state"] == "waiting" and (found[name]["asked"] or found[name].get("waits"))))]
    held = "" if going else _held(found, manual)
    out = []
    for n, name in enumerate(stages):
        stage = found.get(name)
        if stage is None:
            continue
        if name in never:
            if stage["asked"] or name in expected:
                out.append({"step": name, "app": APPS.get(name, suite.APP), "state": "skipped"})
            continue
        if stage["state"] == "waiting" and not stage["asked"] and not stage.get("waits") and name != held \
                and not (name in expected and going and n > going[0]):
            continue
        out.append({"step": name, "app": APPS.get(name, suite.APP), "state": stage["state"], **({"held": True} if name == held else {}),
                    **({"progress": round(stage["progress"], 2)} if stage["state"] == "running" and stage.get("progress") is not None else {})})
    return out


def notes(job: dict[str, Any], stages: tuple[str, ...]) -> list[str]:
    """What the person should know of how it went, once each: what was left out, and why anything stopped."""
    out: list[str] = []
    for name in stages:
        stage = job["stages"].get(name) or {}
        out += [str(n) for n in (job.get("notes") or {}).get(name) or []]
        if stage.get("state") == "failed" and stage.get("message") and not any(stage["message"] in n for n in out) or stage.get("waits") and stage.get("message"):
            out.append(str(stage["message"]))
    return list(dict.fromkeys(out))


def outcome(job: dict[str, Any], stages: tuple[str, ...]) -> str:
    """How a shoot stands: "" (nothing was asked), working, ready, check (ready, with things to look at) or stopped."""
    listed = steps(job, stages, set())
    states = {s["state"] for s in listed}
    if not states:
        return ""
    if states & {"running", "waiting"}:
        return "working"
    return "stopped" if "failed" in states else "check" if notes(job, stages) else "ready"


class Lists:
    """Writes each shoot's jobs.json, on a thread of its own and one at a time: saving to a drive can take a while."""

    def __init__(self, stages: tuple[str, ...]) -> None:
        self.stages = stages
        self._last: dict[str, str] = {}
        self._at: dict[str, float] = {}
        self._thread = ThreadPoolExecutor(1, thread_name_prefix="jobs-list")

    def put(self, job: dict[str, Any], expected: set[str], beat: float = 30.0, manual: set[str] = frozenset()) -> None:  # type: ignore[assignment]
        """
        Save a job's list if it has changed, or if something is running
        and it was last saved `beat` seconds ago. A shoot nothing was
        asked of has none, and nor has one with no folder.
        """
        facts = job.get("facts") or {}
        root = str(facts.get("shoot") or facts.get("session") or "")
        listed = steps(job, self.stages, expected, manual)
        if not root or not listed:
            return
        # When every file of it was last found in the Drive, in milliseconds. 0 if never, or if it has changed since
        backed_up = facts.get("backed_up") or 0
        backed_up = round(backed_up * 1000) if backed_up > (facts.get("changed") or 0) else 0
        said = {"steps": listed, "notes": notes(job, self.stages), "backed_up": backed_up}
        plain = json.dumps({"steps": [{k: v for k, v in s.items() if k != "progress"} for s in listed], "notes": said["notes"], "backed_up": backed_up})
        running, now = any(s["state"] == "running" for s in listed), time.monotonic()
        first = root not in self._last
        if self._last.get(root) == plain and not (running and now - self._at.get(root, 0.0) >= beat):
            return
        self._last[root], self._at[root] = plain, now
        whole = {"format": "jobs", "version": VERSION, "machine": suite.machine(),
                 "run_by": {"app": suite.APP, "machine": suite.machine(), "pid": os.getpid(), "start": START},
                 "updated": round(time.time() * 1000), **said}
        self._thread.submit(self._write, Path(root), whole, first and not running)

    def _write(self, root: Path, whole: dict[str, Any], unless_same: bool) -> None:
        if not root.is_dir():
            return
        was = suite.read(root / NAME)
        if isinstance(was.get("version"), int) and was["version"] > VERSION:
            return                          # a newer version's: left alone
        if unless_same and (was.get("steps"), was.get("notes"), was.get("backed_up") or 0) == (whole["steps"], whole["notes"], whole["backed_up"]):
            return                          # as it was before this start: nothing has happened to it
        kept = {k: v for k, v in was.items() if k not in whole}
        try:
            write_safely(root / NAME, json.dumps({**whole, **kept}, indent=1, ensure_ascii=False))
        except OSError as e:
            print(f"[SHOOT] couldn't write {root.name}/{NAME}: {e}")

    def settled(self) -> None:
        """Wait until everything asked for so far is written."""
        self._thread.submit(lambda: None).result()

    def forget(self, root: str) -> None:
        self._last.pop(root, None)
