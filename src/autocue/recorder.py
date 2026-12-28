"""
Rolling cameras when the prompter starts, and cutting when it stops.

Recording is optional and off by default. A recorder is a backend with
four calls (connect, roll, cut, state); `off` does nothing, `multicam`
rolls every camera of the multicam engine (its own program), and `sony_ble`
drives Sony cameras over Bluetooth, as many as its adapter keeps, as the RMT-P1BT remote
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
import contextlib
import logging
import os
import re
import shutil
import sys
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Protocol

logger = logging.getLogger(__name__)

SERVICE = "8000ff00-ff00-ffff-ffff-ffffffffffff"
SONY = 0x012D                       # Bluetooth company id, in the advertisement
RECORD_DOWN = bytes([0x01, 0x0F])
RECORD_UP = bytes([0x01, 0x0E])
STATUS_RECORDING = 0xD5             # 02 D5 20 recording, 02 D5 00 stopped
ADDRESS = re.compile(r"^[0-9A-F]{2}(:[0-9A-F]{2}){5}$")

Log = Callable[..., None]                           # camera name, event, then anything to keep with it (t=, file=)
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


def bluez_path(address: str, adapter: str = "hci0") -> str:
    """Where the Pi's Bluetooth (BlueZ) keeps a device it knows."""
    return f"/org/bluez/{adapter}/dev_{address.upper().replace(':', '_')}"


def bluez_device(address: str) -> Any:
    """A camera as the Pi's Bluetooth already knows it, to connect to without looking for it. None off the Pi."""
    if not sys.platform.startswith("linux"):
        return None
    from bleak.backends.device import BLEDevice
    return BLEDevice(address, None, {"path": bluez_path(address), "props": {}})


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
        from bleak import BleakClient  # only needed once a camera is in use
        from bleak.exc import BleakDeviceNotFoundError
        self.client = BleakClient(self.address, disconnected_callback=lambda _c: on_drop())
        try:
            await self.client.connect(timeout=12.0)
        except BleakDeviceNotFoundError:
            # Some cameras (the A7 III) link themselves to the Pi again as soon as they are paired, and a
            # camera that is linked no longer announces itself: looked for, it is "not found". The link
            # that is there is used, by the name the Pi's Bluetooth knows the camera by.
            known = bluez_device(self.address)
            if known is None:
                raise
            self.client = BleakClient(known, disconnected_callback=lambda _c: on_drop())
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
            with contextlib.suppress(Exception):    # it is going away either way
                await self.client.disconnect()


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


