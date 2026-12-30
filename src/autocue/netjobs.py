"""
What each network device on the Pi does, chosen by the person (29 Dec 2026).

A USB Wi-Fi adapter, the Pi's own Wi-Fi: each is the hotspot, on the
internet, or off. One hotspot and one way to the internet, so a job taken
from the other device leaves it this one's old job. The hotspot is one saved
entry with one name and password, whichever device runs it, so cameras and
phones join again by themselves.

A change can cut off whoever makes it. It is therefore tried first: unless
somebody presses Keep it within two minutes all of it goes back, also when
the prompter was restarted in between (network.json says what to go back to).

After filming the adapter, the faster of the two, can be lent to an upload:
once the clips are copied and nobody has been at the controls for a while it takes the internet and the Pi's own Wi-Fi the
hotspot, and they change back when all is sent.

nmcli does the work, through wifi.py. A device is known by where it is
plugged in ("usb", "own") and never by wlan0 or wlan1: those can swap.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import secrets
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from .safefile import write_safely
from .wifi import (
    CONNECT_WAIT,
    HOTSPOT,
    LINK,
    Radio,
    WiFi,
    WiFiError,
    device_list,
    main_radio,
    parse_radios,
    radios,
    split_terse,
)

logger = logging.getLogger(__name__)

HOT, NET, SPARE, OFF = "hot", "net", "spare", "off"
JOBS = {HOT: "Hotspot", NET: "Internet", SPARE: "Spare", OFF: "Off"}
KEEP = 120              # seconds to press Keep it
RETRIES = (4, 6, 10)    # seconds to look again: a device that has just stopped being the hotspot sees nothing at first
BANDS = {"2.4": "bg", "5": "a"}
FIELDS = ("802-11-wireless.mac-address", "connection.interface-name", "802-11-wireless.band", "802-11-wireless.channel",
          "connection.autoconnect", "connection.autoconnect-priority")

Choice = dict[str, Any]     # {"jobs": {device: job}, "wifi": the network's name, "band": "2.4" or "5"}


def on_usb(device: str) -> bool:
    """Whether a network device is plugged into a USB port."""
    return "/usb" in os.path.realpath(f"/sys/class/net/{device}/device")


def real_mac(device: str) -> str:
    """The address a Wi-Fi device was made with. While it is off nmcli gives a made-up one ("" if it can't be told)."""
    try:
        return Path(f"/sys/class/net/{device}/phy80211/macaddress").read_text(encoding="ascii").strip().upper()
    except OSError:
        return ""


def job_of(radio: Radio, found: list[Radio], entry: str = "") -> str:
    """What a device does. With no known Wi-Fi in range the Pi's own chip starts a hotspot by itself: beside the real one (`entry`) that is no job."""
    if radio.own:
        return HOT if radio.connection == entry else OFF
    return OFF if not radio.joined else NET if radio is main_radio(found) else SPARE


def shift(jobs: dict[str, str], device: str, job: str) -> dict[str, str]:
    """Who does what once `device` does `job`: whoever had the job takes this one's old one."""
    new, had = {**jobs, device: job}, jobs.get(device, OFF)
    for other in jobs:
        if other != device and job != OFF and jobs[other] == job:
            new[other] = had if had != OFF else NET if job == HOT else OFF
    if NET not in new.values() and SPARE in new.values():
        new[next(d for d, j in new.items() if j == SPARE)] = NET
    return new


def has(jobs: dict[str, str], job: str) -> str:
    """The device that does it ("" if none)."""
    return next((d for d, j in jobs.items() if j == job), "")


def name_of(device: str) -> str:
    number = device.lstrip("abcdefghijklmnopqrstuvwxyz")
    return ("USB Wi-Fi adapter" if device.startswith("usb") else "The Pi's own Wi-Fi") + (f" {number}" if number else "")


class NetJobs:
    """
    Args:
        wifi: runs nmcli, and joins networks
        clients: how many are on a device's own network (None if that can't be told)
        notes: where the choice is kept
        busy: why the network must be left alone now ("" if it needn't)
        pause: called before a change: stops an upload, which goes on afterwards
        changed: called when a change is over
    """

    def __init__(self, wifi: WiFi, clients: Callable[[str], Awaitable[int | None]], notes: Path, busy: Callable[[], str] | None = None,
                 usb: Callable[[str], bool] = on_usb, mac: Callable[[str], str] = real_mac, clock: Callable[[], float] = time.monotonic) -> None:
        self.wifi, self.clients, self.notes = wifi, clients, notes
        self.busy = busy or (lambda: "")
        self.usb, self.mac, self.clock = usb, mac, clock
        self.pause: Callable[[], Awaitable[None]] | None = None
        self.changed: Callable[[], None] = lambda: None
        self.phase = ""             # "doing" while it changes, "try" until it is kept
        self.until = 0.0
        self.note = ""
        self._undoes: dict[str, Any] | None = None      # what to go back to: {"now": Choice, "saved": {entry: fields}}
        self._task: asyncio.Task[None] | None = None
        self._idle = 0              # looks at the uploads in a row with nothing to send
        self._no_lending = False    # it didn't work this time: not again until the next upload
        self._next_mend = 0.0
        self.data: dict[str, Any] = {}
        with contextlib.suppress(OSError, ValueError):
            data = json.loads(notes.read_text(encoding="utf-8"))
            self.data = data if isinstance(data, dict) else {}
        wifi.pick = self._pick

    # ------------------------------------------------------------ what there is

    @property
    def kept(self) -> Choice | None:
        return self.data.get("kept")

    @property
    def lending(self) -> bool:
        """Whether an upload has the adapter when the clips are copied."""
        return self.data.get("after", True) is not False

    def _save(self) -> None:
        with contextlib.suppress(OSError):
            write_safely(self.notes, json.dumps(self.data, indent=1))

    def _named(self, found: list[Radio]) -> dict[str, Radio]:
        """The Wi-Fi devices by where they are plugged in, the adapter first."""
        out: dict[str, Radio] = {}
        for usb, name in ((True, "usb"), (False, "own")):
            some = sorted((r for r in found if self.usb(r.device) is usb), key=lambda r: self.mac(r.device) or r.mac)
            out.update({name + (str(n) if n > 1 else ""): r for n, r in enumerate(some, 1)})
        return out

    async def devices(self) -> dict[str, Radio]:
        return self._named(await radios(self.wifi.run))

    def _pick(self, found: list[Radio]) -> Radio | None:
        """The device chosen for the internet: a network is joined with that one."""
        return self._named(found).get(has((self.kept or {}).get("jobs", {}), NET))

    async def _get(self, field: str, entry: str) -> str:
        code, out, _ = await self.wifi.run("-g", field, "connection", "show", "id", entry)
        return out.strip().replace("\\:", ":") if code == 0 else ""

    async def _own_entries(self) -> list[str]:
        """Every saved entry that is a network of the Pi's own."""
        code, out, _ = await self.wifi.run("-t", "-f", "NAME,TYPE", "connection", "show")
        names = [f[0] for line in out.splitlines() if code == 0 and len(f := split_terse(line)) >= 2 and f[1] == "802-11-wireless"]
        return [n for n in names if n in (HOTSPOT, LINK) or await self._get("802-11-wireless.mode", n) == "ap"]

    async def _hotspot(self, found: dict[str, Radio]) -> str:
        """The hotspot's entry: the one that is on, the one last used here, or whichever there is ("" for none)."""
        on = [r.connection for r in found.values() if r.own]
        if on:
            return next((n for n in on if n == self.data.get("hotspot")), on[0])
        there = await self._own_entries()
        return next((n for n in (self.data.get("hotspot"), LINK, HOTSPOT) if n in there), "") or next(iter(there), "")

    async def now(self, found: dict[str, Radio], entry: str) -> Choice:
        radios_ = list(found.values())
        net = next((r for r in radios_ if job_of(r, radios_, entry) == NET), None)
        return {"jobs": {d: job_of(r, radios_, entry) for d, r in found.items()}, "wifi": await self.wifi.name(net.device) if net else "",
                "band": "5" if entry and await self._get("802-11-wireless.band", entry) == "a" else "2.4"}

    async def _band(self, device: str) -> str:
        """The band of the Wi-Fi a device has joined: "2.4", "5" or "" if that can't be told."""
        _, out, _ = await self.wifi.run("-t", "-f", "ACTIVE,FREQ", "device", "wifi", "list", "ifname", device, "--rescan", "no")
        freq = next((f[1].split()[0] for line in out.splitlines() if len(f := split_terse(line)) >= 2 and f[0] == "yes" and f[1]), "")
        return ("5" if int(freq) >= 4900 else "2.4") if freq.isdigit() else ""

    @staticmethod
    def clash(hotspot: str, internet: str) -> str:
        """
        Two radios an inch apart on one band drown each other out. Measured on the real Pi, both on 2.4 GHz: 0.1 to 0.7 Mbit/s,
        and fast again with the internet on 5 GHz.
        """
        if not hotspot or hotspot != internet:
            return ""
        return f"The hotspot and the internet are both on {hotspot} GHz, which makes the internet very slow. " \
            + ("A 5 GHz Wi-Fi for the internet fixes it." if hotspot == "2.4" else "Put one of them on 2.4 GHz.")

    async def _address(self, entry: str, found: dict[str, Radio]) -> str:
        on = next((r.address for r in found.values() if r.own and r.address and r.connection == entry), "")
        said = on or await self._get("ipv4.addresses", entry)
        return said.split("/")[0].split(",")[0].strip() or "10.42.0.1"

    def reached_by(self, address: str, found: dict[str, Radio]) -> str:
        """The device a phone at this address comes in by ("" if by none of them)."""
        net = address.rpartition(".")[0]
        return next((d for d, r in found.items() if net and r.address.rpartition(".")[0] == net), "")

    async def state(self, address: str = "") -> dict[str, Any]:
        """All the Network page shows. `address`: of whoever asks."""
        if not self.wifi.available:
            return {"available": False, "message": "The network can only be chosen on the Pi"}
        out = await device_list(self.wifi.run)
        found = self._named(await radios(self.wifi.run, out))
        entry = await self._hotspot(found)
        now = await self.now(found, entry)
        cable = next((r for r in parse_radios(out, "ethernet") if r.device.startswith("e") and r.address), None)
        online = await self.wifi.internet() if has(now["jobs"], NET) or cable else False
        devices = []
        for d, r in found.items():
            job = now["jobs"][d]
            count = await self.clients(r.device) if job == HOT else None
            say = f"Hotspot, {now['band']} GHz" + ("" if count is None else f", {count} joined") if job == HOT \
                else f"Internet, on {now['wifi'] or r.connection}" if job == NET else f"Also on {await self.wifi.name(r.device) or r.connection}" if job == SPARE \
                else "A second hotspot, as no known Wi-Fi is in range" if r.own else "Off"
            devices.append({"id": d, "name": name_of(d), "job": job, "say": say, "joined": count})
        kept = (self.kept or {}).get("jobs", {})
        hot, net = has(now["jobs"], HOT), has(now["jobs"], NET)
        return {
            "clash": self.clash(now["band"], await self._band(found[net].device)) if hot and net else "",
            "available": True, "devices": devices, "band": now["band"], "wifi": now["wifi"], "internet": online,
            "cable": {"in": cable is not None, "say": ("Internet" if online and not has(now["jobs"], NET) else "Plugged in") if cable else "Not plugged in"},
            "hotspot": {"on": bool(has(now["jobs"], HOT)), "name": await self._get("802-11-wireless.ssid", entry) if entry else "PiPrompter",
                        "address": await self._address(entry, found) if entry else "10.42.0.1"},
            "saved": await self.wifi.saved(), "after": self.lending, "lent": bool(self.data.get("lent")),
            # The adapter that ran the hotspot is out: it has stopped
            "missing": bool(has(kept, HOT)) and has(kept, HOT) not in found and not has(now["jobs"], HOT) and bool(found),
            "phase": self.phase, "left": self.left(), "note": self.note, "busy": self.busy(),
            "here": self.reached_by(address, found) if address else "",
        }

    def left(self) -> int:
        """Seconds until it goes back by itself."""
        return max(0, round(self.until - self.clock())) if self.phase == "try" else 0

    async def join_facts(self) -> dict[str, str]:
        """What to type into a phone or camera to join the hotspot."""
        found = await self.devices()
        entry = await self._hotspot(found)
        if not entry:
            return {"name": "", "password": "", "address": ""}
        _, word, _ = await self.wifi.run("-s", "-g", "802-11-wireless-security.psk", "connection", "show", "id", entry)
        return {"name": await self._get("802-11-wireless.ssid", entry), "password": word.strip().replace("\\:", ":"), "address": await self._address(entry, found)}

    # ------------------------------------------------------------ what would change

    def _wanted(self, now: Choice, ask: dict[str, Any], found: dict[str, Radio]) -> Choice:
        """The choice a press asks for: {device, job}, {wifi} or {band}."""
        want = {**now, "jobs": dict(now["jobs"])}
        if ask.get("device") is not None:
            if ask["device"] not in found or ask.get("job") not in (HOT, NET, OFF):
                raise WiFiError("That device isn't there any more")
            want["jobs"] = shift(now["jobs"], ask["device"], ask["job"])
        if ask.get("band") is not None:
            if ask["band"] not in BANDS:
                raise WiFiError("There is no such band")
            want["band"] = ask["band"]
        if ask.get("wifi") is not None:
            want["wifi"] = str(ask["wifi"])
        return want

    async def plan(self, ask: dict[str, Any], address: str = "", screen: bool = False) -> dict[str, Any]:
        """What a press would change, before anything is: {title, changes, warnings, allowed}. `screen`: asked on the prompter's own."""
        found = await self.devices()
        now = await self.now(found, await self._hotspot(found))
        want = self._wanted(now, ask, found)
        if ask.get("wifi") is not None and want["wifi"] not in await self.wifi.saved():
            raise WiFiError("Join that network once first, with its password")
        a, b = now["jobs"], want["jobs"]
        h0, h1, n0, n1 = has(a, HOT), has(b, HOT), has(a, NET), has(b, NET)
        here = "" if screen else self.reached_by(address, found)
        # A cable is another way in, and to the internet
        cable = any(r.device.startswith("e") and r.address for r in parse_radios(await device_list(self.wifi.run), "ethernet"))
        stuck = not h1 and not n1 and not cable
        moves = bool(h0 and h1) and (h0 != h1 or want["band"] != now["band"])
        out: list[dict[str, Any]] = []

        def add(text: str, bad: bool = False) -> None:
            out.append({"text": text, "bad": bad})

        count = await self.clients(found[h0].device) if h0 else 0
        who = "Whatever is on the hotspot" if count is None else "The one device on the hotspot" if count == 1 else f"The {count} devices on the hotspot"
        if stuck:
            add("The Pi will be off every network. Only this screen and its controller will still work." if screen
                else "This would cut off every phone, tablet and camera, and the one you're holding too.", True)
            if not screen:
                add("You can only do this one on the prompter's own screen.")
        else:
            back = f"http://{(found[n1].address if n1 and b[n1] == a[n1] and want['wifi'] == now['wifi'] else '') or 'autocue.local'}:8000/remote"
            if h0 and not h1:
                if here == h0:
                    add("The device you're holding is on the hotspot, so it will be cut off.", True)
                elif count != 0:
                    add(f"{who} will be cut off.", True)
                if n1:
                    add(f"To get back in, join {want['wifi'] or 'the same Wi-Fi as the Pi'} and open {back}.")
            if moves:
                if here == h0:
                    add("The device you're holding is on the hotspot, so it will drop off for a moment.", True)
                elif count != 0:
                    add(f"{who} will drop off for a moment.", True)
                add("The name and password stay the same, so everything should join again by itself.")
                if h0.startswith("usb") and h1.startswith("own"):
                    add("The hotspot won't reach as far from the Pi's own Wi-Fi.")
            if h1 and want["band"] == "5" and (now["band"] != "5" or not h0):
                add("Cameras that only have 2.4 GHz, such as the A7 III, won't find it.", True)
            if h1 and n1 and n1 == n0 and want["wifi"] == now["wifi"] and (h1 != h0 or want["band"] != now["band"]):
                slow = self.clash(want["band"], await self._band(found[n1].device))
                if slow:
                    add(slow.replace(" are both", " will both be"), True)
            if here and here != h0 and (b[here] != a[here] or want["wifi"] != now["wifi"]) and {a[here], b[here]} != {NET, SPARE}:
                add("The device you're holding reaches the Pi over " + (now["wifi"] or "that Wi-Fi") + ", so it may be cut off.", True)
                if h1:
                    add("If it is, join the Pi's hotspot. How to join the hotspot has its name and password.")
            if n0 and not n1 and not cable:
                add("Uploads and Claude stop until the internet is back.", True)
            elif n0 and n1 and (n0 != n1 or want["wifi"] != now["wifi"]):
                add("Uploads stop for a moment, then carry on.")
        changes = [{"name": name_of(d), "was": JOBS[a[d]], "to": JOBS[b[d]]} for d in a if a[d] != b[d]]
        if want["band"] != now["band"]:
            changes.append({"name": "Hotspot", "was": f"{now['band']} GHz", "to": f"{want['band']} GHz"})
        if want["wifi"] != now["wifi"]:
            changes.append({"name": "Internet", "was": now["wifi"] or "None", "to": want["wifi"]})
        title = "Turn everything off?" if stuck else "Swap the two round?" if h0 and h1 and h0 != h1 and n0 and n1 and n0 != n1 \
            else "Turn the hotspot off?" if h0 and not h1 else "Move the hotspot?" if h0 and h1 and h0 != h1 \
            else "Turn the hotspot on?" if h1 and not h0 else "Turn the internet off?" if n0 and not n1 else "Change to this?"
        return {"title": title, "changes": changes, "warnings": out, "allowed": bool(changes) and (screen or not stuck), "stuck": stuck,
                "drops": bool(here) and (b[here] != a[here] or here == h0 and moves), "why": self.busy()}

    # ------------------------------------------------------------ changing it

    def _may(self) -> None:
        if not self.wifi.available:
            raise WiFiError("The network can only be chosen on the Pi")
        if self.phase == "doing" or self.wifi.busy:
            raise WiFiError("The network is changing already: wait a moment")
        if self.busy():
            raise WiFiError(self.busy())

    async def attempt(self, ask: dict[str, Any], address: str = "", screen: bool = False) -> None:
        """Make the change, to be kept or not. Answers first: whoever asks may be on what it ends."""
        self._may()
        if self.phase == "try":
            raise WiFiError("Keep the last change first, or go back")
        planned = await self.plan(ask, address, screen)
        if not planned["changes"]:
            raise WiFiError("It is like that already")
        if not planned["allowed"]:
            raise WiFiError("That can only be done on the prompter's own screen")
        found = await self.devices()
        entry = await self._hotspot(found)
        now = await self.now(found, entry)
        want = self._wanted(now, ask, found)
        if has(want["jobs"], NET) and not want["wifi"] and not await self.wifi.saved():
            raise WiFiError("The Pi has no Wi-Fi saved yet. Join one first")
        self._may()                 # the looking took a moment
        self._begin()
        self._task = asyncio.create_task(self._try(now, want))

    def _begin(self) -> None:
        self.phase, self.note, self.wifi.busy = "doing", "", True

    def _end(self, phase: str = "", note: str = "") -> None:
        self.phase, self.note, self.wifi.busy = phase, note, False
        self.changed()

    async def _try(self, now: Choice, want: Choice) -> None:
        """One change, and back again at once if it fails."""
        await asyncio.sleep(1.5)
        try:
            await self._remember(now)
            if self.pause is not None:
                await self.pause()
            await self._apply(now, want)
        except Exception as e:
            logger.warning("Network: couldn't change it: %s", e)
            await self._revert(f"That didn't work ({e}), so it went back to how it was." if isinstance(e, WiFiError) else "That didn't work, so it went back to how it was.")
            return
        self.until = self.clock() + KEEP
        self._end("try")

    async def _remember(self, now: Choice) -> None:
        """Written down before anything is touched: a power cut in the middle goes back too."""
        saved = {n: {f: await self._get(f, n) for f in FIELDS} for n in await self._own_entries()}
        self._undoes = {"now": now, "saved": saved}
        self.data["undo"] = self._undoes
        self._save()

    def keep(self) -> None:
        if self.phase != "try":
            raise WiFiError("There is nothing to keep: it went back to how it was" if not self.phase else "Wait until it has changed")
        self.phase, self._undoes = "", None
        self.data.pop("undo", None)
        self.data.pop("lent", None)
        self.data["kept"] = self.data.pop("trying", None)
        self.note = "Kept."
        self._save()
        self.changed()

    async def back(self, note: str = "Back to how it was.") -> None:
        if self.phase != "try":
            raise WiFiError("There is nothing to go back from")
        self._begin()
        self._task = asyncio.create_task(self._back(note))

    async def _back(self, note: str) -> None:
        await asyncio.sleep(1.5)
        await self._revert(note)

    async def _revert(self, note: str) -> None:
        undo = self._undoes or self.data.get("undo")
        try:
            if undo:
                found = await self.devices()
                was = undo["now"]
                now = await self.now(found, await self._hotspot(found))
                try:
                    await self._apply(now, {**was, "jobs": {d: was["jobs"].get(d, OFF) for d in found}})
                finally:
                    # The entries exactly as they were, also what isn't chosen here
                    for name, fields in undo["saved"].items():
                        await self._set(name, fields)
        except Exception as e:
            logger.warning("Network: couldn't put it back: %s", e)
            note = "It couldn't all be put back. Look at what each device does now."
            with contextlib.suppress(Exception):
                await self._way_in()
        self._undoes = None
        self.data.pop("undo", None)
        self.data.pop("trying", None)
        self._save()
        self._end("", note)

    async def _way_in(self) -> None:
        """With nothing on at all, the hotspot: somebody has to be able to reach the Pi."""
        found = await self.devices()
        if found and not any(r.joined or r.own for r in found.values()):
            entry = await self._hotspot(found)
            r = found.get("own") or next(iter(found.values()))
            await self._bind(entry, r, "2.4")
            await self.wifi.run("--wait", str(CONNECT_WAIT), "connection", "up", "id", entry, "ifname", r.device)

    async def _set(self, entry: str, fields: dict[str, str]) -> None:
        await self.wifi._ok("connection", "modify", "id", entry, *(x for pair in fields.items() for x in pair))

    async def _bind(self, entry: str, radio: Radio, band: str) -> None:
        """The hotspot's entry for one device, by what it was made with, so it finds it after a restart whichever number it gets."""
        mac = self.mac(radio.device)
        moved = await self._get("802-11-wireless.band", entry) not in (BANDS[band], *([""] if band == "2.4" else []))
        await self._set(entry, {"802-11-wireless.mac-address": mac, "connection.interface-name": "" if mac else radio.device,
                                **({"802-11-wireless.channel": "0"} if moved else {}), "802-11-wireless.band": BANDS[band],
                                **({"802-11-wireless.channel": "36"} if moved and band == "5" else {}),
                                "connection.autoconnect": "yes", "connection.autoconnect-priority": "100"})

    async def _make(self) -> str:
        """A hotspot for a Pi that has none saved."""
        letters = "abcdefghjkmnpqrstuvwxyz23456789"
        word = "-".join("".join(secrets.choice(letters) for _ in range(4)) for _ in range(3))
        await self.wifi._ok("connection", "add", "type", "wifi", "con-name", HOTSPOT, "ifname", "*", "autoconnect", "no", "ssid", "PiPrompter",
                            "802-11-wireless.mode", "ap", "802-11-wireless.band", "bg", "ipv4.method", "shared", "ipv4.addresses", "10.42.0.1/24",
                            "ipv6.method", "disabled", "802-11-wireless-security.key-mgmt", "wpa-psk", "802-11-wireless-security.proto", "rsn",
                            "802-11-wireless-security.psk", word)
        return HOTSPOT

    async def _apply(self, now: Choice, want: Choice) -> None:
        """From one choice to the other: first whatever must let go, then the hotspot, as people wait for it, then the internet."""
        self.data["trying"] = want
        self._save()
        found = await self.devices()
        a, b = now["jobs"], want["jobs"]
        entry = await self._hotspot(found)
        hot, net = has(b, HOT), has(b, NET)
        if hot and not entry:
            entry = await self._make()
        if entry:
            self.data["hotspot"] = entry        # the same one again when it is turned off now and on another day
        joins = {NET, SPARE}
        fresh = {d for d in found if a.get(d) != b.get(d) and not {a.get(d), b.get(d)} <= joins}
        if want["band"] != now["band"] and hot:
            fresh.add(hot)
        for d in fresh:
            if found[d].connection:
                await self.wifi.run("device", "disconnect", found[d].device)
        for other in await self._own_entries():
            if other != entry:                  # or a second hotspot comes up by itself after a restart
                await self._set(other, {"connection.autoconnect": "no"})
        if hot:
            if hot in fresh:
                await self._bind(entry, found[hot], want["band"])
                await self._up(entry, found[hot], "the hotspot couldn't be started")
        elif entry:
            # Off. With the internet wanted, the Pi's own one stays what it was: the way in where no known Wi-Fi is in range
            last = entry == HOTSPOT and bool(net)
            mac = self.mac(found[net].device) if last else ""
            await self._set(entry, {"connection.autoconnect": "yes", "connection.autoconnect-priority": "-10", "802-11-wireless.mac-address": mac,
                                    "connection.interface-name": "" if mac else found[net].device} if last else {"connection.autoconnect": "no"})
        if net:
            r = found[net]
            if net in fresh or (want["wifi"] and want["wifi"] != now["wifi"]):
                await self._join(r, want["wifi"], want["band"] if hot else "")
            if SPARE in b.values():
                await self.wifi.run("device", "modify", r.device, "ipv4.route-metric", "50")     # of two on a Wi-Fi, this is the one used
        for d in fresh:
            if b[d] == SPARE:                   # only another way in: it may fail
                with contextlib.suppress(WiFiError):
                    await self._join(found[d], want["wifi"])

    async def _up(self, entry: str, radio: Radio, why: str) -> None:
        for n, wait in enumerate((0, *RETRIES[:2])):
            await asyncio.sleep(wait)
            code, _, _ = await self.wifi.run("--wait", str(CONNECT_WAIT), "connection", "up", "id", entry, "ifname", radio.device)
            if code == 0:
                return
            logger.info("Network: %s didn't come up, try %d", entry, n + 1)
        raise WiFiError(why)

    async def _join(self, radio: Radio, ssid: str, hotspot: str = "") -> None:
        """
        Onto a saved network with this device: one saved for the other device only is copied for it. Of several entries, first
        the ones that keep off the hotspot's band.
        """
        mac = self.mac(radio.device) or radio.mac
        mine: list[str] = []
        if ssid:
            entries = sorted((e for e in await self.wifi.entries() if e["ssid"] == ssid), key=lambda e: (bool(hotspot) and e["band"] == BANDS[hotspot], -e["priority"]))
            mine = [e["name"] for e in entries if WiFi.suits(e, Radio(radio.device, mac=mac))]
            if not mine and entries:
                copy = f"{ssid} ({radio.device})"
                await self.wifi._ok("connection", "clone", "id", entries[0]["name"], copy)
                await self._set(copy, {"802-11-wireless.mac-address": mac, "connection.interface-name": "", "802-11-wireless.band": ""})
                mine = [copy]
        for wait in RETRIES:
            await self.wifi.run("device", "wifi", "rescan", "ifname", radio.device)
            await asyncio.sleep(wait)
            for name in mine:
                code, _, _ = await self.wifi.run("--wait", str(CONNECT_WAIT), "connection", "up", "id", name, "ifname", radio.device)
                if code == 0:
                    return
            if not ssid:
                code, _, _ = await self.wifi.run("--wait", "20", "device", "connect", radio.device)
                if code == 0:
                    return
        raise WiFiError(f"couldn't join {ssid}" if ssid else "no saved Wi-Fi is in range")

    # ------------------------------------------------------------ by itself

    async def start(self) -> None:
        """After a restart: a change nobody kept goes back, and a device that was switched off is off again."""
        if not self.wifi.available:
            return
        if self.data.get("undo"):
            self._begin()
            await self._revert("The prompter restarted before Keep it was pressed, so the network went back to how it was.")
            return
        off = {d for d, j in (self.kept or {}).get("jobs", {}).items() if j == OFF}
        for d, r in (await self.devices()).items() if off else ():
            if d in off and r.connection:
                await self.wifi.run("device", "disconnect", r.device)

    async def tick(self) -> None:
        """Often: back once the two minutes are over. Never in the middle of a take: whoever records has a network that works."""
        if self.phase == "try" and self.clock() >= self.until and not self.busy():
            await self.back("Nobody pressed Keep it, so it went back to how it was.")

    async def mend(self) -> bool:
        """While nothing is going on: the hotspot back on the device it was given, if that was unplugged and is in again."""
        kept = self.kept
        if not kept or self.phase or self.wifi.busy or self.data.get("lent") or self.clock() < self._next_mend:
            return False
        found = await self.devices()
        hot = has(kept["jobs"], HOT)
        if hot not in found or found[hot].own:
            return False
        self.wifi.busy = True
        try:
            entry = self.data.get("hotspot") or await self._hotspot(found)      # not the one the Pi's own chip started meanwhile
            await self._bind(entry, found[hot], kept.get("band", "2.4"))
            await self._up(entry, found[hot], "the hotspot couldn't be started")
        except WiFiError as e:
            logger.warning("Network: %s", e)
            self._next_mend = self.clock() + 5 * 60
            return False
        finally:
            self.wifi.busy = False
        self.note = "The hotspot is back on."
        return True

    def lend(self, on: bool) -> None:
        self.data["after"] = on
        self._save()

    async def uploads(self, sending: bool, copying: bool) -> bool:
        """
        Now and then while nothing is going on: the adapter to the upload once the clips are copied, and back when all is
        sent. True when something was changed.
        """
        lent = self.data.get("lent")
        self._idle = 0 if sending else self._idle + 1
        if not sending:
            self._no_lending = False
        if self.phase or self.wifi.busy or (not lent and (not self.lending or not sending or copying or self._no_lending)):
            return False
        if lent and (self._idle < 3 and self.lending):
            return False
        found = await self.devices()
        now = await self.now(found, await self._hotspot(found))
        if lent:
            if set(lent["jobs"]) - set(found):
                return False                    # the adapter is out: nothing to go back to
            want = {**lent, "wifi": now["wifi"] or lent["wifi"]}
        else:
            if now["jobs"].get("usb") != HOT or now["jobs"].get("own") != NET:
                return False
            want = {**now, "jobs": shift(now["jobs"], "usb", NET)}
        self._begin()
        try:
            await self._remember(now)
            if self.pause is not None:
                await self.pause()
            self.data["lent"] = None if lent else now
            await self._apply(now, want)
        except Exception as e:
            logger.warning("Network: couldn't change it for the upload: %s", e)
            self._no_lending = True
            self.data["lent"] = lent
            await self._revert("The adapter couldn't be used for the upload, so everything stayed as it was.")
            return False
        self._undoes = None
        self.data.pop("undo", None)
        self.data.pop("trying", None)
        self._save()
        self._end("", "All sent, so the hotspot is back on the adapter." if lent else "Uploading on the adapter. The hotspot is on the Pi's own Wi-Fi until it's done.")
        return True

    def joining(self) -> None:
        """A network is being joined by hand: the device it is joined with has the internet from now on."""
        jobs = (self.kept or {}).get("jobs", {})
        if jobs and not has(jobs, NET):
            free = next((d for d, j in jobs.items() if j != HOT), "")
            if free:
                jobs[free] = NET
                self._save()

    def forget(self) -> None:
        """Back to automatic (the older hotspot switch): nothing is held to any more."""
        for k in ("kept", "lent"):
            self.data.pop(k, None)
        self._save()
