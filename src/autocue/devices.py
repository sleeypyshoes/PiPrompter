"""
The things plugged into or paired with the prompter to work it by: game
controllers, keyboards, clickers, pedals, mice, and Bluetooth headsets.

Two lists. What the Pi's kernel has as an input device now (plugged in
or connected), so it can be seen at a glance whether a controller is
there at all. And what is paired over Bluetooth, with looking for new
devices, pairing, connecting and forgetting, all by bluetoothctl.

Nothing needs installing for the usual ones: clickers and pedals are
keyboards as far as the Pi can tell (they send Page Up and Page Down,
or the arrow keys), and the kernel has the drivers for Xbox,
PlayStation and Switch controllers, by cable or by Bluetooth.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import shutil
from pathlib import Path
from typing import Any

ADDRESS = re.compile(r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}")
INPUTS = Path("/proc/bus/input/devices")
# What a Bluetooth device says it is (its icon), in our words. Anything else is not for working the prompter.
KINDS = {"input-gaming": "Game controller", "input-keyboard": "Keyboard, clicker or pedal", "input-mouse": "Mouse",
         "input-tablet": "Tablet", "audio-headset": "Headset", "audio-headphones": "Headphones", "audio-card": "Speaker"}


def inputs(text: str | None = None) -> list[dict[str, str]]:
    """What is plugged in or connected to work the prompter by, as the kernel has it: [{name, kind}]."""
    if text is None:
        try:
            text = INPUTS.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return []
    found: list[dict[str, str]] = []
    for block in text.split("\n\n"):
        name = re.search(r'^N: Name="(.*)"', block, re.M)
        handlers = re.search(r"^H: Handlers=(.*)", block, re.M)
        if not name or not handlers:
            continue
        has = handlers.group(1).split()
        if any(h.startswith("js") for h in has):
            kind = "Game controller"
        elif any(h.startswith("mouse") for h in has):
            kind = "Mouse"
        elif "kbd" in has and "sysrq" in has:
            kind = "Keyboard, clicker or pedal"
        else:
            continue            # the screen's own buttons, a sound card's volume keys
        if not any(f["name"] == name.group(1) and f["kind"] == kind for f in found):
            found.append({"name": name.group(1), "kind": kind})
    return found


class Bluetooth:
    """Bluetooth devices, by bluetoothctl."""

    def __init__(self) -> None:
        self.tool = "bluetoothctl"
        self.busy = ""              # what is being done now, for the screens
        self._looking: asyncio.subprocess.Process | None = None     # the search under way
        self._stopped = False       # the search was stopped: a read began

    def available(self) -> bool:
        return shutil.which(self.tool) is not None

    async def _ask(self, *args: str, wait: float = 20.0) -> tuple[int, str]:
        if args[0] == "pair":
            return await self._pair_session(args[1], wait)
        child = await asyncio.create_subprocess_exec(
            self.tool, *args, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        if "scan" in args:
            self._looking = child
        try:
            out, _ = await asyncio.wait_for(child.communicate(), wait)
        except asyncio.TimeoutError:
            child.kill()
            return 1, "It took too long"
        finally:
            if self._looking is child:
                self._looking = None
        return child.returncode or 0, re.sub(r"\x1b\[[0-9;]*m|\x01|\x02", "", out.decode("utf-8", "replace"))

    def stop_looking(self) -> None:
        """A search under way ends now: it shares the radio with what a read needs. The search ends with its program."""
        self._stopped = True
        if self._looking is not None:
            with contextlib.suppress(ProcessLookupError):
                self._looking.kill()

    async def _pair_session(self, address: str, wait: float) -> tuple[int, str]:
        """
        Pair in a bluetoothctl session of its own. Run as one command,
        bluetoothctl has no agent, and a game controller (the Xbox one, and
        most that pair by Bluetooth LE) asks to have the pairing confirmed:
        with nobody to answer, it fails as "AuthenticationFailed". In a
        session bluetoothctl registers its agent; a yes/no question it puts
        is answered yes (pairing was asked for here, by a person).
        """
        child = await asyncio.create_subprocess_exec(
            self.tool, stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        assert child.stdin is not None and child.stdout is not None

        async def say(line: str) -> None:
            child.stdin.write((line + "\n").encode())
            await child.stdin.drain()
        said = ""
        code = 1
        try:
            await say("agent on")
            await say("default-agent")
            await say("pair " + address)
            loop = asyncio.get_running_loop()
            end = loop.time() + wait
            while loop.time() < end:
                try:
                    chunk = await asyncio.wait_for(child.stdout.read(1024), 1.0)
                except asyncio.TimeoutError:
                    continue
                if not chunk:
                    break
                said += re.sub(r"\x1b\[[0-9;]*m|\x01|\x02|\r", "", chunk.decode("utf-8", "replace"))
                if re.search(r"\(yes/no\)", said[-400:]):
                    await say("yes")
                    said += "\n"
                if "Pairing successful" in said or "AlreadyExists" in said:
                    code = 0
                    break
                if "Failed to pair" in said or "not available" in said:
                    break
            else:
                said += "\nIt took too long"
            with contextlib.suppress(OSError, RuntimeError):
                await say("quit")
                await asyncio.wait_for(child.wait(), 3)
        finally:
            if child.returncode is None:
                child.kill()
                await child.wait()
        return code, said

    async def _list(self, *which: str) -> dict[str, str]:
        _, out = await self._ask("devices", *which)
        return {m.group(1): m.group(2).strip() for m in re.finditer(r"^Device ((?:[0-9A-F]{2}:){5}[0-9A-F]{2}) (.*)$", out, re.M)}

    async def _kind(self, address: str) -> str | None:
        """What a device is, in our words; None for one that is not for working the prompter (a camera, a telly)."""
        _, out = await self._ask("info", address)
        icon = re.search(r"^\s*Icon: (\S+)", out, re.M)
        return KINDS.get(icon.group(1)) if icon else None

    async def paired(self) -> list[dict[str, Any]]:
        if not self.available():
            return []
        known, live = await self._list("Paired"), await self._list("Connected")
        out = []
        for address, name in known.items():
            kind = await self._kind(address)
            if kind:
                out.append({"address": address, "name": name, "kind": kind, "connected": address in live})
        return out

    async def scan(self, seconds: float = 8.0) -> list[dict[str, Any]]:
        """Look for devices that are showing themselves (in pairing mode): those that say what they are, not yet paired."""
        self.busy = "Looking for devices"
        self._stopped = False
        try:
            await self._ask("--timeout", str(int(seconds)), "scan", "on", wait=seconds + 10)
            everything, known = await self._list(), await self._list("Paired")
            found = []
            for address, name in everything.items():
                if address in known or name.replace("-", ":") == address:
                    continue        # paired already, or it gave no name
                kind = await self._kind(address)
                if kind:
                    found.append({"address": address, "name": name, "kind": kind})
            return found
        finally:
            self.busy = ""

    async def pair(self, address: str) -> str:
        """Pair with a device, trust it (so it comes back by itself) and connect. Returns "" or what went wrong."""
        if not ADDRESS.fullmatch(address):
            return "Not a device"
        self.busy = "Pairing"
        try:
            code, out = await self._ask("pair", address, wait=45)
            if code and "AlreadyExists" not in out:
                # Asked for a code to be typed or read off (a keyboard): there is nothing here to type it on
                if re.search(r"Enter (PIN code|passkey)|Passkey: \d", out):
                    return "It wants a code typed on it, which cannot be done from here"
                if "took too long" in out:
                    return "It did not answer in time. Is it still in pairing mode?"
                return "It did not pair. Is it still in pairing mode (its light flashing quickly)?"
            await self._ask("trust", address)
            await self._ask("connect", address, wait=30)
            return ""
        finally:
            self.busy = ""

    async def auto(self, kind: str = "Game controller", seconds: float = 40.0) -> tuple[str, str]:
        """
        Wait for a device of one kind to show itself, and pair with the
        first that does: for a controller that is also the only thing
        there to press Pair with. Returns (its name, "") or ("", why not).
        """
        if kind not in KINDS.values():
            return "", "Not a kind of device"
        waited = 0.0
        while waited < seconds:
            look = min(6.0, seconds - waited)
            found = [f for f in await self.scan(look) if f["kind"] == kind]
            waited += look
            if self._stopped:
                return "", "Stopped looking: a read has begun"
            if found:
                problem = await self.pair(found[0]["address"])
                return ("", problem) if problem else (found[0]["name"], "")
        return "", "None showed itself. Hold its pairing button until its light flashes quickly, then try again."

    async def connect(self, address: str) -> str:
        if not ADDRESS.fullmatch(address):
            return "Not a device"
        self.busy = "Connecting"
        try:
            code, _ = await self._ask("connect", address, wait=30)
        finally:
            self.busy = ""
        return "" if not code else "It did not connect. Is it switched on?"

    async def forget(self, address: str) -> str:
        if not ADDRESS.fullmatch(address):
            return "Not a device"
        code, _ = await self._ask("remove", address)
        return "" if not code else "It could not be forgotten"
