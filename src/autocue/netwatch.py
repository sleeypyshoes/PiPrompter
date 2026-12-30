"""
The Wi-Fi indicator: how the Pi's connection is doing, for both screens.

Shown next to the batteries (the user's request, 2026-12-21): the network,
the band (5 GHz or 2.4 GHz), the signal, whether the internet answers and
how many pings to the router are lost. The loss is what showed the Pi's
trouble on 2.4 GHz (a quarter of packets lost with a strong signal), which
the signal alone never would.

Everything here is light: nmcli reads what NetworkManager already knows
(no rescan), four pings to the router every 15 s, the internet check once
a minute. `NetWatch.run` sends `{"type": "net", ...}` to the screens when
something they show changes.
"""

from __future__ import annotations

import asyncio
import re
import shutil
import time
from collections import deque
from collections.abc import Awaitable, Callable
from typing import Any

from .wifi import (
    HOTSPOT,
    LINK,
    Radio,
    has_internet,
    main_radio,
    radios,
    run_nmcli,
    split_terse,
    standby_radio,
)

Runner = Callable[..., Awaitable[tuple[int, str, str]]]
Broadcast = Callable[[dict[str, Any]], Awaitable[None]]

EVERY = 10              # seconds between readings
PING_EVERY = 15         # seconds between rounds of pings
PINGS = 4               # pings a round
ROUNDS = 4              # rounds kept: about the last minute
INTERNET_EVERY = 60     # seconds between internet checks
WEAK = 40               # signal (NetworkManager's 0 to 100) under this is weak
LOSSY = 10              # percent of pings lost at or over this is a poor link


def bars(signal: int | None) -> int:
    """Four bars, as phones show them, from NetworkManager's 0 to 100."""
    if not signal:
        return 0
    return 4 if signal >= 75 else 3 if signal >= 50 else 2 if signal >= 30 else 1


def band(freq: int | None) -> str:
    """'5' or '2.4' (or '6'), from the frequency in MHz."""
    if not freq:
        return ""
    return "6" if freq >= 5925 else "5" if freq >= 4900 else "2.4"


def _number(text: str) -> int | None:
    m = re.search(r"\d+", text or "")
    return int(m.group()) if m else None


def parse_ping(out: str) -> tuple[int, int, float | None]:
    """(sent, received, average ms) from `ping -q` output."""
    m = re.search(r"(\d+) packets transmitted, (\d+) (?:packets )?received", out)
    if not m:
        return 0, 0, None
    rtt = re.search(r"= [\d.]+/([\d.]+)/", out)
    return int(m.group(1)), int(m.group(2)), float(rtt.group(1)) if rtt else None


async def run_ping(host: str, count: int = PINGS) -> str:
    """Ping the router quietly; the output, or '' when ping is not there."""
    if not shutil.which("ping"):
        return ""
    proc = await asyncio.create_subprocess_exec(
        "ping", "-c", str(count), "-i", "0.25", "-W", "1", "-q", host,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), count + 4)
    except asyncio.TimeoutError:
        proc.kill()
        return ""
    return out.decode(errors="replace")


