"""
Restart autocue, reboot or shut down the Pi from the remote or the display.

The command runs a moment after the request has been answered, so the page
hears that it worked before the connection drops. Restarting autocue uses
the passwordless `sudo systemctl restart autocue`; rebooting and shutting
down need the polkit rule from pi/install.sh.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import sys
from collections.abc import Awaitable, Callable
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
                 available: bool | None = None, delay: float = DELAY) -> None:
        self.notify = notify
        self.run = run or run_command
        self.available = on_pi() if available is None else available
        self.delay = delay
        self.task: asyncio.Task[None] | None = None

    def request(self, action: str) -> str:
        """Start the action; returns the message to show. Raises ValueError."""
        if action not in COMMANDS:
            raise ValueError("Unknown action")
        if not self.available:
            raise ValueError("Only on the Pi")
        if self.task and not self.task.done():
            raise ValueError("Already in progress")
        self.task = asyncio.create_task(self._do(action))
        return MESSAGES[action]

    async def _do(self, action: str) -> None:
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
            await self.notify({"type": "system_action", "action": action, "failed": True,
                               "message": f"Couldn't {action}: {reason}"})
