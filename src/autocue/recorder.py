"""
Rolling cameras when the prompter starts, and cutting when it stops.

Recording is optional and off by default. A recorder is a backend with
four calls (connect, roll, cut, state); `off` does nothing and `sony_ble`
drives up to three Sony cameras over Bluetooth, as the RMT-P1BT remote
does. Other backends (a mixer, another make of camera) need only the
same four calls and a line in BACKENDS.

The Sony protocol is not documented by Sony. The codes here are the
community's, from coral/freemote, Greg Leeds ("Reverse Engineering Sony
Camera Bluetooth") and Hypoxic ("Sony Camera BLE Control Interface"):

- Service 8000FF00-FF00-FFFF-FFFF-FFFFFFFFFFFF. Buttons are written to
  its characteristic FF01; the camera notifies its state on FF02.
- Record is a button: 01 0F is the press and 01 0E the release (Leeds
  saw 01 0E alone toggle). It toggles, so what was sent says nothing of
  whether the camera is recording.
- FF02 notifies 02 D5 20 when recording starts and 02 D5 00 when it
  stops (freemote only: not confirmed on an A7 IV until tried).

So the camera's own notification is the only thing believed. Nothing is
shown as recording until the camera says so.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

logger = logging.getLogger(__name__)

SERVICE = "8000ff00-ff00-ffff-ffff-ffffffffffff"
SONY = 0x012D                       # Bluetooth company id, in the advertisement
RECORD_DOWN = bytes([0x01, 0x0F])
RECORD_UP = bytes([0x01, 0x0E])
STATUS_RECORDING = 0xD5             # 02 D5 20 recording, 02 D5 00 stopped
MAX_CAMERAS = 3
ADDRESS = re.compile(r"^[0-9A-F]{2}(:[0-9A-F]{2}){5}$")

Log = Callable[[str, str], None]                    # camera name, event
Changed = Callable[[], Awaitable[None]]


class Recorder(Protocol):
    """What the prompter needs of anything that records."""
    name: str

    async def connect(self) -> None: ...
    async def roll(self) -> list[str]: ...          # start every device; the names that did not confirm
    async def cut(self) -> list[str]: ...           # stop every device; the names that did not confirm
    async def close(self) -> None: ...
    def state(self) -> dict[str, Any]: ...


class Off:
    """No recorder: the prompter rolls nothing."""
    name = "off"

    async def connect(self) -> None:
        return None

    async def roll(self) -> list[str]:
        return []

    async def cut(self) -> list[str]:
        return []

    async def close(self) -> None:
        return None

    def state(self) -> dict[str, Any]:
        return {"backend": "off", "cameras": [], "recording": False, "problem": ""}


# ------------------------------------------------------------------ Sony

def parse_status(data: bytes) -> bool | None:
    """A notification from FF02: True recording, False stopped, None if it is about something else."""
    if len(data) >= 3 and data[0] == 0x02 and data[1] == STATUS_RECORDING:
        return bool(data[2] & 0x20)
    return None


def parse_advert(data: bytes) -> dict[str, Any] | None:
    """
    Sony's part of an advertisement (after the company id): None unless
    it is a camera, else its model code and whether it is open to pairing.
    Layout: 03 00 (camera), 64 (protocol), 00, two letters of model code,
    then tags of three bytes; tag 22 carries the flags, 0x40 = pairing.
    """
    if len(data) < 6 or data[0] != 0x03 or data[1] != 0x00:
        return None
    model = bytes(data[4:6]).decode("ascii", "replace")
    pairing: bool | None = None
    for i in range(6, len(data) - 1):
        if data[i] == 0x22:
            pairing = bool(data[i + 1] & 0x40)
            break
    return {"model": model, "pairing": pairing}


class Link(Protocol):
    """One camera's Bluetooth connection (BleakLink for real, a fake in the tests)."""

    async def connect(self, on_status: Callable[[bytes], None], on_drop: Callable[[], None]) -> None: ...
    async def write(self, data: bytes) -> None: ...
    async def disconnect(self) -> None: ...


class BleakLink:
    """A camera over BlueZ, with bleak. The camera must be paired already."""

    def __init__(self, address: str) -> None:
        self.address = address
        self.client: Any = None
        self.command: Any = None
        self.with_response = True

    async def connect(self, on_status: Callable[[bytes], None], on_drop: Callable[[], None]) -> None:
        from bleak import BleakClient      # only needed once a camera is in use
        self.client = BleakClient(self.address, disconnected_callback=lambda _c: on_drop())
        await self.client.connect(timeout=12.0)
        service = self.client.services.get_service(SERVICE)
        if service is None:
            raise RuntimeError("no remote control service: switch on Bluetooth Rmt Ctrl in the camera's menu")
        notify = None
        for ch in service.characteristics:      # found by their short numbers: the long form varies
            short = ch.uuid.lower()[4:8]
            if short == "ff01":
                self.command = ch
                self.with_response = "write" in ch.properties
            elif short == "ff02":
                notify = ch
        if self.command is None or notify is None:
            raise RuntimeError("the camera's remote control service has no FF01 or FF02")
        await self.client.start_notify(notify, lambda _ch, data: on_status(bytes(data)))

    async def write(self, data: bytes) -> None:
        await self.client.write_gatt_char(self.command, data, response=self.with_response)

    async def disconnect(self) -> None:
        if self.client is not None:
            try:
                await self.client.disconnect()
            except Exception:  # noqa: BLE001 - it is going away either way
                pass


