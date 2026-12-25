"""
Restart autocue, reboot or shut down the Pi from the remote or the display.

The command runs a moment after the request has been answered, so the page
hears that it worked before the connection drops. Restarting autocue uses
the passwordless `sudo systemctl restart autocue`; rebooting and shutting
down need the polkit rule from pi/install.sh.

Who turned the Pi off, and why, is written down first (power.json, with the
recordings): its own logs do not outlive a power-off. The next start says it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import sys
from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

COMMANDS: dict[str, list[str]] = {
    "restart": ["sudo", "-n", "systemctl", "restart", "autocue"],
    "reboot": ["systemctl", "reboot"],
    "shutdown": ["systemctl", "poweroff"],
}
MESSAGES = {
    "restart": "Restarting autocue: back in about 10 seconds",
    "reboot": "Rebooting the Pi: back in about a minute",
    "shutdown": "Shutting down. Wait for the green light to stop flashing before unplugging.",
}
DELAY = 1.5   # seconds between answering and acting
KEPT = 20     # how many times off are remembered
WHO = {"prompter": "Shut down was pressed on the prompter", "remote": "Shut down was pressed on the remote"}

# (returncode, output)
Runner = Callable[[list[str]], Awaitable[tuple[int, str]]]
Notify = Callable[[dict[str, Any]], Awaitable[None]]


async def run_command(cmd: list[str]) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), 30)
    except asyncio.TimeoutError:
        return 0, ""   # still going: the system is on its way down
    return proc.returncode or 0, out.decode(errors="replace")


def on_pi() -> bool:
    """Only where autocue runs as a systemd service (the Pi)."""
    return (sys.platform.startswith("linux") and shutil.which("systemctl") is not None
            and Path("/etc/systemd/system/autocue.service").exists())


class Power:
    def __init__(self, notify: Notify, run: Runner | None = None,
                 available: bool | None = None, delay: float = DELAY, notes: Path | None = None) -> None:
        self.notify = notify
        self.run = run or run_command
        self.available = on_pi() if available is None else available
        self.delay = delay
        self.task: asyncio.Task[None] | None = None
        self.notes = notes
        self.last_off = self._last_off()        # said once on each screen after a start

    def request(self, action: str, who: str = "", why: dict[str, Any] | None = None) -> str:
        """Start the action; returns the message to show. Raises ValueError."""
        if action not in COMMANDS:
            raise ValueError("Unknown action")
        if not self.available:
            raise ValueError("Only on the Pi")
        if self.task and not self.task.done():
            raise ValueError("Already in progress")
        self.task = asyncio.create_task(self._do(action, who, why or {}))
        return MESSAGES[action]

    # ------------------------------------------------ who turned it off, and why

    def _read(self) -> list[dict[str, Any]]:
        try:
            kept = json.loads(self.notes.read_text(encoding="utf-8")) if self.notes else []
        except (OSError, ValueError):
            return []
        return [k for k in kept if isinstance(k, dict)] if isinstance(kept, list) else []

    def _write(self, kept: list[dict[str, Any]]) -> None:
        """On the card itself before returning: the power may be gone a moment later."""
        if self.notes is None:
            return
        try:
            self.notes.parent.mkdir(parents=True, exist_ok=True)
            part = self.notes.with_suffix(".part")
            with part.open("w", encoding="utf-8") as f:
                json.dump(kept[-KEPT:], f, indent=1)
                f.flush()
                os.fsync(f.fileno())
            part.replace(self.notes)
            if os.name == "posix":
                fd = os.open(self.notes.parent, os.O_RDONLY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
        except OSError as e:
            logger.warning("System: couldn't note why it is going off: %s", e)

    def _note(self, action: str, who: str, why: dict[str, Any]) -> None:
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        self._write([*self._read(), {"at": now, "action": action, "who": who, **why}])

    def _failed(self) -> None:
        kept = self._read()
        if kept:
            kept[-1]["failed"] = True
            self._write(kept)

    def _last_off(self) -> dict[str, str] | None:
        """The words for the last time off, if this is the first start since; None otherwise."""
        kept = self._read()
        last = kept[-1] if kept else {}
        if last.get("action") != "shutdown" or last.get("failed") or last.get("told"):
            return None
        try:
            at = datetime.fromisoformat(last["at"])
        except (KeyError, TypeError, ValueError):
            return None
        last["told"] = True
        self._write(kept)
        when = f"at {at:%H:%M}" + ("" if at.date() == datetime.now().date() else f" on {at.day} {at:%B}")
        if last.get("who") == "battery":
            volts = last.get("volts")
            why = f"the battery read {last.get('battery')}%" + (f" ({volts:.2f} V)" if isinstance(volts, float) else "")
        else:
            why = WHO.get(str(last.get("who")), "asked from another screen")
        level = "error" if last.get("who") == "battery" else "info"
        return {"at": last["at"], "level": level, "message": f"The prompter turned the Pi off {when}: {why}"}

    async def _do(self, action: str, who: str, why: dict[str, Any]) -> None:
        if action != "restart":
            await asyncio.to_thread(self._note, action, who, why)
        await self.notify({"type": "system_action", "action": action,
                           "message": MESSAGES[action]})
        await asyncio.sleep(self.delay)
        logger.info("System: %s", action)
        code, out = await self.run(COMMANDS[action])
        if action == "restart" and code < 0:
            # The command is stopped along with the autocue it is restarting: that is it working
            return
        if code != 0:
            low = out.lower()
            if "interactive authentication" in low or "access denied" in low \
                    or "password" in low or "not authorized" in low:
                reason = "not allowed yet (see the one-off set-up command)"
            else:
                reason = out.strip().splitlines()[-1] if out.strip() else f"error {code}"
            logger.warning("System: %s failed: %s", action, reason)
            if action != "restart":
                await asyncio.to_thread(self._failed)
            await self.notify({"type": "system_action", "action": action, "failed": True,
                               "message": f"Couldn't {action}: {reason}"})