class NetWatch:
    """Reads the connection now and then and tells the screens."""

    def __init__(self, broadcast: Broadcast | None = None, run: Runner | None = None,
                 ping: Callable[[str], Awaitable[str]] | None = None,
                 internet: Callable[[], Awaitable[bool]] | None = None,
                 available: bool | None = None, clock: Callable[[], float] = time.monotonic) -> None:
        self.broadcast = broadcast
        self.nmcli = run or run_nmcli
        self.ping = ping or run_ping
        self.internet = internet or has_internet
        self.available = shutil.which("nmcli") is not None if available is None else available
        self.clock = clock
        self.rounds: deque[tuple[int, int, float | None]] = deque(maxlen=ROUNDS)
        self.online: bool | None = None
        self._pinged = -1e9
        self._checked = -1e9
        self._way = ("", "")
        self.last: dict[str, Any] = {"available": False}

    # ---------------------------------------------------------- reading

    async def _standby(self, other: Radio | None) -> dict[str, Any] | None:
        """The second adapter, while it is on a Wi-Fi too: shown apart, as the traffic doesn't use it."""
        if other is None:
            return None
        radio, _ = await self._radio(other.device)
        return {"band": band((radio or {}).get("freq")), "address": other.address}

    async def _radio(self, device: str) -> tuple[dict[str, Any] | None, bool]:
        """The network joined (name, frequency, channel, signal, rate) and whether 5 GHz of it is in range."""
        code, out, _ = await self.nmcli("-t", "-f", "ACTIVE,SSID,FREQ,CHAN,SIGNAL,RATE", "device", "wifi", "list",
                                      "ifname", device, "--rescan", "no")
        if code != 0:
            return None, False
        rows = [split_terse(line) for line in out.splitlines()]
        rows = [r for r in rows if len(r) >= 6]
        joined = next((r for r in rows if r[0] == "yes"), None)
        if not joined:
            return None, False
        on = {"ssid": joined[1], "freq": _number(joined[2]), "channel": _number(joined[3]),
              "signal": _number(joined[4]), "rate": _number(joined[5])}
        five = any(r[1] == on["ssid"] and (_number(r[2]) or 0) >= 4900 for r in rows if r[1])
        return on, five

    async def _link_clients(self) -> int | None:
        """Phones and cameras on the second adapter's own network, while it is up."""
        code, out, _ = await self.nmcli("-t", "-f", "NAME,DEVICE", "connection", "show", "--active")
        device = ""
        for line in out.splitlines() if code == 0 else []:
            f = split_terse(line)
            if len(f) >= 2 and f[0] == LINK:
                device = f[1]
        return await self.clients(device)

    @staticmethod
    async def clients(device: str) -> int | None:
        """How many are on a network of the Pi's own; None if that can't be told."""
        iw = shutil.which("iw") or ("/usr/sbin/iw" if shutil.which("/usr/sbin/iw") else "")
        if not device or not iw:
            return None
        proc = await asyncio.create_subprocess_exec(iw, "dev", device, "station", "dump",
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        try:
            out_b, _ = await asyncio.wait_for(proc.communicate(), 5)
        except asyncio.TimeoutError:
            proc.kill()
            return None
        return out_b.decode(errors="replace").count("Station ")

    def loss(self) -> int | None:
        """Percent of pings to the router lost over about the last minute."""
        sent = sum(r[0] for r in self.rounds)
        if not sent:
            return None
        return round(100 * (sent - sum(r[1] for r in self.rounds)) / sent)

    def ms(self) -> int | None:
        times = [r[2] for r in self.rounds if r[2] is not None]
        return round(sum(times) / len(times)) if times else None

    async def read(self) -> dict[str, Any]:
        """One reading: what the screens show."""
        if not self.available:
            self.last = {"available": False}
            return self.last
        now = self.clock()
        found = await radios(self.nmcli)
        main, other = main_radio(found), standby_radio(found)
        connection, gateway = main.connection if main.connection != LINK else "", main.gateway
        hotspot = connection == HOTSPOT or main.ap
        radio, five = (None, False) if hotspot or not connection else await self._radio(main.device)
        if (main.device, gateway) != self._way:           # another router, or the same one through the other adapter
            self.rounds.clear()
            self._way = (main.device, gateway)
            self._checked = -1e9
        if gateway and not hotspot and now - self._pinged >= PING_EVERY:
            self._pinged = now
            self.rounds.append(parse_ping(await self.ping(gateway)))
        if not connection or hotspot:
            self.online = False
        elif now - self._checked >= INTERNET_EVERY:
            self._checked = now
            self.online = await self.internet()
        loss = self.loss() if connection and not hotspot else None
        state = {
            "available": True,
            "connected": bool(connection) and not hotspot,
            "hotspot": hotspot,
            "ssid": (radio or {}).get("ssid") or ("" if hotspot else connection),
            "band": band((radio or {}).get("freq")),
            "freq": (radio or {}).get("freq"),
            "channel": (radio or {}).get("channel"),
            "signal": (radio or {}).get("signal"),
            "bars": bars((radio or {}).get("signal")),
            "rate": (radio or {}).get("rate"),
            "internet": self.online,
            "loss": loss,
            "ms": self.ms() if loss is not None else None,
            "fiveInRange": bool(radio) and band(radio.get("freq")) == "2.4" and five,
            "linkClients": await self._link_clients(),
            "address": main.address if connection and not hotspot else "",
            "standby": await self._standby(other),
        }
        state["level"], state["note"] = self.judge(state)
        self.last = state
        return state

    @staticmethod
    def judge(s: dict[str, Any]) -> tuple[str, str]:
        """'' (fine), 'low' (amber) or 'critical' (red), and a few words saying why."""
        if s["hotspot"]:
            return "", "On its own hotspot"
        if not s["connected"]:
            return "critical", "No Wi-Fi"
        if s["loss"] is not None and s["loss"] >= LOSSY:
            return "low", f"Losing {s['loss']}% of packets"
        if s["signal"] is not None and s["signal"] < WEAK:
            return "low", "Weak signal"
        if s["internet"] is False:
            return "low", "No internet"
        if s["fiveInRange"]:
            return "", "On 2.4 GHz; 5 GHz is in range"
        return "", ""

    # --------------------------------------------------------- watching

    @staticmethod
    def _shown(s: dict[str, Any]) -> dict[str, Any]:
        """What a change is judged on: the ping time wobbles by itself, so it alone sends nothing."""
        return {k: v for k, v in s.items() if k != "ms"}

    async def run(self) -> None:
        sent: dict[str, Any] | None = None
        while True:
            try:
                state = await self.read()
                if self.broadcast and (sent is None or self._shown(state) != self._shown(sent)):
                    await self.broadcast({"type": "net", **state})
                    sent = state
            except asyncio.CancelledError:
                raise
            except Exception as e:      # never let a reading stop the watch
                print(f"[NET] Couldn't read the connection: {e}")
            await asyncio.sleep(EVERY)
