"""
Wi-Fi settings for the Pi, through NetworkManager (nmcli).

Lets the remote show the current network and whether there is internet,
scan, join a network (with a password, or a hidden one by name), forget
saved networks and switch the Pi's own hotspot on or back to automatic.

The Pi may have one Wi-Fi radio or two. `radios` says what each is doing
and `main_radio` which one the Pi's traffic really uses (the lowest route
metric), never by its name: the numbers can swap at a restart. With two,
the other is the standby: another way in, on an address of its own.

With one radio joining a network ends the hotspot, so a phone on the
hotspot loses the connection. Joining therefore runs in the
background after the request has been answered, and if it fails the Pi
goes back to automatic (a known network if in range, else the hotspot) so
the user can reconnect and see what went wrong.

The autocue service needs permission to change networking: see the
polkit rule in pi/install.sh.
"""

from __future__ import annotations

import asyncio
import logging
import re
import shutil
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import aiohttp

logger = logging.getLogger(__name__)

HOTSPOT = "autocue-hotspot"
LINK = "autocue-link"     # the Pi's own network on a second Wi-Fi adapter, if one is fitted
IFACE = "wlan0"           # the radio when nothing says which: the built-in one, where the hotspot is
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


@dataclass
class Radio:
    """One Wi-Fi adapter: what it is joined to, and how its traffic goes out."""
    device: str
    connection: str = ""        # the saved entry in use, which need not be the network's name
    address: str = ""
    gateway: str = ""
    metric: int = 1 << 30       # of its way out: the lowest is the one used
    mac: str = ""
    ap: bool = False            # what is in use is a network of the Pi's own, by whatever name it was saved

    @property
    def own(self) -> bool:
        """Running a network of the Pi's own."""
        return self.ap or self.connection in (HOTSPOT, LINK)

    @property
    def joined(self) -> bool:
        """On someone's Wi-Fi, rather than running a network of the Pi's own."""
        return bool(self.connection and self.address) and not self.own


def parse_radios(out: str, kind: str = "wifi") -> list[Radio]:
    """The Wi-Fi adapters in `nmcli -t -f ... device show` (or, with "ethernet", the sockets for a cable)."""
    found: list[Radio] = []
    kinds: dict[str, str] = {}
    for line in out.splitlines():
        key, _, value = line.partition(":")
        value = value.replace("\\:", ":").strip()
        if key == "GENERAL.DEVICE":
            found.append(Radio(value))
        elif found:
            r = found[-1]
            if key == "GENERAL.TYPE":
                kinds[r.device] = value
            elif key == "GENERAL.HWADDR":
                r.mac = value.upper()
            elif key == "GENERAL.CONNECTION":
                r.connection = value
            elif key.startswith("IP4.ADDRESS") and not r.address:
                r.address = value.split("/")[0]
            elif key == "IP4.GATEWAY":
                r.gateway = value
            elif key.startswith("IP4.ROUTE") and "dst = 0.0.0.0/0" in value:
                way = re.search(r"mt = (\d+)", value)
                if way:
                    r.metric = min(r.metric, int(way[1]))
    return [r for r in found if kinds.get(r.device) == kind]


async def device_list(run: Runner) -> str:
    """Every network device and what it is doing, for `parse_radios`."""
    code, out, _ = await run("-t", "-f", "GENERAL.DEVICE,GENERAL.TYPE,GENERAL.HWADDR,GENERAL.CONNECTION,IP4.ADDRESS,IP4.GATEWAY,IP4.ROUTE",
                             "device", "show")
    return out if code == 0 else ""


async def radios(run: Runner, out: str | None = None) -> list[Radio]:
    found = parse_radios(await device_list(run) if out is None else out)
    for r in found:
        # A network with no way out may be one the Pi runs itself, set up by hand under another name
        if r.joined and not r.gateway:
            _, mode, _ = await run("-g", "802-11-wireless.mode", "connection", "show", "id", r.connection)
            r.ap = mode.strip() == "ap"
    return found


def main_radio(found: list[Radio]) -> Radio:
    """The adapter the Pi's traffic uses; with none on a Wi-Fi, the one that has the hotspot or would have it."""
    joined = sorted((r for r in found if r.joined), key=lambda r: (r.metric, r.device))
    if joined:
        return joined[0]
    return next((r for r in found if r.connection == HOTSPOT), None) or next((r for r in found if r.ap), None) \
        or next((r for r in found if r.device == IFACE), None) \
        or next(iter(found), Radio(IFACE))


