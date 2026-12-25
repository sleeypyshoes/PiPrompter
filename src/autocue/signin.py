"""One sign-in for every app of the suite on this computer: the devices that were let in, and the PIN.

Two files in the suite's shared folder, readable by this user only. ``devices.json`` has a row for each sign-in,
with a SHA-256 of the random token in that browser's ``gg_device`` cookie, never the token. ``pin.json`` has the PIN as
it is, since the apps show it. ``security.json`` says whether a device has to be let in at all: one switch for every app. A browser sends a cookie to every port of one address, so a device let in by one
app is in with all of them, and a device removed by one is out of all.

The PiPrompter and Multicam both have this file: a change in one belongs in the other too. The hub does the same in
Go (internal/suite/devices.go). No one is let in while devices.json is missing or damaged. Only a person at the
computer itself puts that right (``start``).
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from .safefile import locked

COOKIE = "gg_device"
COOKIE_AGE = 400 * 86400        # the longest a browser keeps one
PIN, DEVICES, SWITCH = "pin.json", "devices.json", "security.json"
# Who counts as being on the same network, when no one has to be let in. Not Tailscale's 100.64/10, nor any address of the internet
NEAR = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "127.0.0.0/8",
                                          "fc00::/7", "fe80::/10", "::1/128")]
FORWARDED = ("Forwarded", "X-Forwarded-For", "X-Forwarded-Host", "X-Real-IP")
# What only an app that has asked for a PIN or an Allow leaves behind: in the shared folder, and in the home folder
SIGNS = (PIN, DEVICES, "apps/piprompter.json", "apps/multicam.json")
HOME_SIGNS = (".config/multicam/config.json", ".multicam/config.json", ".autocue-camera-devices.json", ".autocue-session-key")
MOST = 50                       # sign-ins kept. Beyond that the one not seen for longest goes
REMOVED_MOST = 200
SEEN_EVERY = 3600 * 1000        # ms between two notes of when a device was last here
PIN_IS = re.compile(r"[0-9]{4,8}")
HASH = re.compile(r"[0-9a-f]{64}")


class NotReady(OSError):
    """The file can't be used, and it isn't this caller's to put right."""


def new_token() -> str:
    return secrets.token_urlsafe(32)


def new_pin() -> str:
    return f"{secrets.randbelow(10 ** 6):06d}"


