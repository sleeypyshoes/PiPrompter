"""
Wi-Fi settings for the Pi, through NetworkManager (nmcli).

Lets the remote show the current network and whether there is internet,
scan, join a network (with a password, or a hidden one by name), forget
saved networks and switch the Pi's own hotspot on or back to automatic.

The Pi has one Wi-Fi radio: joining a network ends the hotspot, so a
phone on the hotspot loses the connection. Joining therefore runs in the
background after the request has been answered, and if it fails the Pi
goes back to automatic (a known network if in range, else the hotspot) so
the user can reconnect and see what went wrong.

The autocue service needs permission to change networking: see the
polkit rule in pi/install.sh.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import time
from collections.abc import Awaitable, Callable
from typing import Any

import aiohttp

logger = logging.getLogger(__name__)

HOTSPOT = "autocue-hotspot"
LINK = "autocue-link"     # the Pi's own network on a second Wi-Fi adapter, if one is fitted
IFACE = "wlan0"
KNOWN_PRIORITY = "10"     # saved networks win over the hotspot (-10)
CONNECT_WAIT = 30         # seconds nmcli waits for a connection

# (returncode, stdout, stderr)
Runner = Callable[..., Awaitable[tuple[int, str, str]]]


def split_terse(line: str) -> list[str]:
    """Split one line of `nmcli -t` output: ':' separates, '\\:' is a colon."""
    fields, cur, i = [], [], 0
    while i < len(line):
        c = line[i]
        if c == "\\" and i + 1 < len(line):
            cur.append(line[i + 1])
            i += 2
            continue
        if c == ":":
            fields.append("".join(cur))
            cur = []
        else:
            cur.append(c)
        i += 1
    fields.append("".join(cur))
    return fields


async def run_nmcli(*args: str, timeout: float = CONNECT_WAIT + 15) -> tuple[int, str, str]:
    """Run nmcli and return (returncode, stdout, stderr)."""
    proc = await asyncio.create_subprocess_exec(
        "nmcli", *args,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        return 1, "", "timed out"
    return proc.returncode or 0, out.decode(errors="replace"), err.decode(errors="replace")


async def has_internet(timeout: float = 4.0) -> bool:
    """True if Google's connectivity check answers (as phones use)."""
    try:
        async with (aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as s,
                    s.get("http://connectivitycheck.gstatic.com/generate_204", allow_redirects=False) as r):
            return r.status == 204
    except Exception:
        return False