def letter(i: int) -> str:
    """What the camera with this number is called: A to Z, then AA, AB and so on."""
    return (letter(i // 26 - 1) if i >= 26 else "") + chr(65 + i % 26)


class SonyBle:
    """Sony cameras, rolled and cut together. No fixed number: the Bluetooth adapter sets the limit."""
    name = "sony_ble"

    def __init__(self, cameras: list[dict[str, Any]], log: Log, changed: Changed,
                 link: Callable[[str], Link] = BleakLink, press: str = "pair") -> None:
        self.cameras = [Camera(str(c.get("name") or letter(i)), str(c["address"]).upper(), link(str(c["address"]).upper()))
                        for i, c in enumerate(cameras) if c.get("address")]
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
                    # This connection's own flag: a drop told late must not end the next one
                    lambda dropped=dropped: loop.call_soon_threadsafe(dropped.set))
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
        return [c.name for c, ok in zip(self.cameras, done, strict=True) if not ok]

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


# ------------------------------------------------------------------ USB capture

USB = "USB"                         # the name of the camera on the cable, in the session and the edit
MIN_FREE = 2e9                      # bytes of card left below which nothing is recorded
NOT_CAMERAS = ("bcm2835", "rpi-", "unicam", "pispbe")      # the Pi's own video devices


def find_capture(sys: Path = Path("/sys/class/video4linux")) -> dict[str, str] | None:
    """The first camera on USB (one that streams as a webcam): its device, its name and its sound card if it has one."""
    try:
        nodes = sorted((n for n in sys.glob("video*") if n.name[5:].isdigit()), key=lambda n: int(n.name[5:]))
    except OSError:
        return None
    for node in nodes:
        try:
            name = (node / "name").read_text().strip()
            if (node / "index").read_text().strip() != "0" or name.lower().startswith(NOT_CAMERAS):
                continue
            device = (node / "device").resolve()
            if "usb" not in str(device):
                continue
            cards = sorted(device.parent.glob("*/sound/card*/id"))
            return {"video": f"/dev/{node.name}", "name": name, "sound": cards[0].read_text().strip() if cards else ""}
        except OSError:
            continue
    return None


SMALL = ["-vf", "fps=5,scale=480:-2", "-pix_fmt", "yuvj420p", "-q:v", "7", "-f", "mjpeg", "pipe:1"]     # the preview


def preview_command(found: dict[str, str]) -> list[str]:
    """ffmpeg: the camera's picture, small and a few times a second, as JPEGs on its output."""
    return ["ffmpeg", "-hide_banner", "-v", "error", "-nostdin", "-f", "v4l2", "-input_format", "nv12",
            "-i", found["video"], *SMALL]


async def _stop(proc: Any, wait: float = 3.0) -> None:
    if proc.returncode is None:
        try:
            proc.terminate()
        except (AttributeError, ProcessLookupError):
            proc.kill()
        try:
            await asyncio.wait_for(proc.wait(), wait)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()


class Preview:
    """
    What the camera on USB sees, for the remote: the latest small frame.
    Only one program can read the camera, so while the Pi records, the
    frames come from the recording itself (see UsbCapture); otherwise a
    small ffmpeg runs for as long as somebody is watching.
    """

    def __init__(self, find: Callable[[], dict[str, str] | None] = find_capture,
                 spawn: Callable[[list[str]], Awaitable[Any]] | None = None) -> None:
        self.find, self.spawn = find, spawn or _spawn
        self.idle = 10.0                # seconds with nobody asking before the camera is let go
        self.frame = b""
        self.at = 0.0
        self.wanted = 0.0
        self.held = False               # a recording has the camera
        self.problem = ""
        self._task: asyncio.Future[None] | None = None

    def want(self) -> None:
        """Somebody is watching: keep the frames coming."""
        self.wanted = time.monotonic()
        if not self.held and self._task is None:
            self._task = asyncio.ensure_future(self._run())

    def latest(self, fresh: float = 3.0) -> bytes | None:
        return self.frame if self.frame and time.monotonic() - self.at <= fresh else None

    async def read(self, stream: Any) -> None:
        """Take JPEGs off a stream as they come (each ends FF D9, which cannot occur inside one)."""
        data = b""
        while True:
            chunk = await stream.read(65536)
            if not chunk:
                break
            data += chunk
            while True:
                end = data.find(b"\xff\xd9")
                if end < 0:
                    break
                start = data.find(b"\xff\xd8")
                if 0 <= start < end:
                    self.frame, self.at, self.problem = data[start:end + 2], time.monotonic(), ""
                data = data[end + 2:]
            if len(data) > 4_000_000:
                data = b""

    async def _run(self) -> None:
        try:
            found = self.find()
            if found is None:
                self.problem = "No camera on USB"
                await asyncio.sleep(2.0)
                return
            proc = await self.spawn(preview_command(found))
            reader = asyncio.ensure_future(self.read(proc.stdout))
            began = time.monotonic()
            while proc.returncode is None and not self.held and time.monotonic() - self.wanted < self.idle:
                await asyncio.sleep(0.2)
            if proc.returncode is not None and self.at < began:
                self.problem = "No picture from the camera: is USB Streaming on, or is something else using it?"
                await asyncio.sleep(2.0)
            await _stop(proc)
            reader.cancel()
        except OSError:
            self.problem = "ffmpeg is not installed on the Pi"
        finally:
            self._task = None

    async def hold(self) -> None:
        """A recording wants the camera: let go of it, and wait until it is free."""
        self.held = True
        if self._task is not None:
            await asyncio.wait([self._task], timeout=5.0)

    def release(self) -> None:
        self.held = False
        if time.monotonic() - self.wanted < self.idle:
            self.want()


def capture_command(found: dict[str, str], target: Path, megabits: float, preview: bool = False) -> list[str]:
    """ffmpeg: the camera's picture through the Pi's own H.264 encoder, its sound as it comes, into one file."""
    args = ["ffmpeg", "-hide_banner", "-y", "-stats_period", "0.5",
            "-thread_queue_size", "1024", "-f", "v4l2", "-input_format", "nv12", "-i", found["video"]]
    if found.get("sound"):
        args += ["-thread_queue_size", "1024", "-f", "alsa", "-ac", "2", "-ar", "48000", "-i", f"plughw:CARD={found['sound']}"]
    # An even frame rate (a frame repeated or dropped where the camera's timing wanders): editors want no less
    # yuv420p, not the camera's own nv12: given nv12, this encoder reads the colour
    # from the wrong place (the lower half of the picture comes out green)
    args += ["-map", "0:v", "-c:v", "h264_v4l2m2m", "-b:v", f"{megabits:g}M", "-g", "25", "-pix_fmt", "yuv420p", "-fps_mode", "cfr"]
    if found.get("sound"):
        args += ["-map", "1:a", "-c:a", "pcm_s16le"]
    args += ["-f", "matroska", str(target)]
    return [*args, "-map", "0:v", *SMALL] if preview else args


def wrap_command(raw: Path, target: Path) -> list[str]:
    """ffmpeg: the finished recording rewrapped as a QuickTime file an editor opens, nothing re-encoded but the sound's byte order."""
    return ["ffmpeg", "-hide_banner", "-v", "error", "-y", "-i", str(raw), "-c:v", "copy", "-c:a", "pcm_s16be",
            "-movflags", "+faststart", "-f", "mov", str(target)]


async def _spawn(args: list[str]) -> Any:
    return await asyncio.create_subprocess_exec(
        *args, stdin=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE if args[-1] == "pipe:1" else asyncio.subprocess.DEVNULL)


class UsbCapture:
    """
    A camera plugged into the Pi as a webcam (USB streaming): the Pi
    itself records its picture and sound, one clip per roll, into
    `folder`. The clip's first frame is stamped by the Pi's own clock,
    so it is in step with the takes without anyone matching anything.
    """
    name = "usb"

    def __init__(self, settings: dict[str, Any], log: Log, changed: Changed, folder: Path,
                 find: Callable[[], dict[str, str] | None] = find_capture,
                 spawn: Callable[[list[str]], Awaitable[Any]] = _spawn,
                 free: Callable[[Path], float] = lambda folder: shutil.disk_usage(folder).free,
                 preview: Preview | None = None) -> None:
        self.log, self.changed, self.folder = log, changed, Path(folder)
        self.preview = preview
        self.find, self.spawn, self.free = find, spawn, free
        try:
            self.megabits = min(40.0, max(2.0, float(settings.get("megabits") or 12)))
        except (TypeError, ValueError):
            self.megabits = 12.0
        # The camera's own sound over USB. Off unless asked for: an A7 IV's arrives
        # on a Pi as noise (half as much again as there should be, mostly zeros)
        self.sound = settings.get("sound") is True
        # How long the camera takes to get a picture down the cable: the first
        # frame was taken this long before the Pi saw it (measure it with a clap)
        try:
            self.delay = min(1.0, max(0.0, float(settings.get("delay") or 0)))
        except (TypeError, ValueError):
            self.delay = 0.0
        self.confirm = 8.0              # seconds for the first frames to arrive
        self.watch = 3.0                # seconds between looks for the camera
        self.found: dict[str, str] | None = None
        self.recording = False
        self.error = ""
        self.problem = ""
        self.wrapping = 0
        self._proc: Any = None
        self._raw: Path | None = None
        self._started: float | None = None
        self.now: Callable[[], float] = time.time       # the server gives the recording's own clock (linecheck.now)
        self._frames = 0
        self._said: list[str] = []
        self._stopping = False
        self._reader: asyncio.Future[None] | None = None
        self._keeper: asyncio.Future[None] | None = None
        self._wraps: set[asyncio.Future[None]] = set()

    # ---- watching for the camera, and finishing what a power cut left

    async def connect(self) -> None:
        self.found = self._look()
        if self._keeper is None:
            for raw in sorted(self.folder.glob("usb_*.mkv")):
                self._wrap_soon(raw)
            self._keeper = asyncio.ensure_future(self._keep())

    async def _keep(self) -> None:
        while True:
            await asyncio.sleep(self.watch)
            found = self._look()
            if found != self.found and not self.recording:
                self.found = found
                await self.changed()

    def _look(self) -> dict[str, str] | None:
        found = self.find()
        return found if found is None or self.sound else {**found, "sound": ""}

    # ---- one recording

    async def _read(self, proc: Any) -> None:
        """Follow ffmpeg: when the first frame was taken, that frames are arriving, and what it says if it fails."""
        text = ""
        while True:
            chunk = await proc.stderr.read(2048)
            if not chunk:
                break
            text += chunk.decode("utf-8", "replace").replace("\r", "\n")
            *lines, text = text.split("\n")
            for line in lines:
                progress = re.match(r"frame=\s*(\d+)", line)
                if progress:
                    self._frames = int(progress.group(1))
                    continue
                start = re.search(r"\bstart: (\d+\.\d+)", line)
                if start and self._started is None and float(start.group(1)) > 1e9:
                    # The first Input is the picture. ffmpeg goes by the Pi's clock: put on the recording's own
                    self._started = float(start.group(1)) - self.delay + (self.now() - time.time())
                if line.strip():
                    self._said = (self._said + [line.strip()])[-12:]
        await proc.wait()
        if proc is self._proc and self.recording and not self._stopping:
            # The cable came out, or the camera stopped streaming
            self.recording = False
            self.error = "The camera's feed stopped"
            self.log(USB, "stopped")
            self._finish()
            await self.changed()

    def _why(self) -> str:
        said = " ".join(self._said[-3:]).lower()
        if "busy" in said:
            return "The camera's feed is in use by something else"
        if "no such file" in said or "no such device" in said:
            return "The camera is not there: is USB Streaming on?"
        return "No picture came from the camera"

    async def roll(self) -> list[str]:
        if self.recording:
            return []
        self.error = ""
        self.found = self._look()
        if self.found is None:
            self.error = "No camera on USB: plug it in and choose USB Streaming on it"
        elif self.free(self.folder if self.folder.is_dir() else self.folder.parent) < MIN_FREE:
            self.error = "The Pi's card is nearly full: download and delete some sessions"
        if self.error:
            await self.changed()
            return [USB]
        self.folder.mkdir(parents=True, exist_ok=True)
        at = time.time()
        while True:                     # never the name of a clip there is: the clock can have gone back
            self._raw = self.folder / time.strftime("usb_%Y-%m-%d_%H-%M-%S.mkv", time.localtime(at))
            if not any(self._raw.with_suffix(kind).exists() for kind in (".mkv", ".mov", ".part")):
                break
            at += 1
        self._started, self._frames, self._said, self._stopping = None, 0, [], False
        self.log(USB, "roll_sent")
        if self.preview is not None:
            await self.preview.hold()       # the camera is ours now; the preview's frames come from the recording
        try:
            proc = self._proc = await self.spawn(
                capture_command(self.found, self._raw, self.megabits, self.preview is not None))
        except OSError:
            self.error = "ffmpeg is not installed on the Pi"
            self._let_go()
            await self.changed()
            return [USB]
        self._reader = asyncio.ensure_future(self._read(proc))
        if self.preview is not None and getattr(proc, "stdout", None) is not None:
            asyncio.ensure_future(self.preview.read(proc.stdout))
        end = time.monotonic() + self.confirm
        while self._frames < 1 and proc.returncode is None and time.monotonic() < end:
            await asyncio.sleep(0.05)
        if self._frames < 1:
            self._stopping = True
            await self._end(proc, patient=False)
            await asyncio.wait([self._reader], timeout=1.0)       # hear out what it said before it went
            self.error = self._why()
            if self._raw.is_file() and self._raw.stat().st_size < 100_000:
                self._raw.unlink(missing_ok=True)
            self._let_go()
            await self.changed()
            return [USB]
        if self._started is None:
            self._started = self.now() - self.delay
        self.recording = True
        self.log(USB, "recording", t=round(self._started, 3))
        await self.changed()
        return []

    async def _end(self, proc: Any, patient: bool = True) -> None:
        """Have ffmpeg finish its file (q), and make sure it has gone."""
        if proc.returncode is None:
            try:
                proc.stdin.write(b"q")
                await proc.stdin.drain()
            except (OSError, ConnectionError):
                pass
            try:
                await asyncio.wait_for(proc.wait(), 10.0 if patient else 3.0)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()

    async def cut(self) -> list[str]:
        if not self.recording:
            return []
        self._stopping = True
        self.log(USB, "stop_sent")
        await self._end(self._proc)
        self.recording = False
        self.log(USB, "stopped")
        self._finish()
        await self.changed()
        return []

    def _let_go(self) -> None:
        if self.preview is not None:
            self.preview.release()

    def _finish(self) -> None:
        """Say which file the clip will be, and rewrap it in the background (a long clip takes a minute or two)."""
        self._let_go()
        raw, started = self._raw, self._started
        if raw is None or started is None:
            return
        self.log(USB, "clip", t=round(started, 3), file=raw.with_suffix(".mov").name,
                 seconds=round(max(0.0, self.now() - started), 1))
        self._raw = None
        self._wrap_soon(raw)

    def _wrap_soon(self, raw: Path) -> None:
        self.wrapping += 1              # counted from now, so nothing takes the clip for finished in between
        task = asyncio.ensure_future(self._wrap(raw))
        self._wraps.add(task)
        task.add_done_callback(self._wraps.discard)

    async def _wrap(self, raw: Path) -> None:
        part = raw.with_suffix(".part")
        try:
            proc = await self.spawn(wrap_command(raw, part))
            await proc.wait()
            if proc.returncode == 0 and part.is_file():
                part.replace(raw.with_suffix(".mov"))
                raw.unlink(missing_ok=True)
                self.problem = ""
            else:
                part.unlink(missing_ok=True)
                self.problem = f"Couldn't finish {raw.name}: it is kept as it is on the Pi"
        except OSError:
            self.problem = "ffmpeg is not installed on the Pi"
        finally:
            self.wrapping -= 1
        await self.changed()

    async def close(self) -> None:
        if self.recording:
            await self.cut()
        for task in (self._keeper, self._reader):
            if task is not None:
                task.cancel()
        self._keeper = None

    def state(self) -> dict[str, Any]:
        found = self.found
        camera = {"name": USB, "address": "usb", "connected": found is not None, "recording": self.recording,
                  "error": self.error, "device": found["name"] if found else "", "sound": bool(found and found.get("sound"))}
        try:
            free = round(self.free(self.folder if self.folder.is_dir() else self.folder.parent) / 1e9, 1)
        except OSError:
            free = None
        return {"backend": self.name, "cameras": [camera], "problem": self.problem, "recording": self.recording,
                "rolling": int(self.recording), "wrapping": self.wrapping, "free": free, "megabits": self.megabits}


class Both:
    """The camera rolled over Bluetooth (its own card, full quality) and recorded over USB by the Pi, together."""
    name = "both"

    def __init__(self, parts: list[Any]) -> None:
        self.parts = parts

    async def connect(self) -> None:
        for part in self.parts:
            await part.connect()

    async def _all(self, what: str) -> list[str]:
        done = await asyncio.gather(*(getattr(part, what)() for part in self.parts))
        return [name for missed in done for name in missed]

    async def roll(self) -> list[str]:
        return await self._all("roll")

    async def cut(self) -> list[str]:
        return await self._all("cut")

    async def close(self) -> None:
        for part in self.parts:
            await part.close()

    def state(self) -> dict[str, Any]:
        states = [part.state() for part in self.parts]
        cameras = [c for s in states for c in s["cameras"]]
        merged: dict[str, Any] = {}
        for s in states:
            merged.update(s)
        return {**merged, "backend": self.name, "cameras": cameras,
                "problem": next((s["problem"] for s in states if s["problem"]), ""),
                "recording": bool(cameras) and all(c["recording"] is True for c in cameras),
                "rolling": sum(1 for c in cameras if c["recording"] is True)}


# ------------------------------------------------------------------ multicam


class Multicam:
    """Every camera of the multicam engine, rolled and cut through it (HANDOVER-multicam.md, step 4).

    The engine (its own program, normally on port 8080 of this Pi) holds the cameras: Sony over
    Wi-Fi, DJI, the A7 III's relay box. Start asks it to record on all of them, Stop to cut, and
    as with Bluetooth only what each camera reports is believed: a camera counts as rolling once
    the engine's state says it is recording. Its state is read every couple of seconds, which also
    gives the ready screen battery and card time. If the engine is down the prompter says so by
    name and carries on.

    Its live feed (`/ws`, multicam's docs/prompter.md) says at once when recording starts or stops
    there, each mark made there, and each live cut: while that feed is up, the state readings no
    longer decide that recording started, and the cuts go into the session for the edit.
    """
    name = "multicam"

    def __init__(self, url: str, log: Log, changed: Changed, status: Callable[..., Awaitable[dict[str, Any]]] | None = None,
                 record_all: Callable[..., Awaitable[dict[str, str | None]]] | None = None) -> None:
        from . import multicam_link
        self.url = url
        self.log, self.changed = log, changed
        self._status = status or multicam_link.status
        self._record_all = record_all or multicam_link.record_all
        self.every = 2.0            # seconds between readings of the engine
        self.every_told = 20.0      # the same while its live feed tells of every change: only to be safe
        self.confirm = 8.0          # seconds for every camera to say it did as asked
        self.step = 0.4             # seconds between readings while waiting for that
        self.up = False
        self.version = ""
        self.api = 0                # multicam's link version: 1 and on say who started each recording
        self.problem = ""
        self.cameras: list[dict[str, Any]] = []
        self.errors: dict[str, str] = {}        # camera id: what went wrong at the last roll or cut
        self._watch: asyncio.Task[None] | None = None
        self._busy = False                      # a roll or cut reads the state itself meanwhile
        # Told when the cameras start or stop recording without the prompter asking (REC ALL
        # pressed on multicam's own page or a phone): the server starts or ends a freestyle shoot
        self.on_record: Callable[[bool], Awaitable[None]] | None = None
        self.record_source = ""         # who had multicam record, as it says ("interview" is Studio's call by link)
        self._any: bool | None = None           # any camera recording, at the last reading (None: not read yet)
        # A mark made in multicam (its Mark button on a phone, its own controller): the time it was
        # made, in seconds since 1970 on multicam's clock
        self.on_mark: Callable[[float], Awaitable[None]] | None = None
        self.feed: Callable[..., Any] | None = None    # opens the live feed (tests give their own)
        self.live = False                       # the feed is up
        self._told = False                      # and has given the cameras: it tells of each change to them
        self._tellings = 0                      # how many times it has, so an older reading never undoes one
        self._look = asyncio.Event()            # read the engine now, not at the next turn
        self.switcher: dict[str, Any] | None = None    # live switching as multicam has it (the tally)
        self.take: dict[str, Any] | None = None        # multicam's take in progress
        self.clock_ms: int | None = None        # multicam's clock less this one, at the last event (with the delay)
        self.testing = False                    # "Test my cameras" is on: what they do is no read's and no shoot's
        self._quiet_until = 0.0                 # the prompter's own roll or cut is not news to it
        self._events: asyncio.Task[None] | None = None
        # What the microphone says of somebody speaking (pauses.py), for multicam's Auto: the server gives it
        self.speech: Callable[[], tuple[bool, float] | None] | None = None
        self._say_speech = multicam_link.speech
        self._say_camera = multicam_link.script_camera
        self._teller: asyncio.Task[None] | None = None

    def _any_now(self) -> bool:
        return any(c.get("recording") for c in self.cameras)

    async def _read(self) -> bool:
        """Read the engine; log what each camera did since. True if anything shown changed."""
        tellings = self._tellings
        st = await self._status(self.url)
        # The feed spoke of the cameras while this was asked: it is the newer
        newer = self._told and tellings != self._tellings
        return self._take_in(st, self.cameras if newer else st.get("cameras") or [])

    def _take_in(self, st: dict[str, Any], cameras: list[dict[str, Any]]) -> bool:
        """The engine as just read, or as its feed tells it. True if anything shown changed."""
        before = (self.up, self.problem, [(c["id"], c["name"], c["connected"], c["recording"], c.get("battery"),
                                           c.get("batteryMinutes"), c.get("cardMinutes"), c.get("error")) for c in self.cameras])
        old = {c["id"]: c for c in self.cameras}
        self.up, self.version, self.problem = bool(st.get("up")), str(st.get("version") or ""), str(st.get("problem") or "")
        if self.up:
            self.api = int(st.get("api") or 0)
        self.cameras = [dict(c) for c in cameras] if self.up else \
            [{**c, "connected": False, "recording": None} for c in self.cameras]
        for c in self.cameras:
            was = old.get(c["id"])
            # A camera seen for the first time is logged only if it is there
            if (was is None and c["connected"]) or (was is not None and was["connected"] != c["connected"]):
                self.log(c["name"], "connected" if c["connected"] else "disconnected")
            if c["recording"] is not None and (was is None or was["recording"] != c["recording"]) \
                    and (c["recording"] or (was is not None and was["recording"])):
                self.log(c["name"], "recording" if c["recording"] else "stopped")
        after = (self.up, self.problem, [(c["id"], c["name"], c["connected"], c["recording"], c.get("battery"),
                                          c.get("batteryMinutes"), c.get("cardMinutes"), c.get("error")) for c in self.cameras])
        return before != after

    async def _keep(self) -> None:
        while True:
            try:
                if not self._busy and await self._read():
                    await self.changed()
                if not self._busy:
                    now, was = self._any_now(), self._any
                    self._any = now
                    # With the live feed up, its own events say so (sooner); this is the fallback
                    if was is not None and now != was and self.on_record is not None and not self.live and not self.testing:
                        self.record_source = ""
                        await self.on_record(now)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 - never let a reading stop the watch
                logger.warning("multicam: couldn't read the engine: %s", e)
            told = self.live and self._told and self.up
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._look.wait(), max(self.every, self.every_told) if told else self.every)
            self._look.clear()

    async def connect(self) -> None:
        if self._watch is None:
            with contextlib.suppress(Exception):
                await self._read()
            self._watch = asyncio.ensure_future(self._keep())
        if self._events is None:
            self._events = asyncio.ensure_future(self._listen())
        if self._teller is None:
            self._teller = asyncio.ensure_future(self._tell_speech())

    def auto(self) -> bool:
        """Whether multicam chooses the live camera by itself just now."""
        return bool(self.live and self.switcher and self.switcher.get("on") and self.switcher.get("auto"))

    async def script_camera(self, camera_id: str | None) -> str:
        """The reader got to a camera mark: this camera, or None to let Auto choose again. What multicam said to it."""
        said = await self._say_camera(self.url, camera_id)
        if said not in ("cut", "already", "auto"):
            logger.info("multicam: the script's camera wasn't cut to: %s", said or "no answer")
        return said

    async def _tell_speech(self) -> None:
        """While it does: whether somebody is speaking, at each change, and again every few seconds as it forgets it after ten."""
        told: bool | None = None
        at = 0.0
        while True:
            await asyncio.sleep(0.1)
            said = self.speech() if self.speech is not None and self.auto() else None
            now = asyncio.get_running_loop().time()
            if said is None:
                told = None
            elif said[0] is not told or now - at > 4.0:
                told, at = said[0], now
                if not await self._say_speech(self.url, *said):
                    told = None
                    await asyncio.sleep(2.0)

    def _ws_url(self) -> str:
        return ("wss://" + self.url[len("https://"):] if self.url.startswith("https://")
                else "ws://" + self.url[len("http://"):]) + "/ws"

    async def _listen(self) -> None:
        """Keep multicam's live feed open; when it drops, the state readings carry on and it is tried again."""
        while True:
            try:
                if self.feed is not None:
                    async for message in self.feed(self._ws_url()):
                        self.live = True
                        await self.event(message)
                else:
                    import aiohttp

                    from . import multicam_link
                    async with aiohttp.ClientSession() as session, \
                            session.ws_connect(self._ws_url(), heartbeat=20, headers=multicam_link.key_headers(self.url), timeout=aiohttp.ClientWSTimeout(ws_close=5)) as ws:
                        async for msg in ws:
                            if msg.type != aiohttp.WSMsgType.TEXT:
                                continue
                            self.live = True
                            with contextlib.suppress(ValueError):
                                await self.event(msg.json())
            except asyncio.CancelledError:
                self.live = self._told = False
                raise
            except Exception as e:  # noqa: BLE001 - the engine may simply not be running
                logger.debug("multicam: live feed: %s", e)
            if self.live:
                logger.info("multicam: live feed closed")
                self._look.set()                # is it still there? Read now, and every two seconds again
            self.live = self._told = False
            await asyncio.sleep(3.0)

    async def event(self, m: Any) -> None:
        """One message from multicam's live feed (the shapes are in multicam's docs/prompter.md)."""
        if not isinstance(m, dict):
            return
        kind = m.get("type")
        ts = m.get("ts")
        if isinstance(ts, (int, float)) and not isinstance(ts, bool):
            import time as _time
            self.clock_ms = int(ts - _time.time() * 1000)
        if kind == "snapshot":
            self.switcher = m.get("switcher") if isinstance(m.get("switcher"), dict) else None
            self.take = m.get("take") if isinstance(m.get("take"), dict) else None
            if isinstance(m.get("cameras"), list):
                self._cameras_told([c for c in m["cameras"] if isinstance(c, dict)])
                self._look.set()                # and read once, for what a snapshot has not (its api)
            await self.changed()
        elif kind == "camera" and self._told:
            cam = m.get("camera")
            if isinstance(cam, dict) and self._cameras_told([cam], one=True):
                await self.changed()
        elif kind == "recording":
            started = m.get("state") == "started"
            confirmed = {str(c.get("id")): c.get("confirmed_at") for c in m.get("cameras") or [] if isinstance(c, dict)}
            self.log("multicam", "recording_started" if started else "recording_stopped", at=m.get("at"),
                     ts=ts, source=m.get("source"), confirmed=confirmed, clock_ms=self.clock_ms)
            from .multicam_link import SOURCE, TEST_SOURCE
            if self.api >= 1:
                # multicam says who asked: the prompter's own roll or cut, or test, is not news to it
                if m.get("source") in (SOURCE, TEST_SOURCE) or self.testing:
                    return
            elif self._busy or self.testing or asyncio.get_running_loop().time() < self._quiet_until:
                return                          # an older multicam: the prompter's own, by its timing
            self._any = started
            self.record_source = str(m.get("source") or "")
            if self.on_record is not None:
                await self.on_record(started)
        elif kind == "take":
            take = m.get("take")
            self.take = take if isinstance(take, dict) and take.get("recording") else None
            if isinstance(take, dict):
                more: dict[str, Any] = {}
                if take.get("recording"):
                    # Which camera is live as it starts: multicam sends no `switch` for that one
                    began = take.get("started")
                    more["ts"] = began.get("ts") if isinstance(began, dict) else None
                    sw = self.switcher or {}
                    if sw.get("on") and sw.get("camera_name"):
                        more.update(live=str(sw["camera_name"]), live_id=sw.get("camera_id"))
                self.log("multicam", "take_started" if take.get("recording") else "take_ended", id=take.get("id"), **more)
        elif kind == "freestyle_mark":
            # One made inside the prompter's own frame also comes as a message to the page, which logs it
            if not m.get("framed") and isinstance(ts, (int, float)) and self.on_mark is not None:
                await self.on_mark(ts / 1000.0)
        elif kind == "switch":
            if m.get("take_id"):
                self.log(str(m.get("camera_name") or m.get("camera_id") or "camera"), "switch", at=m.get("at"),
                         ts=ts, camera_id=m.get("camera_id"), countdown=bool(m.get("countdown")),
                         source=m.get("source"), take=m.get("take_id"))
        elif kind == "switcher":
            sw = m.get("switcher")
            self.switcher = sw if isinstance(sw, dict) else None
            await self.changed()

    def _cameras_told(self, cams: list[dict[str, Any]], one: bool = False) -> bool:
        """The cameras as the live feed gives them: all of them, or `one` that changed. True if what is shown did."""
        from .multicam_link import camera_of
        self._told = True
        if not self.up:
            return False                        # not read yet: the reading asked for brings it all
        new = [camera_of(c) for c in cams]
        if one:
            if not any(c["id"] == new[0]["id"] for c in self.cameras):
                self._look.set()                # one not known here: the list is read again
                return False
            new = [new[0] if c["id"] == new[0]["id"] else c for c in self.cameras]
        self._tellings += 1
        changed = self._take_in({"up": True, "version": self.version, "api": self.api}, new)
        if not self._busy:
            self._any = self._any_now()         # the feed's own `recording` says who asked; this is not news
        return changed

    async def _all(self, want: bool, test: bool = False, seen: dict[str, float] | None = None) -> list[str]:
        """`test`: for the camera test, which stops every camera there is whatever it last said. `seen`: when each did as asked."""
        from .multicam_link import TEST_SOURCE
        self._busy = True
        try:
            await self._read()
            if not self.up:
                self.problem = self.problem or "The multicam engine isn't running"
                await self.changed()
                return [c["name"] for c in self.cameras] or ["multicam"]
            # Cut: only the cameras that are rolling; roll: every one that is there
            # One switched off in multicam is not used, and is not missed
            targets = [c for c in self.cameras if c["connected"] and c.get("enabled", True) and (want or test or c["recording"])]
            self.errors = {}
            if not targets:
                await self.changed()
                return [c["name"] for c in self.cameras if not c["connected"] and c.get("enabled", True)] if want else []
            for c in targets:
                self.log(c["name"], "roll_sent" if want else "stop_sent")
            try:
                sent = await (self._record_all(self.url, want, source=TEST_SOURCE) if test else self._record_all(self.url, want))
            except Exception as e:  # noqa: BLE001
                sent = {c["id"]: str(e) or type(e).__name__ for c in targets}
            ids = {c["id"] for c in targets}
            loop = asyncio.get_running_loop()
            end = loop.time() + self.confirm
            while True:
                await self._read()
                there = {c["id"]: c for c in self.cameras}
                for i in ids if seen is not None else ():
                    if i not in seen and there.get(i, {}).get("recording") is want:     # type: ignore[operator]
                        seen[i] = time.time()                                          # type: ignore[index]
                waiting = [i for i in ids if not sent.get(i) and there.get(i, {}).get("recording") is not want]
                if not waiting or loop.time() >= end:
                    break
                await asyncio.sleep(self.step)
            missed = []
            for c in self.cameras:
                if c["id"] in ids and c["recording"] is not want:
                    self.errors[c["id"]] = sent.get(c["id"]) or ("did not start recording" if want else "did not stop recording")
                    missed.append(c["name"])
                elif want and not c["connected"] and c.get("enabled", True):
                    self.errors[c["id"]] = "not connected"
                    missed.append(c["name"])
            await self.changed()
            return missed
        finally:
            self._any = self._any_now()       # the prompter's own roll or cut is not news to it
            self._quiet_until = asyncio.get_running_loop().time() + 3.0
            self._busy = False

    async def roll(self) -> list[str]:
        return await self._all(True)

    async def cut(self) -> list[str]:
        return await self._all(False)

    async def test(self, on: bool, seen: dict[str, float]) -> list[str]:
        """Roll or cut for the camera test (cameratest.py). `seen` is filled with when each camera did (seconds since 1970)."""
        if on:
            self.testing = True
        try:
            return await self._all(on, test=True, seen=seen)
        finally:
            if not on and not self._any:
                self.testing = False

    async def close(self) -> None:
        if self._watch:
            self._watch.cancel()
            self._watch = None
        if self._events:
            self._events.cancel()
            self._events = None
        if self._teller:
            self._teller.cancel()
            self._teller = None
        self.live = False

    def _tally(self) -> dict[str, Any] | None:
        """Which camera is live, for the glass: only while live switching is on."""
        sw = self.switcher
        if not sw or not sw.get("on"):
            return None
        pending = sw.get("pending") if isinstance(sw.get("pending"), dict) else None
        return {"camera": sw.get("camera_name") or "", "id": sw.get("camera_id"),
                "next": (pending or {}).get("camera_name") or "", "cutTs": (pending or {}).get("cut_ts")}

    def state(self) -> dict[str, Any]:
        cameras = [{"name": c["name"], "address": "multicam:" + str(c["id"]), "id": c["id"],
                    "connected": c["connected"], "recording": c["recording"] if self.up else None,
                    "error": self.errors.get(c["id"]) or c.get("error") or "",
                    "battery": c.get("battery"), "batteryMinutes": c.get("batteryMinutes"),
                    "cardMinutes": c.get("cardMinutes"), **({} if c.get("enabled", True) else {"off": True})} for c in self.cameras]
        return {"backend": self.name, "cameras": cameras, "problem": "" if self.up else self.problem,
                "engine": {"up": self.up, "version": self.version, "url": self.url, "live": self.live},
                "tally": self._tally(),
                "recording": bool(cameras) and all(c["recording"] is True for c in cameras if c["connected"])
                             and any(c["connected"] for c in cameras),
                "rolling": sum(1 for c in cameras if c["recording"] is True)}


