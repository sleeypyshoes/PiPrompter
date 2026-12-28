"""
The edit made in a process of its own.

Syncing clips with takes is minutes of solid work. Done on a thread of
the prompter it holds the prompter up for seconds at a time, however
low the thread's priority, because the two share one interpreter:
words light up late, the remote stops answering. Done here, in a
second process at low priority, the prompter never waits for it.

The prompter starts `python -m autocue.conform.apart`, writes what is
wanted to it as one line of JSON, and reads back a line of JSON for
each thing said and one at the end: the folder made, or what went wrong.

An iPhone or iPad lets no app start another program. There it is made on
a thread after all (`_here`): the prompter may stutter, and the edit is made.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
import sys
import threading
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from ..still import end, hold
from ..suite import one_program


def _lower() -> None:
    """In the child, before it starts: out of the prompter's way."""
    with contextlib.suppress(AttributeError, OSError):
        os.nice(15)


def signalled(child: Any, name: str) -> None:
    """Send a signal to a child started in a session of its own, and to whatever it has started (ffmpeg, say)."""
    with contextlib.suppress(ProcessLookupError, PermissionError):
        if hasattr(os, "killpg"):
            os.killpg(child.pid, getattr(signal, name))
        elif name == "SIGKILL" and child.returncode is None:
            end(child.pid)


async def held_while(child: Any, busy: Callable[[], bool], every: float = 0.5) -> None:
    """Hold a child (and what it has started) still for as long as `busy` says so, and let it go again."""
    let_go: Callable[[], None] | None = None
    try:
        while child.returncode is None:
            if busy() and let_go is None:
                let_go = hold(child.pid)
            elif let_go is not None and not busy():
                let_go()
                let_go = None
            await asyncio.sleep(every)
    finally:                        # never left standing still with nobody to let it go
        if let_go is not None and (child.returncode is None or sys.platform == "win32"):
            let_go()


class _Stopped(BaseException):
    """Raised in the edit's thread at the next thing it says, once nobody wants the edit."""


async def _here(wanted: dict[str, Any], heard: Callable[[dict[str, Any]], None], busy: Callable[[], bool] | None) -> None:
    """The job on a thread of this program. It rests and stops where it says something, as a thread can't be held or ended."""
    loop, stopped = asyncio.get_running_loop(), threading.Event()

    def tell(**what: Any) -> None:
        while busy is not None and busy() and not stopped.is_set():
            time.sleep(0.2)
        if stopped.is_set():
            raise _Stopped
        loop.call_soon_threadsafe(heard, what)

    def work() -> None:
        with contextlib.suppress(_Stopped):
            job(wanted, tell)
    try:
        await asyncio.to_thread(work)
        await asyncio.sleep(0)      # a job over at once: what it said last is still waiting its turn to be heard
    except asyncio.CancelledError:
        stopped.set()
        raise


async def make(source: Path, edits: Path, cameras: Iterable[str] = (), template: Path | None = None,
               say: Callable[[str], None] = print, without: Iterable[str] | None = None, into: Path | None = None,
               alone: str = "", busy: Callable[[], bool] | None = None) -> Path:
    """cli.make, in a process of its own. Returns the session folder; raises RuntimeError with what went wrong
    (cli.Missing if a camera would not be in it). While `busy` says so it is stopped in its tracks: recording comes first."""
    wanted = {"source": str(source), "edits": str(edits), "cameras": list(cameras),
              "template": str(template) if template else None, "without": None if without is None else list(without),
              "into": str(into) if into else None, "alone": alone}
    ended: dict[str, Any] = {}

    def heard(told: dict[str, Any]) -> None:
        if "say" in told:
            say(str(told["say"]))
        else:
            ended.update(told)

    if one_program():
        await _here(wanted, heard, busy)
        return _made(ended)
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(Path(__file__).resolve().parents[2]), env.get("PYTHONPATH", "")]))
    child = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "autocue.conform.apart", env=env, limit=1 << 22,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        **({"preexec_fn": _lower, "start_new_session": True} if os.name == "posix" else {}))
    holder = asyncio.ensure_future(held_while(child, busy)) if busy is not None else None
    assert child.stdin is not None and child.stdout is not None and child.stderr is not None
    grumbles = asyncio.ensure_future(child.stderr.read())
    try:
        child.stdin.write(json.dumps(wanted).encode("utf-8") + b"\n")
        await child.stdin.drain()
        child.stdin.close()
        async for line in child.stdout:
            with contextlib.suppress(ValueError):
                heard(json.loads(line))
        await child.wait()
    except BaseException:           # stopped from outside (the queue paused, the prompter closing): the work stops too
        if child.returncode is None:
            signalled(child, "SIGKILL")
        grumbles.cancel()
        raise
    finally:
        if holder is not None:
            holder.cancel()
    return _made(ended, (await grumbles).decode("utf-8", "replace"))


def _made(ended: dict[str, Any], grumbles: str = "") -> Path:
    """The session folder, by the last thing the job said, or what went wrong with it."""
    if ended.get("root"):
        return Path(ended["root"])
    if ended.get("missing") is not None:
        from .cli import Missing
        raise Missing(str(ended.get("error")), [str(c) for c in ended["missing"]], bool(ended.get("coming")))
    last = grumbles.strip().splitlines()
    raise RuntimeError(str(ended.get("error") or (last[-1] if last else "The edit stopped without saying why")))


def main() -> int:
    """The child: do the one job read from stdin, saying how it goes on stdout as lines of JSON."""
    out = sys.stdout
    sys.stdout = sys.stderr         # anything printed along the way keeps off the line the prompter reads

    def tell(**what: Any) -> None:
        out.write(json.dumps(what) + "\n")
        out.flush()
    return job(json.loads(sys.stdin.readline()), tell)


def job(wanted: dict[str, Any], tell: Callable[..., None]) -> int:
    """The edit made, with everything told as it goes, and last the folder or what went wrong."""
    from . import cli
    try:
        root = cli.make(Path(wanted["source"]), edits=Path(wanted["edits"]), cameras=list(wanted.get("cameras") or []),
                        template=Path(wanted["template"]) if wanted.get("template") else None,
                        say=lambda line: tell(say=str(line)), without=wanted.get("without"),
                        into=Path(wanted["into"]) if wanted.get("into") else None, alone=str(wanted.get("alone") or ""))
    except cli.Missing as e:
        tell(error=str(e), missing=e.cameras, coming=e.coming)
        return 1
    except SystemExit as e:         # the tool's way of saying what is wrong
        tell(error=str(e.code))
        return 1
    except Exception as e:  # noqa: BLE001 - told to the prompter, whatever it was
        tell(error=str(e) or type(e).__name__)
        return 1
    tell(root=str(root))
    return 0


if __name__ == "__main__":
    sys.exit(main())