def hash_of(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8", "replace")).hexdigest()


def now_ms() -> int:
    return round(time.time() * 1000)


def name_from(agent: str) -> str:
    """What to call a device that didn't say, from its browser's User-Agent."""
    agent = agent.lower()
    for sign, name in (("iphone", "iPhone"), ("ipad", "iPad"), ("android", "Android device"), ("windows", "Windows computer"),
                       ("macintosh", "Mac"), ("cros", "Chromebook"), ("linux", "Linux computer")):
        if sign in agent:
            return name
    return "Another device"


def near(remote: str | None, headers: Any) -> bool:
    """Asked from the same network, by the device itself: not from the internet, and not passed on for somebody else."""
    try:
        ip = ipaddress.ip_address((remote or "").split("%")[0])
    except ValueError:
        return False
    ip = getattr(ip, "ipv4_mapped", None) or ip
    return any(ip in net for net in NEAR) and not any(h in headers for h in FORWARDED)


def only_framed_by_us(host: str) -> str:
    """The Content-Security-Policy for a page that needs no sign-in: another website could show it in a frame and have
    somebody press its buttons unseen. The suite's apps are the same name on other ports."""
    name = re.fullmatch(r"([A-Za-z0-9.-]+)(:\d+)?", host or "")
    return "frame-ancestors 'self'" + (f" http://{name[1]}:*" if name else "")


def _good(row: Any) -> bool:
    return isinstance(row, dict) and isinstance(row.get("id"), str) and HASH.fullmatch(str(row.get("token_sha256"))) is not None


def _when(row: dict[str, Any], key: str) -> int:
    value = row.get(key)
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0


class SignIns:
    """``folder``: the suite's shared folder. None keeps everything in memory, for a demo."""

    def __init__(self, folder: Path | None):
        self.folder = folder
        self._memory: dict[str, dict[str, Any]] = {}
        self._kept: dict[str, tuple[Any, dict[str, Any] | None]] = {}      # file -> (which writing of it, what it says)

    # ----- the files ----------------------------------------------------------------
    def _sign(self, name: str) -> Any:
        """Changes with every writing of the file. None if there is none."""
        if self.folder is None:
            return id(self._memory[name]) if name in self._memory else None
        try:
            s = os.stat(self.folder / name)
        except FileNotFoundError:
            return None
        except OSError:
            return "unreadable"
        return s.st_ino, s.st_size, s.st_mtime_ns

    def _parse(self, name: str) -> dict[str, Any] | None:
        """What the file says; None if it is damaged or from a newer app. Raises OSError if it can't be read."""
        if self.folder is None:
            return self._memory[name]
        try:
            data = json.loads((self.folder / name).read_text(encoding="utf-8"))
        except ValueError:
            return None
        if not isinstance(data, dict) or data.get("version") != 1:
            return None
        good = {PIN: True, DEVICES: isinstance(data.get("devices"), list), SWITCH: isinstance(data.get("pin_required"), bool)}
        return data if good[name] else None

    @staticmethod
    def _newer(path: Path) -> bool:
        try:
            version = json.loads(path.read_text(encoding="utf-8")).get("version")
        except (OSError, ValueError, AttributeError):
            return False
        return isinstance(version, int) and version > 1

    def _read(self, name: str) -> dict[str, Any] | None:
        sign = self._sign(name)
        if sign is None:
            self._kept.pop(name, None)
            return None
        kept = self._kept.get(name)
        if kept and kept[0] == sign:
            return kept[1]
        for _ in range(3):
            try:
                data = self._parse(name)
            except FileNotFoundError:
                return None
            except OSError:             # Windows, while another app is putting a new one in its place
                time.sleep(0.01)
                continue
            self._kept[name] = sign, data
            return data
        return None

    def _change(self, name: str, change: Callable[[dict[str, Any]], None], start: bool = False) -> None:
        """Read, change and save under the suite's lock, keeping what isn't known here. ``start``: a missing or
        damaged file is begun again, instead of refused."""
        if self.folder is None:
            data = json.loads(json.dumps(self._memory.get(name) or {"version": 1, **({"devices": [], "removed": []} if name == DEVICES else {})}))
            change(data)
            self._memory[name] = data
            return
        self.folder.mkdir(parents=True, exist_ok=True)
        path = self.folder / name
        with locked(path):
            self._kept.pop(name, None)
            data = self._read(name)
            if data is None:
                if not start or self._newer(path):
                    raise NotReady(f"{name} is missing, damaged or from a newer app")
                data = {"version": 1, **({"devices": [], "removed": []} if name == DEVICES else {})}
            data = json.loads(json.dumps(data))         # what others are reading stays as it is
            change(data)
            part = path.with_name(f"{name}.{os.getpid()}.part")
            try:
                with contextlib.suppress(FileNotFoundError):
                    part.unlink()
                with os.fdopen(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
                    f.write(json.dumps(data, ensure_ascii=False, indent=1) + "\n")
                    f.flush()
                    os.fsync(f.fileno())
                for tries in range(20):
                    try:
                        os.replace(part, path)
                        break
                    except PermissionError:             # Windows: somebody is just reading it
                        if tries == 19:
                            raise
                        time.sleep(0.02)
            finally:
                with contextlib.suppress(OSError):
                    part.unlink()
            self._kept.pop(name, None)

    def sign(self) -> Any:
        """Changes when any of the files does, whoever changed it."""
        return self._sign(DEVICES), self._sign(PIN), self._sign(SWITCH)

    # ----- the switch -----------------------------------------------------------------
    def needed(self) -> bool:
        """Whether a device has to be let in. Yes while nobody has chosen, and if the file can't be read."""
        return (self._read(SWITCH) or {}).get("pin_required") is not False

    def need(self, on: bool) -> None:
        """Turn it on or off for every app here. On, there is a PIN, and whoever is on the list stays in."""
        if on:
            if self.pin() is None:
                self._change(PIN, lambda data: data.update(pin=new_pin()), start=True)
            if not self.ready():
                self._change(DEVICES, lambda data: None, start=True)
        self._change(SWITCH, lambda data: data.update(pin_required=on), start=True)

    def begin(self, home: Path, *own: Path) -> bool:
        """At an app's start, before it writes anything: off, on a computer where no app has asked for a PIN before.
        ``own``: what this app would have left here. With any sign of one, nothing is written and it stays as it was."""
        if self.folder is None or self._sign(SWITCH) is not None:
            return False
        if any(os.path.lexists(p) for p in (*(self.folder / n for n in SIGNS), *(home / n for n in HOME_SIGNS), *own)):
            return False
        try:
            self._change(SWITCH, lambda data: data.setdefault("pin_required", False) and None, start=True)
        except OSError:
            return False
        return True

    # ----- the PIN --------------------------------------------------------------------
    def has_pin_file(self) -> bool:
        return self._sign(PIN) is not None

    def pin(self) -> str | None:
        """The PIN. None if there is none, or its file is damaged: then nobody new gets in with one."""
        pin = (self._read(PIN) or {}).get("pin")
        return pin if isinstance(pin, str) and PIN_IS.fullmatch(pin) else None

    def pin_fits(self, given: str) -> bool:
        pin = self.pin()
        return pin is not None and hmac.compare_digest(str(given).strip().encode("utf-8", "replace"), pin.encode())

    def set_pin(self, pin: str, keep: Iterable[str] = ()) -> None:
        """Another PIN. Every device is signed out but those in ``keep``. Also puts missing and damaged files right."""
        if not PIN_IS.fullmatch(pin):
            raise ValueError("A PIN is 4 to 8 digits")
        stay = set(keep)

        def out(data: dict[str, Any]) -> None:
            data["devices"] = [d for d in data["devices"] if _good(d) and d["id"] in stay]
        self._change(DEVICES, out, start=True)          # first, so nobody who came in with the old PIN stays

        def put(data: dict[str, Any]) -> None:
            data.update(pin=pin, set_at=now_ms())
        self._change(PIN, put, start=True)

    # ----- the devices ----------------------------------------------------------------
    def ready(self) -> bool:
        return self._read(DEVICES) is not None

    def rows(self) -> list[dict[str, Any]]:
        return [d for d in (self._read(DEVICES) or {}).get("devices", []) if _good(d)]

    def removed(self) -> list[str]:
        gone = (self._read(DEVICES) or {}).get("removed")
        return [str(i) for i in gone] if isinstance(gone, list) else []

    def find(self, token: str) -> dict[str, Any] | None:
        return self.find_hash(hash_of(token)) if token else None

    def find_hash(self, mark: str) -> dict[str, Any] | None:
        found = None
        for d in self.rows():
            if hmac.compare_digest(d["token_sha256"], mark):
                found = d
        return found

    def shown(self) -> list[dict[str, Any]]:
        """For a screen: each device once, however many sign-ins it has, and no hashes."""
        out: dict[str, dict[str, Any]] = {}
        for d in self.rows():
            one = out.setdefault(d["id"], {"id": d["id"], "name": str(d.get("name") or "A device"), "via": str(d.get("via") or ""),
                                           "added": _when(d, "added"), "seen": 0})
            one["seen"] = max(one["seen"], _when(d, "seen"))
        return list(out.values())

    def add(self, mark: str, name: str, via: str, device_id: str = "", start: bool = False,
            instead: str = "", **more: Any) -> dict[str, Any]:
        """Let a device in, by the hash of its token. ``more`` goes in the row too. ``instead``: a word for a sort of
        sign-in a device has only one of, so that this one takes the place of its last."""
        now = now_ms()
        row = {"id": device_id or secrets.token_hex(6), "name": name, "token_sha256": mark, "via": via, "added": now, "seen": now, **more,
               **({"by": instead} if instead else {})}

        def put(data: dict[str, Any]) -> None:
            rows = [d for d in data["devices"] if not (_good(d) and (
                d["token_sha256"] == mark or (instead and d["id"] == row["id"] and d.get("by") == instead)))]
            while len(rows) >= MOST:
                rows.remove(min(rows, key=lambda d: _when(d, "seen") if _good(d) else -1))
            data["devices"] = [*rows, row]
            data["removed"] = [i for i in data.get("removed") or [] if i != row["id"]]
        self._change(DEVICES, put, start)
        return row

    def remove(self, device_id: str) -> bool:
        """Out, with every sign-in it has, until a person lets it in again."""
        if not any(d["id"] == device_id for d in self.rows()):
            return False

        def out(data: dict[str, Any]) -> None:
            data["devices"] = [d for d in data["devices"] if not (_good(d) and d["id"] == device_id)]
            data["removed"] = [*(i for i in data.get("removed") or [] if i != device_id), device_id][-REMOVED_MOST:]
        self._change(DEVICES, out)
        return True

    def edit(self, mark: str, **changes: Any) -> None:
        """Change one row. None takes a field out."""
        def put(data: dict[str, Any]) -> None:
            for d in data["devices"]:
                if _good(d) and d["token_sha256"] == mark:
                    d.update(changes)
                    for key in [k for k, v in changes.items() if v is None]:
                        del d[key]
        self._change(DEVICES, put)

    def here(self, row: dict[str, Any]) -> None:
        """This device was just used. Noted once an hour; not being able to is no reason to refuse it."""
        if abs(now_ms() - _when(row, "seen")) > SEEN_EVERY:
            with contextlib.suppress(OSError):
                self.edit(row["token_sha256"], seen=now_ms())

    # ----- moving in --------------------------------------------------------------------
    def move_in(self, rows: list[dict[str, Any]], removed: Iterable[str] = (), pin: str | None = None) -> None:
        """What an app kept for itself before it shared, once. Rows with an id that was removed stay out, unless a
        person said yes again afterwards (``again``), and so do those from before the PIN was last changed. The PIN
        moves only where there is none yet."""
        since, gone = _when(self._read(PIN) or {}, "set_at"), set(removed)

        def put(data: dict[str, Any]) -> None:
            out = gone | set(data.get("removed") or [])
            there = [d for d in data["devices"] if not (_good(d) and d["id"] in gone and not d.get("again"))]
            known = {d["token_sha256"] for d in there if _good(d)}
            data["devices"] = [*there, *(d for d in rows if _good(d) and d["token_sha256"] not in known and _when(d, "added") >= since
                                         and (d["id"] not in out or d.get("again")))][-MOST:]
            stay = {d["id"] for d in data["devices"] if _good(d)}
            data["removed"] = [*dict.fromkeys(i for i in [*(data.get("removed") or []), *removed] if i not in stay)][-REMOVED_MOST:]
        self._change(DEVICES, put, start=self._sign(DEVICES) is None)
        if pin and not self.has_pin_file():
            self._change(PIN, lambda data: data.setdefault("pin", pin) and None, start=True)
