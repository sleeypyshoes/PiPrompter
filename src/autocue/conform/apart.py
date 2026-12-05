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
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import sys
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any


def _lower() -> None:
    """In the child, before it starts: out of the prompter's way."""
    with contextlib.suppress(AttributeError, OSError):
        os.nice(15)


async def make(source: Path, edits: Path, cameras: Iterable[str] = (), template: Path | None = None,
               say: Callable[[str], None] = print) -> Path:
    """cli.make, in a process of its own. Returns the session folder; raises RuntimeError with what went wrong."""
    wanted = {"source": str(source), "edits": str(edits), "cameras": list(cameras),
              "template": str(template) if template else None}
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(Path(__file__).resolve().parents[2]), env.get("PYTHONPATH", "")]))
    child = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "autocue.conform.apart", env=env, limit=1 << 22,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        **({"preexec_fn": _lower} if os.name == "posix" else {}))
    assert child.stdin is not None and child.stdout is not None and child.stderr is not None
    grumbles = asyncio.ensure_future(child.stderr.read())
    ended: dict[str, Any] = {}
    try:
        child.stdin.write(json.dumps(wanted).encode("utf-8") + b"\n")
        await child.stdin.drain()
        child.stdin.close()
        async for line in child.stdout:
            try:
                told = json.loads(line)
            except ValueError:
                continue
            if "say" in told:
                say(str(told["say"]))
            else:
                ended = told
        await child.wait()
    except BaseException:           # stopped from outside (the queue paused, the prompter closing): the work stops too
        if child.returncode is None:
            child.kill()
        grumbles.cancel()
        raise
    if ended.get("root"):
        return Path(ended["root"])
    last = (await grumbles).decode("utf-8", "replace").strip().splitlines()
    raise RuntimeError(str(ended.get("error") or (last[-1] if last else "The edit stopped without saying why")))


def main() -> int:
    """The child: do the one job read from stdin, saying how it goes on stdout as lines of JSON."""
    from . import cli
    out = sys.stdout
    sys.stdout = sys.stderr         # anything printed along the way keeps off the line the prompter reads

    def tell(**what: Any) -> None:
        out.write(json.dumps(what) + "\n")
        out.flush()
    wanted = json.loads(sys.stdin.readline())
    try:
        root = cli.make(Path(wanted["source"]), edits=Path(wanted["edits"]), cameras=list(wanted.get("cameras") or []),
                        template=Path(wanted["template"]) if wanted.get("template") else None,
                        say=lambda line: tell(say=str(line)))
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