BACKENDS = ("off", "multicam", "sony_ble", "usb", "both")


def for_our_own_camera(config: dict[str, Any]) -> bool:
    """
    On a phone or tablet whose own camera multicam has (the app says so), Start rolls multicam's cameras without being set
    up. Once: whoever chooses something else after that keeps it. True if the settings were changed, and are to be saved.
    """
    if not os.environ.get("GORILLAGEAR_OWN_CAMERA", "").strip() or config.get("own_camera_set"):
        return False
    config["own_camera_set"] = True
    recorder = dict(config.get("recorder") or {})
    if recorder.get("backend") in (None, "off"):
        config["recorder"] = {**recorder, "backend": "multicam"}
        # The takes' own sound is what the clips are synced by
        config["line_check"] = {**(config.get("line_check") or {}), "keep_audio": True}
    return True


def make(settings: dict[str, Any] | None, log: Log, changed: Changed, folder: Path | None = None,
         **kwargs: Any) -> Recorder:
    """The recorder the settings ask for (`off` for anything unknown). `folder` is where USB clips are kept."""
    settings = settings or {}
    backend = settings.get("backend")

    def sony() -> SonyBle:
        cameras = [c for c in settings.get("cameras") or [] if isinstance(c, dict)]
        return SonyBle(cameras, log, changed, press=str(settings.get("press") or "pair"),
                       **{k: v for k, v in kwargs.items() if k == "link"})

    def usb() -> UsbCapture:
        return UsbCapture(settings.get("usb") if isinstance(settings.get("usb"), dict) else {}, log, changed,
                          folder or Path("clips"), **{k: v for k, v in kwargs.items() if k in ("find", "spawn", "free", "preview")})
    if backend == "multicam":
        from .multicam_link import url_of
        return Multicam(url_of(settings.get("multicam") if isinstance(settings.get("multicam"), dict) else None),
                        log, changed, **{k: v for k, v in kwargs.items() if k in ("status", "record_all")})
    if backend == "sony_ble":
        return sony()
    if backend == "usb":
        return usb()
    if backend == "both":
        return Both([sony(), usb()])
    return Off()
