"""
The accurate engine on this computer (hear.py): capitals, full stops and few
mistakes, with nothing sent anywhere. It is a download of its own, so it is
offered in Settings, and once it is there a freestyle is made out by it
whenever the online transcript is off or can't be had.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from . import hear, suite


class LocalWords:
    def __init__(self, changed: Callable[[], Awaitable[Any]]) -> None:
        self.changed = changed
        self.part = 0.0
        self.problem = ""
        self._getting: asyncio.Task[None] | None = None

    @property
    def possible(self) -> bool:
        """Not on a Pi, which would take longer than the shoot and hasn't the memory, nor where no other program may run."""
        return hear.can_be_accurate() and suite.machine_kind() != "pi" and not suite.one_program()

    @property
    def ready(self) -> bool:
        return self.possible and hear.parakeet().is_dir()

    @property
    def getting(self) -> bool:
        return self._getting is not None and not self._getting.done()

    def state(self) -> dict[str, Any]:
        return {"possible": self.possible, "ready": self.ready, "getting": self.getting, "part": round(self.part, 2), "mb": hear.PARAKEET_MB,
                "problem": self.problem}

    def get(self) -> None:
        """Begins the download, unless it is going on or was done."""
        if self.possible and not self.ready and not self.getting:
            self.part, self.problem = 0.0, ""
            self._getting = asyncio.ensure_future(self._get())

    async def _get(self) -> None:
        told = 0.0
        said: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        work = asyncio.ensure_future(hear.apart(["--get", "accurate"], said.put_nowait))
        done = False
        try:
            while not (work.done() and said.empty()):
                try:
                    what = await asyncio.wait_for(said.get(), 0.5)
                except asyncio.TimeoutError:
                    continue
                self.part = float(what.get("part") or self.part)
                self.problem = str(what.get("error") or "")
                done = done or what.get("done") is True
                if self.part - told >= 0.02:
                    told = self.part
                    await self.changed()
            await work
        except OSError as e:
            self.problem = str(e)
        finally:
            work.cancel()
            if not done and not self.problem:
                self.problem = "the download stopped"
            self._getting = None
            await self.changed()

    async def words(self, path: Path) -> list[tuple[str, float, float]] | None:
        """What is said in a sound file, or None if it couldn't be made out here."""
        if not self.ready:
            return None
        words: list[tuple[str, float, float]] = []
        done: list[bool] = []

        def heard(said: dict[str, Any]) -> None:
            words.extend((str(w[0]), float(w[1]), float(w[2])) for w in said.get("words") or [])
            if said.get("done"):
                done.append(True)
        try:
            await hear.apart([str(path), "accurate"], heard)
        except OSError:
            return None
        return words if done and words else None