async def scan(seconds: float = 6.0) -> list[dict[str, Any]]:
    """Sony cameras in range: name, address, model code and whether open to pairing."""
    from bleak import BleakScanner
    found = await BleakScanner.discover(timeout=seconds, return_adv=True)
    out = []
    for address, (device, advert) in found.items():
        about = parse_advert(bytes(advert.manufacturer_data.get(SONY, b"")))
        if about is None:
            continue
        out.append({"address": address.upper(), "name": advert.local_name or device.name or "Sony camera",
                    "signal": advert.rssi, **about})
    return sorted(out, key=lambda c: -(c["signal"] or -999))


async def _bluetoothctl(lines: list[tuple[str, tuple[str, ...], float]]) -> tuple[bool, str]:
    """
    One bluetoothctl session: each command is sent, then output is read
    until one of its markers shows or its time runs out. Pairing wants an
    agent in the same session, hence one session for the lot.
    Returns whether every marker was seen, and the output.
    """
    proc = await asyncio.create_subprocess_exec(
        "bluetoothctl", stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    assert proc.stdin is not None and proc.stdout is not None
    seen, ok = "", True
    try:
        for command, markers, wait in lines:
            proc.stdin.write((command + "\n").encode())
            await proc.stdin.drain()
            end = time.monotonic() + wait
            hit = not markers
            start = len(seen)
            while not hit and time.monotonic() < end:
                try:
                    chunk = await asyncio.wait_for(proc.stdout.read(4096), max(0.05, end - time.monotonic()))
                except asyncio.TimeoutError:
                    break
                if not chunk:
                    break
                seen += chunk.decode("utf-8", "replace")
                hit = any(m in seen[start:] for m in markers)
            if markers and not hit:
                ok = False
                break
            if any(bad in seen[start:] for bad in ("Failed to pair", "not available")):
                ok = False
                break
    finally:
        try:
            proc.stdin.write(b"scan off\nquit\n")
            await proc.stdin.drain()
            await asyncio.wait_for(proc.wait(), 3)
        except Exception:  # noqa: BLE001
            proc.kill()
    return ok, seen


async def pair(address: str) -> tuple[bool, str]:
    """
    Pair and trust a camera showing its pairing screen. As the Xbox
    controller taught: the agent must be in the same session as the pair.
    """
    if not ADDRESS.match(address):
        return False, "Not a Bluetooth address"
    ok, seen = await _bluetoothctl([
        ("agent NoInputNoOutput", (), 0),
        ("default-agent", (), 0),
        ("scan on", (address,), 15.0),
        (f"pair {address}", ("Pairing successful", "Failed to pair", "AlreadyExists"), 40.0),
        (f"trust {address}", ("trust succeeded", "Changing"), 5.0),
    ])
    if ok and ("Pairing successful" in seen or "AlreadyExists" in seen):
        return True, ""
    reason = next((line.strip() for line in reversed(seen.splitlines())
                   if "Failed" in line or "not available" in line), "")
    if address not in seen:
        reason = "The camera was not seen. Is it showing its pairing screen?"
    return False, re.sub(r"\x1b\[[0-9;]*m|\[[^\]]*\]#?\s*", "", reason) or "Pairing did not finish"


async def forget(address: str) -> None:
    if ADDRESS.match(address):
        await _bluetoothctl([(f"remove {address}", ("removed", "not available"), 5.0)])


class Camera:
    def __init__(self, name: str, address: str, link: Link) -> None:
        self.name, self.address, self.link = name, address, link
        self.connected = False
        self.recording: bool | None = None      # None: the camera has not said
        self.error = ""
        self.moved = asyncio.Event()            # set when the camera says anything about recording

    def public(self) -> dict[str, Any]:
        return {"name": self.name, "address": self.address, "connected": self.connected,
                "recording": self.recording, "error": self.error}


class SonyBle:
    """Up to three Sony cameras, rolled and cut together."""
    name = "sony_ble"

    def __init__(self, cameras: list[dict[str, Any]], log: Log, changed: Changed,
                 link: Callable[[str], Link] = BleakLink, press: str = "pair") -> None:
        self.cameras = [Camera(str(c.get("name") or "ABC"[i]), str(c["address"]).upper(), link(str(c["address"]).upper()))
                        for i, c in enumerate(cameras[:MAX_CAMERAS]) if c.get("address")]
        self.log, self.changed = log, changed
        self.press = press              # "pair": press and release; "single": 01 0E alone
        self.confirm = 5.0              # seconds for a camera to say it did as asked
        self.retry = 5.0                # seconds between tries to reach a camera
        self.problem = ""
        self._keepers: list[asyncio.Task[None]] = []
        self._closing = False

    # ---- staying connected

    async def connect(self) -> None:
        if not self._keepers:
            self._keepers = [asyncio.ensure_future(self._keep(c)) for c in self.cameras]

    async def _keep(self, camera: Camera) -> None:
        """Hold one camera's connection, coming back to it when it drops."""
        loop = asyncio.get_running_loop()
        while not self._closing:
            dropped = asyncio.Event()
            try:
                await camera.link.connect(
                    lambda data, c=camera: loop.call_soon_threadsafe(self._status, c, data),
                    lambda: loop.call_soon_threadsafe(dropped.set))
            except ImportError:
                camera.error = self.problem = "the bleak package isn't installed"
                await self.changed()
                return
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 - try again shortly
                if camera.error != (text := str(e) or type(e).__name__):
                    camera.error = text
                    await self.changed()
                await asyncio.sleep(self.retry)
                continue
            camera.connected, camera.error = True, ""
            self.log(camera.name, "connected")
            await self.changed()
            await dropped.wait()
            # Gone. Whether it is still recording is not known any more,
            # and on return record must not be sent blind: it is a toggle
            camera.connected, camera.recording = False, None
            self.log(camera.name, "disconnected")
            await self.changed()
            await asyncio.sleep(min(1.0, self.retry))

    def _status(self, camera: Camera, data: bytes) -> None:
        recording = parse_status(data)
        if recording is None:
            return
        was, camera.recording = camera.recording, recording
        camera.moved.set()
        if was is not recording:
            self.log(camera.name, "recording" if recording else "stopped")
            asyncio.ensure_future(self.changed())

    # ---- rolling and cutting

    async def _press(self, camera: Camera) -> None:
        if self.press == "single":
            await camera.link.write(RECORD_UP)
        else:
            await camera.link.write(RECORD_DOWN)
            await asyncio.sleep(0.08)
            await camera.link.write(RECORD_UP)

    async def _set(self, camera: Camera, want: bool) -> bool:
        """Get one camera recording (or stopped), going only by what it says."""
        if not camera.connected:
            camera.error = "not connected"
            return False
        if not want and camera.recording is None:
            return True     # never said it was recording: a press could only start it
        for _ in range(2):
            if camera.recording is want:
                break
            camera.moved.clear()
            try:
                self.log(camera.name, "roll_sent" if want else "stop_sent")
                await self._press(camera)
                await asyncio.wait_for(camera.moved.wait(), self.confirm)
            except asyncio.TimeoutError:
                break
            except Exception as e:  # noqa: BLE001
                camera.error = str(e) or type(e).__name__
                return False
            # It may have said the opposite (it was already rolling when
            # asked to roll): then the second press puts it right
        ok = camera.recording is want
        camera.error = "" if ok else ("did not start recording" if want else "did not stop recording")
        return ok

    async def _all(self, want: bool) -> list[str]:
        done = await asyncio.gather(*(self._set(c, want) for c in self.cameras))
        await self.changed()
        return [c.name for c, ok in zip(self.cameras, done) if not ok]

    async def roll(self) -> list[str]:
        return await self._all(True)

    async def cut(self) -> list[str]:
        return await self._all(False)

    async def close(self) -> None:
        self._closing = True
        for task in self._keepers:
            task.cancel()
        self._keepers = []
        for camera in self.cameras:
            await camera.link.disconnect()
            camera.connected = False

    def state(self) -> dict[str, Any]:
        cameras = [c.public() for c in self.cameras]
        return {"backend": self.name, "cameras": cameras, "problem": self.problem,
                # REC only when every camera has said so itself
                "recording": bool(cameras) and all(c["recording"] is True for c in cameras),
                "rolling": sum(1 for c in cameras if c["recording"] is True)}


BACKENDS = ("off", "sony_ble")


def make(settings: dict[str, Any] | None, log: Log, changed: Changed, **kwargs: Any) -> Recorder:
    """The recorder the settings ask for (`off` for anything unknown)."""
    settings = settings or {}
    if settings.get("backend") == "sony_ble":
        cameras = [c for c in settings.get("cameras") or [] if isinstance(c, dict)]
        return SonyBle(cameras, log, changed, press=str(settings.get("press") or "pair"), **kwargs)
    return Off()
