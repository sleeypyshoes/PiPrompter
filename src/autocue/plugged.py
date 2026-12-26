"""
The drives plugged into a Windows PC or a Mac, for footage off a camera or its card (ingest.py), as ingest.Volumes gives
those of a Pi. The computer has opened them itself, so there is nothing to mount, and nothing here ever writes to one:
they are listed, and ejected when the person asks. Drives inside the computer are never looked at.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import plistlib
import subprocess
import sys
from pathlib import Path
from typing import Any

# How a drive is joined to the computer, by Windows' own numbers (STORAGE_BUS_TYPE): FireWire, USB, SD and MMC
WINDOWS_BUSES = {4, 7, 12, 13}
REMOVABLE, FIXED = 2, 3                 # GetDriveTypeW: a card reader is one or the other, by the reader
NOT_PLUGGED_IN = {"Disk Image"}         # a Mac's word for something opened from a file


class _Opened:
    """Drives the computer has opened already."""

    def _look(self) -> list[dict[str, Any]]:
        raise NotImplementedError

    def _eject(self, mount: str) -> None:
        raise NotImplementedError

    def __init__(self) -> None:
        self.mounts: dict[str, str] = {}

    async def list(self) -> list[dict[str, Any]]:
        """Each filesystem on a plugged-in drive: {dev, kind, label, mount, size, model, uuid}."""
        found = await asyncio.to_thread(self._look)
        self.mounts = {v["dev"]: v["mount"] for v in found}
        return found

    async def mount(self, dev: str, readonly: bool) -> str:
        if dev not in self.mounts:
            raise OSError("It is not plugged in")
        return self.mounts[dev]

    async def unmount(self, dev: str) -> None:
        """Eject it. Raises OSError with why not."""
        if dev in self.mounts:
            await asyncio.to_thread(self._eject, self.mounts[dev])


class WindowsVolumes(_Opened):
    def _kernel(self) -> Any:
        import ctypes
        from ctypes import wintypes as w
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.GetDriveTypeW.argtypes = [w.LPCWSTR]
        k.SetThreadErrorMode.argtypes = [w.DWORD, ctypes.POINTER(w.DWORD)]
        k.GetVolumeInformationW.argtypes = [w.LPCWSTR, w.LPWSTR, w.DWORD, ctypes.POINTER(w.DWORD), ctypes.POINTER(w.DWORD),
                                            ctypes.POINTER(w.DWORD), w.LPWSTR, w.DWORD]
        k.CreateFileW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, ctypes.c_void_p, w.DWORD, w.DWORD, w.HANDLE]
        k.CreateFileW.restype = w.HANDLE
        k.DeviceIoControl.argtypes = [w.HANDLE, w.DWORD, ctypes.c_void_p, w.DWORD, ctypes.c_void_p, w.DWORD, ctypes.POINTER(w.DWORD), ctypes.c_void_p]
        k.CloseHandle.argtypes = [w.HANDLE]
        return k

    @contextlib.contextmanager
    def _opened(self, letter: str, access: int) -> Any:
        """The drive itself, to ask about (access 0) or to eject: never opened to write to."""
        import ctypes
        k = self._kernel()
        handle = k.CreateFileW(f"\\\\.\\{letter}:", access, 3, None, 3, 0, None)       # shared, and only if it is there
        if handle in (None, ctypes.c_void_p(-1).value):
            raise ctypes.WinError(ctypes.get_last_error())

        def ask(code: int, given: Any = None, room: Any = None) -> bool:
            back = ctypes.c_ulong()
            return bool(k.DeviceIoControl(handle, code, ctypes.byref(given) if given is not None else None, ctypes.sizeof(given) if given is not None else 0,
                                          room, ctypes.sizeof(room) if room is not None else 0, ctypes.byref(back), None))
        try:
            yield ask
        finally:
            k.CloseHandle(handle)

    def _device(self, letter: str) -> tuple[int, str]:
        """(How it is joined, its model) by the drive itself: (0, "") if it does not say."""
        import ctypes
        about = ctypes.create_string_buffer(1024)
        with contextlib.suppress(OSError), self._opened(letter, 0) as ask:
            if ask(0x2D1400, (ctypes.c_ulong * 3)(0, 0, 0), about):       # IOCTL_STORAGE_QUERY_PROPERTY: STORAGE_DEVICE_DESCRIPTOR
                at = int.from_bytes(about.raw[16:20], "little")           # ProductIdOffset
                model = about.raw[at:].split(b"\0", 1)[0].decode("ascii", "replace").strip() if 0 < at < len(about) else ""
                return int.from_bytes(about.raw[28:32], "little"), model
        return 0, ""

    def _look(self) -> list[dict[str, Any]]:
        import ctypes
        k, found = self._kernel(), []
        was = ctypes.c_ulong()
        k.SetThreadErrorMode(1, ctypes.byref(was))          # an empty card reader is no reason for Windows to put up a question
        try:
            letters = k.GetLogicalDrives()
            for letter in (chr(65 + n) for n in range(26) if letters >> n & 1):
                kind = k.GetDriveTypeW(f"{letter}:\\")
                if kind not in (REMOVABLE, FIXED) or f"{letter}:" == os.environ.get("SYSTEMDRIVE", "C:").upper():
                    continue
                bus, model = self._device(letter)
                if kind != REMOVABLE and bus not in WINDOWS_BUSES:
                    continue
                label, files, serial = ctypes.create_unicode_buffer(261), ctypes.create_unicode_buffer(261), ctypes.c_ulong()
                if not k.GetVolumeInformationW(f"{letter}:\\", label, 261, ctypes.byref(serial), None, None, files, 261):
                    continue                                # nothing in the reader, or nothing Windows can read
                # The serial is in its name here, so that another card in the same reader is another card
                found.append({"dev": f"{letter}:{serial.value:08X}", "kind": files.value.lower(), "label": label.value, "mount": f"{letter}:\\",
                              "size": 0, "model": model, "uuid": f"{serial.value:08X}"})
        finally:
            k.SetThreadErrorMode(was.value, None)
        return found

    def _eject(self, mount: str) -> None:
        import ctypes
        try:
            with self._opened(mount[0], 0x80000000) as ask:             # to read
                if not ask(0x90018):                                    # FSCTL_LOCK_VOLUME: not while anything has a file of it open
                    raise OSError("something on this computer is still using it")
                ask(0x90020)                                            # FSCTL_DISMOUNT_VOLUME
                ask(0x2D4804, ctypes.c_ubyte(0))                        # IOCTL_STORAGE_MEDIA_REMOVAL: may be taken out
                ask(0x2D4808)                                           # IOCTL_STORAGE_EJECT_MEDIA (a reader that can't has let go of it all the same)
        except PermissionError as e:
            raise OSError("Windows won't let PiPrompter. Use Safely Remove Hardware on the taskbar") from e


class MacVolumes(_Opened):
    ROOT = Path("/Volumes")

    def __init__(self) -> None:
        super().__init__()
        self._known: dict[tuple[str, int], dict[str, Any] | None] = {}      # asked about once, not every few seconds

    def _about(self, mount: str) -> dict[str, Any] | None:
        """What the Mac says of a drive, if it is one that was plugged in."""
        try:
            said = subprocess.run(["diskutil", "info", "-plist", mount], capture_output=True, timeout=20)
            about = plistlib.loads(said.stdout) if not said.returncode else {}
        except (OSError, subprocess.SubprocessError, ValueError, plistlib.InvalidFileException):
            return None
        if not about.get("DeviceNode") or about.get("BusProtocol") in NOT_PLUGGED_IN or (about.get("Internal", True) and not about.get("RemovableMedia")):
            return None
        return {"dev": str(about["DeviceNode"]), "kind": str(about.get("FilesystemType") or ""), "label": str(about.get("VolumeName") or ""),
                "mount": mount, "size": int(about.get("TotalSize") or 0), "model": str(about.get("MediaName") or ""),
                "uuid": str(about.get("VolumeUUID") or "")}

    def _look(self) -> list[dict[str, Any]]:
        here: dict[tuple[str, int], dict[str, Any] | None] = {}
        with contextlib.suppress(OSError):
            for entry in sorted(os.scandir(self.ROOT), key=lambda e: e.name):
                with contextlib.suppress(OSError):
                    if entry.is_symlink() or not os.path.ismount(entry.path):
                        continue                # the Mac's own drive is a link there
                    key = entry.path, os.stat(entry.path).st_dev
                    here[key] = self._known[key] if key in self._known else self._about(entry.path)
        self._known = here
        return [dict(v) for v in here.values() if v is not None]

    def _eject(self, mount: str) -> None:
        try:
            said = subprocess.run(["diskutil", "eject", mount], capture_output=True, text=True, timeout=60)
        except subprocess.SubprocessError as e:
            raise OSError("the Mac did not answer") from e
        if said.returncode:
            raise OSError((said.stderr or said.stdout).strip().splitlines()[-1] if (said.stderr or said.stdout).strip() else "the Mac would not let go of it")


def volumes() -> Any:
    """What finds the drives on a Windows PC or a Mac (None on anything else)."""
    return WindowsVolumes() if sys.platform == "win32" else MacVolumes() if sys.platform == "darwin" else None