class WiFi:
    """NetworkManager Wi-Fi control for the remote's settings."""

    def __init__(
        self,
        run: Runner | None = None,
        internet: Callable[[], Awaitable[bool]] | None = None,
        available: bool | None = None,
    ) -> None:
        self.run = run or run_nmcli
        self.internet = internet or has_internet
        self.available = shutil.which("nmcli") is not None if available is None else available
        self.busy = False                     # a join is in progress
        self.last_result: dict[str, Any] | None = None
        self._task: asyncio.Task[None] | None = None

    def _unavailable(self) -> dict[str, Any]:
        return {"available": False, "message": "Wi-Fi settings only work on the Pi"}

    async def _ok(self, *args: str) -> str:
        code, out, err = await self.run(*args)
        if code != 0:
            raise WiFiError(_nm_error(err or out))
        return out

    # ------------------------------------------------------------ reading

    async def name(self) -> str:
        """The network the Pi has joined ("" if none): this radio's own list, as a second adapter's is not the one it joined."""
        if not self.available:
            return ""
        _code, out, _ = await self.run("-t", "-f", "ACTIVE,SSID", "device", "wifi", "list", "ifname", IFACE, "--rescan", "no")
        return next((f[1] for line in out.splitlines() if len(f := split_terse(line)) >= 2 and f[0] == "yes"), "")

    async def status(self) -> dict[str, Any]:
        """Current connection, saved networks and the last join attempt."""
        if not self.available:
            return self._unavailable()
        connection, address = "", ""
        code, out, _ = await self.run("-t", "-f", "GENERAL.CONNECTION,IP4.ADDRESS",
                                      "device", "show", IFACE)
        if code == 0:
            for line in out.splitlines():
                key, _, value = line.partition(":")
                if key == "GENERAL.CONNECTION":
                    connection = value.strip()
                elif key.startswith("IP4.ADDRESS") and not address:
                    address = value.split("/")[0].strip()
        ssid = ""
        if connection and connection != HOTSPOT:
            ssid = await self.name()
        hotspot = connection == HOTSPOT
        return {
            "available": True,
            "connection": connection,
            "ssid": ssid or (connection if connection and not hotspot else ""),
            "address": address,
            "hotspot": hotspot,
            "hotspotSsid": await self._hotspot_ssid(),
            "link": await self.link(),
            "internet": False if hotspot or not connection else await self.internet(),
            "saved": await self.saved(),
            "busy": self.busy,
            "lastResult": self.last_result,
        }

    async def link(self) -> dict[str, str] | None:
        """
        The Pi's own network on a second adapter, while it is up: its
        name and the Pi's address on it. With it, phones and cameras
        reach the Pi directly and the first radio never has to leave
        the studio's Wi-Fi to be a hotspot.
        """
        code, out, _ = await self.run("-t", "-f", "NAME,DEVICE", "connection", "show", "--active")
        if code != 0 or not any(split_terse(line)[:1] == [LINK] and split_terse(line)[1:2] not in ([], [""], [IFACE])
                                for line in out.splitlines()):
            return None
        _, ssid, _ = await self.run("-g", "802-11-wireless.ssid", "connection", "show", LINK)
        _, address, _ = await self.run("-g", "IP4.ADDRESS", "connection", "show", LINK)
        return {"ssid": ssid.strip() or "Autocue", "address": address.strip().split("/")[0].split("|")[0].strip()}

    async def _hotspot_ssid(self) -> str:
        code, out, _ = await self.run("-g", "802-11-wireless.ssid", "connection", "show", HOTSPOT)
        return out.strip() if code == 0 else ""

    async def saved(self) -> list[str]:
        """Saved Wi-Fi networks (not the hotspot)."""
        code, out, _ = await self.run("-t", "-f", "NAME,TYPE", "connection", "show")
        if code != 0:
            return []
        names = []
        for line in out.splitlines():
            f = split_terse(line)
            if len(f) >= 2 and f[1] == "802-11-wireless" and f[0] != HOTSPOT:
                names.append(f[0])
        return sorted(names, key=str.lower)

    async def scan(self) -> list[dict[str, Any]]:
        """Networks in range, strongest first, one entry per name."""
        if not self.available:
            return []
        # While the hotspot is on the radio may not scan: fall back to the
        # last results (and the user can type a name)
        code, out, _ = await self.run("-t", "-f", "IN-USE,SSID,SIGNAL,SECURITY",
                                      "device", "wifi", "list", "--rescan", "yes")
        if code != 0:
            code, out, _ = await self.run("-t", "-f", "IN-USE,SSID,SIGNAL,SECURITY",
                                          "device", "wifi", "list", "--rescan", "no")
        best: dict[str, dict[str, Any]] = {}
        hotspot_ssid = await self._hotspot_ssid()
        for line in out.splitlines():
            f = split_terse(line)
            if len(f) < 4 or not f[1] or f[1] == hotspot_ssid:
                continue
            try:
                signal = int(f[2])
            except ValueError:
                signal = 0
            net = {"ssid": f[1], "signal": signal,
                   "secure": f[3] not in ("", "--"), "inUse": f[0] == "*"}
            if f[1] not in best or signal > best[f[1]]["signal"]:
                best[f[1]] = net
        return sorted(best.values(), key=lambda n: (-n["inUse"], -n["signal"]))

    # ------------------------------------------------------------ changing

    def connect(self, ssid: str, password: str = "", hidden: bool = False) -> None:
        """Start joining a network in the background (see module notes)."""
        if not self.available:
            raise WiFiError("Wi-Fi settings only work on the Pi")
        if self.busy:
            raise WiFiError("Already joining a network")
        ssid = ssid.strip()
        if not ssid:
            raise WiFiError("Choose a network")
        if password and len(password) < 8:
            raise WiFiError("Wi-Fi passwords are at least 8 characters")
        self.busy = True
        self._task = asyncio.create_task(self._join(ssid, password, hidden))

    async def _join(self, ssid: str, password: str, hidden: bool) -> None:
        # Give the reply time to reach the phone before the radio switches
        await asyncio.sleep(1.5)
        saved = await self.saved()
        existed = ssid in saved
        try:
            if existed and not password:
                await self._ok("--wait", str(CONNECT_WAIT), "connection", "up", "id", ssid)
            else:
                if existed:  # new password for a saved network: start afresh
                    await self.run("connection", "delete", "id", ssid)
                args = ["--wait", str(CONNECT_WAIT), "device", "wifi", "connect", ssid,
                        "ifname", IFACE]
                if password:
                    args += ["password", password]
                if hidden:
                    args += ["hidden", "yes"]
                await self._ok(*args)
            # Known networks win over the hotspot, as the installer sets up
            await self.run("connection", "modify", "id", ssid,
                           "connection.autoconnect-priority", KNOWN_PRIORITY)
            self.last_result = {"ssid": ssid, "ok": True, "time": time.time(),
                                "message": f"Joined {ssid}"}
            logger.info("Wi-Fi: joined %s", ssid)
        except WiFiError as e:
            self.last_result = {"ssid": ssid, "ok": False, "time": time.time(),
                                "message": f"Couldn't join {ssid}: {e}"}
            logger.warning("Wi-Fi: couldn't join %s: %s", ssid, e)
            if not existed or password:
                # Don't keep a profile with a wrong password
                await self.run("connection", "delete", "id", ssid)
            await self._automatic()
        finally:
            self.busy = False

    async def forget(self, name: str) -> None:
        if not self.available:
            raise WiFiError("Wi-Fi settings only work on the Pi")
        if name == HOTSPOT or name not in await self.saved():
            raise WiFiError("Not a saved network")
        await self._ok("connection", "delete", "id", name)

    RETRIES = (4, 6, 10)    # seconds to let each scan finish before trying to join

    async def hotspot(self, on: bool) -> None:
        """Hotspot now (on) or back to automatic (off), like autocue-hotspot."""
        if not self.available:
            raise WiFiError("Wi-Fi settings only work on the Pi")
        if on:
            own = await self.link()
            if own is not None:
                # It would take this radio off the studio's Wi-Fi for nothing: the Pi has its own network already
                raise WiFiError(f"The Pi already has its own network, \"{own['ssid']}\", on its second antenna. "
                                f"Join that and open http://{own['address']}:8000/remote. This one stays on your Wi-Fi.")
            await self._ok("connection", "modify", HOTSPOT, "connection.autoconnect-priority", "100")
            # Answer first: the phone may be on the network this ends
            asyncio.get_running_loop().call_later(
                1.5, lambda: asyncio.ensure_future(self.run("connection", "up", HOTSPOT)))
        else:
            await self._ok("connection", "modify", HOTSPOT, "connection.autoconnect-priority", "-10")
            asyncio.get_running_loop().call_later(
                1.5, lambda: asyncio.ensure_future(self._automatic(drop_hotspot=True)))

    async def _automatic(self, drop_hotspot: bool = False) -> None:
        """A known network if one is in range, otherwise the hotspot."""
        if drop_hotspot:
            await self.run("connection", "down", HOTSPOT)
        # A radio that has just stopped being a hotspot sees nothing for a
        # few seconds: one look is not enough. Several, further apart, and
        # the hotspot again only if no known network turned up in any of them.
        for wait in self.RETRIES:
            await self.run("device", "wifi", "rescan")
            await asyncio.sleep(wait)
            code, _, _ = await self.run("--wait", "20", "device", "connect", IFACE)
            if code == 0:
                return
        await self.run("connection", "up", HOTSPOT)


class WiFiError(Exception):
    """A Wi-Fi change could not be made."""


def _nm_error(text: str) -> str:
    """Make nmcli's error readable for the remote."""
    t = text.strip().splitlines()[-1] if text.strip() else "unknown error"
    t = t.removeprefix("Error: ").strip()
    low = t.lower()
    if "secrets were required" in low or "802-1x" in low or "psk" in low:
        return "wrong password?"
    if "not authorized" in low or "insufficient privileges" in low:
        return "the autocue service isn't allowed to change Wi-Fi (see the set-up command)"
    if "no network with ssid" in low:
        return "network not found"
    if "timed out" in low or "timeout" in low:
        return "timed out (out of range or wrong password?)"
    return t