def standby_radio(found: list[Radio]) -> Radio | None:
    """The other adapter, while it is on a Wi-Fi too."""
    main = main_radio(found)
    return next((r for r in sorted(found, key=lambda r: r.metric) if r.joined and r is not main), None)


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
        self._next_try, self._failed = 0.0, 0       # see tidy
        self.pick: Callable[[list[Radio]], Radio | None] = lambda found: None     # the adapter the person chose for the internet (netjobs.py)

    def _unavailable(self) -> dict[str, Any]:
        return {"available": False, "message": "Wi-Fi settings only work on the Pi"}

    async def _ok(self, *args: str) -> str:
        code, out, err = await self.run(*args)
        if code != 0:
            raise WiFiError(_nm_error(err or out))
        return out

    # ------------------------------------------------------------ reading

    async def name(self, device: str = "") -> str:
        """The network the Pi has joined ("" if none), or that one adapter has: each has a list of its own."""
        if not self.available:
            return ""
        device = device or main_radio(await radios(self.run)).device
        _code, out, _ = await self.run("-t", "-f", "ACTIVE,SSID", "device", "wifi", "list", "ifname", device, "--rescan", "no")
        return next((f[1] for line in out.splitlines() if len(f := split_terse(line)) >= 2 and f[0] == "yes"), "")

    async def status(self) -> dict[str, Any]:
        """Current connection, saved networks and the last join attempt."""
        if not self.available:
            return self._unavailable()
        found = await radios(self.run)
        main, other = main_radio(found), standby_radio(found)
        connection = main.connection if main.connection != LINK else ""
        hotspot = connection == HOTSPOT or main.ap
        ssid = await self.name(main.device) if connection and not hotspot else ""
        return {
            "available": True,
            "connection": connection,
            "ssid": ssid or (connection if connection and not hotspot else ""),
            "address": main.address if connection else "",
            "standby": {"ssid": await self.name(other.device), "address": other.address} if other else None,
            "hotspot": hotspot,
            "hotspotOn": any(r.connection == HOTSPOT or r.ap for r in found),     # it can be, on the other adapter, while the Pi is on Wi-Fi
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
        if code != 0 or not any(split_terse(line)[:1] == [LINK] and split_terse(line)[1:2] not in ([], [""])
                                for line in out.splitlines()):
            return None
        _, ssid, _ = await self.run("-g", "802-11-wireless.ssid", "connection", "show", LINK)
        _, address, _ = await self.run("-g", "IP4.ADDRESS", "connection", "show", LINK)
        return {"ssid": ssid.strip() or "Autocue", "address": address.strip().split("/")[0].split("|")[0].strip()}

    async def _hotspot_ssid(self) -> str:
        code, out, _ = await self.run("-g", "802-11-wireless.ssid", "connection", "show", HOTSPOT)
        return out.strip() if code == 0 else ""

    async def entries(self) -> list[dict[str, Any]]:
        """
        Every saved entry for someone's Wi-Fi. One network can have
        several, each for one adapter or one band: {name, ssid, band, mac,
        device, priority, auto}.
        """
        code, out, _ = await self.run("-t", "-f", "NAME,TYPE", "connection", "show")
        found: list[dict[str, Any]] = []
        for line in out.splitlines() if code == 0 else []:
            f = split_terse(line)
            if len(f) < 2 or f[1] != "802-11-wireless" or f[0] in (HOTSPOT, LINK):
                continue
            _, said, _ = await self.run("-t", "-f", "802-11-wireless.ssid,802-11-wireless.band,802-11-wireless.mac-address,"
                                        "connection.interface-name,connection.autoconnect,connection.autoconnect-priority,802-11-wireless.mode",
                                        "connection", "show", "id", f[0])
            about = {k: v.replace("\\:", ":").strip() for k, _, v in (x.partition(":") for x in said.splitlines())}
            if about.get("802-11-wireless.mode") == "ap":       # a network of the Pi's own, by another name
                continue
            priority = about.get("connection.autoconnect-priority", "")
            found.append({"name": f[0], "ssid": about.get("802-11-wireless.ssid") or f[0], "band": about.get("802-11-wireless.band", ""),
                          "mac": about.get("802-11-wireless.mac-address", "").upper(), "device": about.get("connection.interface-name", ""),
                          "priority": int(priority) if priority.lstrip("-").isdigit() else 0, "auto": about.get("connection.autoconnect") != "no"})
        return found

    @staticmethod
    def suits(entry: dict[str, Any], radio: Radio) -> bool:
        """Whether an entry may be used on this adapter."""
        return entry["mac"] in ("", radio.mac) and entry["device"] in ("", radio.device)

    async def saved(self) -> list[str]:
        """Saved Wi-Fi networks, each once however many entries it has (not the Pi's own)."""
        return sorted({e["ssid"] for e in await self.entries()}, key=str.lower)

    async def scan(self) -> list[dict[str, Any]]:
        """Networks in range, strongest first, one entry per name."""
        if not self.available:
            return []
        # An adapter that runs a network of the Pi's own is never told to scan: it
        # would leave everyone on it, cameras included, to go and listen, and some
        # drivers don't come back. What it already knows is read (and the user can
        # type a name).
        asked = "IN-USE,SSID,SIGNAL,SECURITY"
        out = ""
        for radio in await radios(self.run) or [Radio(IFACE)]:
            look = ("-t", "-f", asked, "device", "wifi", "list", "ifname", radio.device, "--rescan")
            code, said, _ = await self.run(*look, "no" if radio.connection in (HOTSPOT, LINK) else "yes")
            if code != 0:
                code, said, _ = await self.run(*look, "no")
            out += said + "\n" if code == 0 else ""
        best: dict[str, dict[str, Any]] = {}
        hotspot_ssid = await self._hotspot_ssid()
        ours = await self.name()            # two adapters can be on two networks: "in use" is the main one's
        for line in out.splitlines():
            f = split_terse(line)
            if len(f) < 4 or not f[1] or f[1] == hotspot_ssid:
                continue
            try:
                signal = int(f[2])
            except ValueError:
                signal = 0
            net = {"ssid": f[1], "signal": signal,
                   "secure": f[3] not in ("", "--"), "inUse": f[1] == ours}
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

    def _joiner(self, found: list[Radio]) -> Radio:
        """The adapter to join a network with: the one chosen for it, and not one that runs the hotspot if another can."""
        main = main_radio(found)
        return self.pick(found) or (main if main.joined else next((r for r in found if not r.own), main))

    async def _join(self, ssid: str, password: str, hidden: bool) -> None:
        # Give the reply time to reach the phone before the radio switches
        await asyncio.sleep(1.5)
        found = await radios(self.run)
        radio, second = self._joiner(found), len(found) > 1
        entries = [e for e in await self.entries() if e["ssid"] == ssid]
        made = f"{ssid} (new)" if entries else ssid
        try:
            if radio.joined and await self.name(radio.device) == ssid:
                # Nothing to do, and joining again could only break what works
                self.last_result = {"ssid": ssid, "ok": True, "time": time.time(), "message": f"Already on {ssid}"}
                return
            if entries and not password:
                mine = sorted((e for e in entries if self.suits(e, radio)), key=lambda e: -e["priority"])
                if not mine:
                    raise WiFiError("it is saved for the other adapter only: give its password")
                for n, e in enumerate(mine, 1):         # 5 GHz first, then the backup
                    try:
                        await self._ok("--wait", str(CONNECT_WAIT), "connection", "up", "id", e["name"], "ifname", radio.device)
                        break
                    except WiFiError:
                        if n == len(mine):
                            raise
            else:
                args = ["--wait", str(CONNECT_WAIT), "device", "wifi", "connect", ssid, "ifname", radio.device]
                if entries:
                    args += ["name", made]
                if password:
                    args += ["password", password]
                if hidden:
                    args += ["hidden", "yes"]
                await self._ok(*args)
                # Known networks win over the hotspot, as the installer sets up; and this adapter stays the main one
                await self.run("connection", "modify", "id", made, "connection.autoconnect-priority", KNOWN_PRIORITY,
                               *(("ipv4.route-metric", "100", "ipv6.route-metric", "100") if second else ()))
                if entries:
                    # The new password works, so the entries that were there take it and stay as they are otherwise
                    for e in entries:
                        await self.run("connection", "modify", "id", e["name"], "802-11-wireless-security.psk", password)
                    if any(self.suits(e, radio) for e in entries):
                        await self.run("connection", "modify", "id", made, "connection.autoconnect", "no")
            self.last_result = {"ssid": ssid, "ok": True, "time": time.time(),
                                "message": f"Joined {ssid}"}
            logger.info("Wi-Fi: joined %s", ssid)
        except WiFiError as e:
            self.last_result = {"ssid": ssid, "ok": False, "time": time.time(),
                                "message": f"Couldn't join {ssid}: {e}"}
            logger.warning("Wi-Fi: couldn't join %s: %s", ssid, e)
            if not entries or password:
                # Don't keep an entry with a wrong password; the ones that were there are untouched
                await self.run("connection", "delete", "id", made)
            await self._automatic(device=radio.device)
        finally:
            self.busy = False

    async def forget(self, name: str) -> None:
        if not self.available:
            raise WiFiError("Wi-Fi settings only work on the Pi")
        entries = [e for e in await self.entries() if e["ssid"] == name]
        if not entries:
            raise WiFiError("Not a saved network")
        using = {r.connection for r in await radios(self.run)}
        if any(e["name"] in using for e in entries):
            raise WiFiError(f"The prompter is using {name} now. Join another network first")
        for e in entries:
            await self._ok("connection", "delete", "id", e["name"])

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

    async def _automatic(self, drop_hotspot: bool = False, device: str = "") -> None:
        """A known network if one is in range, otherwise the hotspot."""
        if not device:
            found = await radios(self.run)
            device = next((r.device for r in found if r.connection == HOTSPOT), "") or main_radio(found).device
        if drop_hotspot:
            await self.run("connection", "down", HOTSPOT)
        # A radio that has just stopped being a hotspot sees nothing for a
        # few seconds: one look is not enough. Several, further apart, and
        # the hotspot again only if no known network turned up in any of them.
        for wait in self.RETRIES:
            await self.run("device", "wifi", "rescan")
            await asyncio.sleep(wait)
            code, _, _ = await self.run("--wait", "20", "device", "connect", device)
            if code == 0:
                return
        if any(r.joined or r.own for r in await radios(self.run)):
            return          # the other adapter is on a network, or is the hotspot: the Pi can be reached, and the hotspot could take that away
        await self.run("connection", "up", HOTSPOT)

    # ------------------------------------------------------ putting it right

    WAITS = (5 * 60, 15 * 60, 60 * 60)      # between tries, longer each time one fails: the router is not to be hammered

    async def tidy(self, clients: Callable[[str], Awaitable[int | None]]) -> str:
        """
        Called now and then while nothing is being read, recorded or sent.
        Puts right what NetworkManager leaves as it fell: an adapter that
        went to 2.4 GHz though 5 GHz is back, and a standby that became a
        hotspot nobody asked for while the other adapter is on Wi-Fi.
        Returns what was done ("" for nothing).
        """
        now = time.monotonic()
        if not self.available or self.busy or now < self._next_try:
            return ""
        found = await radios(self.run)
        main, done = main_radio(found), None
        if not main.joined:
            return ""
        spot = next((r for r in found if r.connection == HOTSPOT), None)
        self.busy = True
        try:
            if spot is not None:
                _, wanted, _ = await self.run("-g", "connection.autoconnect-priority", "connection", "show", HOTSPOT)
                if wanted.strip() == "-10" and await clients(spot.device) == 0:
                    code, _, _ = await self.run("--wait", "20", "device", "connect", spot.device)
                    if code != 0:
                        await self.run("connection", "up", HOTSPOT)
                    done = ("The standby is back on Wi-Fi", code == 0)
            elif standby_radio(found) is not None:       # with no other way in it stays where it is
                done = await self._to_five(main)
        finally:
            self.busy = False
        if done is None:
            return ""
        what, ok = done
        self._failed = 0 if ok else min(self._failed + 1, len(self.WAITS))
        self._next_try = now + self.WAITS[max(0, self._failed - 1)]
        (logger.info if ok else logger.warning)("Wi-Fi: %s%s", "" if ok else "didn't work: ", what)
        return what if ok else ""

    async def _to_five(self, main: Radio) -> tuple[str, bool] | None:
        """Back to the 5 GHz entry, if the network has one for this adapter and it is on the 2.4 GHz one."""
        entries = await self.entries()
        here = next((e for e in entries if e["name"] == main.connection), None)
        if here is None or here["band"] == "a":
            return None
        five = next((e for e in entries if e["band"] == "a" and e["ssid"] == here["ssid"] and e["auto"] and self.suits(e, main)), None)
        if five is None:
            return None
        await self.run("device", "wifi", "rescan", "ifname", main.device)
        await asyncio.sleep(4)
        _, out, _ = await self.run("-t", "-f", "SSID,FREQ", "device", "wifi", "list", "ifname", main.device, "--rescan", "no")
        seen = [split_terse(line) for line in out.splitlines()]
        if not any(len(f) >= 2 and f[0] == here["ssid"] and int(f[1].split()[0]) >= 4900 for f in seen if len(f) >= 2 and f[1][:1].isdigit()):
            return "5 GHz is not in range", False
        code, _, _ = await self.run("--wait", str(CONNECT_WAIT), "connection", "up", "id", five["name"], "ifname", main.device)
        if code != 0:
            await self.run("--wait", str(CONNECT_WAIT), "connection", "up", "id", here["name"], "ifname", main.device)
        return "back to 5 GHz", code == 0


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
