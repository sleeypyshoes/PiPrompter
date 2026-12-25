"""
Holding a program still, with whatever it has started, and letting it go
again: recording comes first, and heavy work stops where it is for it.

Linux and macOS have signals for this (SIGSTOP, SIGCONT). Windows has
none, but it can suspend a process, one at a time, so there the family
is looked up. If it refuses, the work simply goes on: nothing is lost.
"""

from __future__ import annotations

import contextlib
import os
import signal
import sys
from collections.abc import Callable


def _nothing() -> None:
    pass


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    ACCESS = 0x0800 | 0x1000 | 0x0001       # suspend and resume, ask when it began, end it

    class _Entry(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("pid", wintypes.DWORD),
                    ("heap", ctypes.c_size_t), ("module", wintypes.DWORD), ("threads", wintypes.DWORD),
                    ("parent", wintypes.DWORD), ("priority", wintypes.LONG), ("flags", wintypes.DWORD),
                    ("name", wintypes.WCHAR * 260)]

    _kernel, _nt = ctypes.WinDLL("kernel32", use_last_error=True), ctypes.WinDLL("ntdll")
    _kernel.CreateToolhelp32Snapshot.restype = _kernel.OpenProcess.restype = wintypes.HANDLE
    _kernel.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    _kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel.Process32FirstW.argtypes = _kernel.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_Entry)]
    _kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    _nt.NtSuspendProcess.argtypes = _nt.NtResumeProcess.argtypes = [wintypes.HANDLE]
    _nt.NtSuspendProcess.restype = _nt.NtResumeProcess.restype = wintypes.LONG

    def _began(handle: int) -> int:
        times = [wintypes.FILETIME() for _ in range(4)]
        if not _kernel.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
            return 0
        return (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime

    def _parents() -> list[tuple[int, int]]:
        """(process, the one that started it), for everything that is running."""
        snapshot = _kernel.CreateToolhelp32Snapshot(0x2, 0)
        if snapshot in (None, ctypes.c_void_p(-1).value):
            return []
        try:
            entry, found = _Entry(), []
            entry.dwSize = ctypes.sizeof(_Entry)
            more = _kernel.Process32FirstW(snapshot, ctypes.byref(entry))
            while more:
                found.append((int(entry.pid), int(entry.parent)))
                more = _kernel.Process32NextW(snapshot, ctypes.byref(entry))
            return found
        finally:
            _kernel.CloseHandle(snapshot)

    def _each(pid: int, do: Callable[[int], object]) -> dict[int, int]:
        """
        Do something to a process, then to those it has started, until there are no new ones. Returns their open handles,
        which the caller closes: while one is open its number is not given to another process.
        """
        handles: dict[int, int] = {}
        root = _kernel.OpenProcess(ACCESS, False, pid)
        if not root:
            return handles
        handles[pid] = root
        do(root)
        new = True
        while new:
            new = False
            for one, parent in _parents():
                if parent not in handles or one in handles or one == os.getpid():
                    continue
                handle = _kernel.OpenProcess(ACCESS, False, one)
                if not handle:
                    continue
                if _began(handle) < _began(handles[parent]):        # its parent is long gone, and only had the same number
                    _kernel.CloseHandle(handle)
                    continue
                handles[one] = handle
                do(handle)
                new = True
        return handles

    def hold(pid: int, group: bool = True) -> Callable[[], None]:
        """Hold a program and what it has started still. Returns what lets them go again: to be called once."""
        held: list[int] = []

        def one(handle: int) -> None:
            if _nt.NtSuspendProcess(handle) >= 0:
                held.append(handle)
        handles = _each(pid, one)

        def let_go() -> None:
            for handle in reversed(held):
                _nt.NtResumeProcess(handle)
            for handle in handles.values():
                _kernel.CloseHandle(handle)
        return let_go

    def end(pid: int) -> None:
        """End a program and what it has started, held still or not."""
        for handle in _each(pid, lambda h: None).values():
            _kernel.TerminateProcess(handle, 1)
            _kernel.CloseHandle(handle)
else:
    def _send(pid: int, sig: int, group: bool) -> bool:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            (os.killpg if group else os.kill)(pid, sig)
            return True
        return False

    def hold(pid: int, group: bool = True) -> Callable[[], None]:
        """Hold a program still, and with `group` (it was started in a session of its own) what it has started. Returns what lets go."""
        return (lambda: (_send(pid, signal.SIGCONT, group), None)[1]) if _send(pid, signal.SIGSTOP, group) else _nothing

    def end(pid: int) -> None:
        """End a program started in a session of its own, and what it has started."""
        _send(pid, signal.SIGKILL, True)
