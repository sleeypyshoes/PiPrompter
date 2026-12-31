"""
The prompter in a window of its own on a computer: --fullscreen,
--window and --display when it is started, as every app of the
GORILLAGEAR Studio suite takes them.

The window is Chrome's, Edge's or Chromium's app window, with a profile
of its own, which remembers its size and place. F11 or the page's button
goes full screen and back. There is one window: asked for again, it comes
to the front, or where a window can't be brought there (a Mac, Linux, a Pi
with a desktop) it is closed and opened again as asked. On a Pi without a
desktop none of this is used: its screen is a service (tools/pi-screen).
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any

from . import suite

PROFILE = "PiPrompter window"
NOTE = "window.json"            # in the profile's folder: which process the window is
Screen = tuple[int, int, int, int]      # left, top, width, height


def browser() -> str | None:
    """The program that shows the window, or None if there is none here."""
    if sys.platform == "win32":
        roots = [os.environ.get(v) for v in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
        places = [Path(r) / p for p in ("Google/Chrome/Application/chrome.exe", "Microsoft/Edge/Application/msedge.exe") for r in roots if r]
    elif sys.platform == "darwin":
        places = [r / f"{n}.app/Contents/MacOS/{n}" for n in ("Google Chrome", "Microsoft Edge", "Chromium")
                  for r in (Path("/Applications"), Path.home() / "Applications")]
    else:
        places = [Path(p) for n in ("chromium", "chromium-browser", "google-chrome", "microsoft-edge") if (p := shutil.which(n))]
    return next((str(p) for p in places if p.is_file()), None)


def _user32() -> Any:
    """Windows' own calls, in the screens' true pixels however each is scaled (for this thread only)."""
    import ctypes
    from ctypes import wintypes
    user = ctypes.windll.user32
    with contextlib.suppress(AttributeError):       # before Windows 10 1607
        user.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    user.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    return user


def screens() -> list[Screen]:
    """This computer's screens, the main one first, then from left to right ([] if they can't be told)."""
    found: list[Screen] = []
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        kind = ctypes.WINFUNCTYPE(ctypes.c_int, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)

        def each(_monitor: Any, _dc: Any, rect: Any, _data: Any) -> int:
            r = rect.contents
            found.append((r.left, r.top, r.right - r.left, r.bottom - r.top))
            return 1
        _user32().EnumDisplayMonitors(None, None, kind(each), 0)
    elif sys.platform == "darwin":
        with contextlib.suppress(OSError, AttributeError):
            found = _mac_screens()
    elif shutil.which("xrandr"):
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            said = subprocess.run(["xrandr", "--query"], capture_output=True, text=True, timeout=5).stdout
            for main, w, h, x, y in re.findall(r"^\S+ connected (primary )?(\d+)x(\d+)\+(\d+)\+(\d+)", said, re.MULTILINE):
                found.insert(0 if main else len(found), (int(x), int(y), int(w), int(h)))
            return found[:1] + sorted(found[1:])
    return sorted(found, key=lambda s: (s[:2] != (0, 0), s))


def _mac_screens() -> list[Screen]:
    """As the Mac's own window system gives them, in the points a browser counts in."""
    import ctypes

    class Rect(ctypes.Structure):
        _fields_ = [(n, ctypes.c_double) for n in ("x", "y", "width", "height")]
    graphics = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
    graphics.CGDisplayBounds.restype, graphics.CGDisplayBounds.argtypes = Rect, [ctypes.c_uint32]
    ids, count = (ctypes.c_uint32 * 16)(), ctypes.c_uint32()
    graphics.CGGetActiveDisplayList(16, ids, ctypes.byref(count))
    rects = [graphics.CGDisplayBounds(i) for i in ids[:count.value]]
    return [(int(r.x), int(r.y), int(r.width), int(r.height)) for r in rects]


def folder() -> Path:
    return suite.shared_folder().parent / PROFILE


def command(program: str, url: str, profile: Path, full: bool = False, screen: Screen | None = None) -> list[str]:
    """How the window is opened."""
    out = [program, f"--app={url}", f"--user-data-dir={profile}", "--no-first-run", "--no-default-browser-check"]
    if screen is not None:
        left, top, width, height = screen
        out += [f"--window-position={left + width // 10},{top + height // 10}", f"--window-size={width * 4 // 5},{height * 4 // 5}"]
    return out + (["--start-fullscreen"] if full else [])


def _ours(pid: Any) -> bool:
    """Whether this process is a window of ours that is still open: a number left behind may be anybody's by now. Not for Windows."""
    if not isinstance(pid, int) or pid <= 1 or sys.platform == "win32":
        return False
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        said = subprocess.run(["ps", "-ww", "-o", "stat=,command=", "-p", str(pid)], capture_output=True, text=True, timeout=5).stdout.strip()
        return bool(said) and not said.startswith("Z") and f"--user-data-dir={folder()}" in said
    return False


def _close_open_one() -> None:
    """The window that is open makes way for a new one: a browser that has one already ignores how the next is asked for."""
    note = folder() / NOTE
    pid = suite.read(note).get("pid")
    if not _ours(pid):
        return
    note.write_text(json.dumps({"pid": pid, "again": time.time()}), encoding="utf-8")       # whoever watches it is not to think it was closed
    os.kill(pid, signal.SIGTERM)            # as its own close button: it keeps its size and place
    until = time.monotonic() + 8
    while _ours(pid) and time.monotonic() < until:
        time.sleep(0.1)


def _shown(pid: Any) -> bool:
    """Whether this process, noted as our window by another start, has one open."""
    return bool(_windows(pid)) if sys.platform == "win32" and isinstance(pid, int) else _ours(pid)


def is_open(process: subprocess.Popen[bytes]) -> bool:
    """Whether the prompter's window is open still: this one, or the one that has taken its place."""
    if process.poll() is None:
        return True
    note = suite.read(folder() / NOTE)
    if note.get("pid") != process.pid:
        return _shown(note.get("pid"))
    again = note.get("again")
    return isinstance(again, (int, float)) and 0 <= time.time() - again < 20


GONE = 15.0


class PageGone:
    """
    A Mac's browser runs on when its last window is closed, so its process says nothing. The page does: it holds a line to
    the prompter, put away in the Dock too, and takes it up again in seconds after a break. Asked with how many there are.
    """

    def __init__(self) -> None:
        self.seen = False
        self.since: float | None = None

    def __call__(self, lines: int, now: float) -> bool:
        if lines:
            self.seen, self.since = True, None
        elif self.seen and self.since is None:
            self.since = now
        return self.since is not None and now - self.since >= GONE


def close(process: subprocess.Popen[bytes]) -> None:
    """Close it, or the one that has taken its place."""
    if process.poll() is None:
        process.terminate()
        return
    pid = suite.read(folder() / NOTE).get("pid")
    if _ours(pid):
        os.kill(pid, signal.SIGTERM)


def show(url: str, full: bool = False, display: int | None = None) -> subprocess.Popen[bytes] | None:
    """Open the window. Its process, or None (having said why) if it can't be."""
    program = browser()
    if program is None:
        print(f"No Chrome, Edge or Chromium here to show the window with: {url} opens in the usual browser")
        with contextlib.suppress(webbrowser.Error):
            webbrowser.open(url)
        return None
    screen = None
    if display is not None:
        there = screens()
        if 1 <= display <= len(there):
            screen = there[display - 1]
        else:
            print(f"There is no display {display} (found {len(there)}): the window opens where it was last")
    profile = folder()
    ours = sys.platform == "win32" and screen is not None      # put there by us: the browser counts in scaled pixels, and lands elsewhere
    try:
        profile.mkdir(parents=True, exist_ok=True)
        _close_open_one()
        process = subprocess.Popen(command(program, url, profile, full and not ours, None if ours else screen), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        (profile / NOTE).write_text(json.dumps({"pid": process.pid}), encoding="utf-8")
    except OSError as e:
        print(f"The window couldn't be opened ({e}): open {url} in a browser")
        return None
    if ours and screen is not None:
        _place(process, screen, full)
    return process


def _windows(pid: int) -> list[Any]:
    """The windows a process shows."""
    import ctypes
    from ctypes import wintypes
    user = _user32()
    found: list[Any] = []

    def each(window: Any, _data: Any) -> int:
        owner = wintypes.DWORD()
        user.GetWindowThreadProcessId(window, ctypes.byref(owner))
        if owner.value == pid and user.IsWindowVisible(window) and user.GetWindowTextLengthW(window):
            found.append(window)
        return 1
    user.EnumWindows(ctypes.WINFUNCTYPE(ctypes.c_int, wintypes.HWND, wintypes.LPARAM)(each), 0)
    return found


def _press_f11(window: Any) -> None:
    """Full screen or back, as a person would."""
    user = _user32()
    user.PostMessageW(window, 0x100, 0x7A, 1)
    user.PostMessageW(window, 0x101, 0x7A, 1)


def _move(window: Any, screen: Screen) -> None:
    """Put a window that isn't full screen on a screen."""
    left, top, width, height = screen
    user = _user32()
    user.ShowWindow(window, 9)              # SW_RESTORE: one that fills a screen can't be moved
    for _ in range(2):                      # the first move may change its scale, and so its size
        user.SetWindowPos(window, None, left + width // 10, top + height // 10, width * 4 // 5, height * 4 // 5, 0x14)


def _place(process: subprocess.Popen[bytes], screen: Screen, full: bool) -> None:
    """Put the window on a screen, once it is there."""
    until = time.monotonic() + 15
    while process.poll() is None and time.monotonic() < until:
        for window in _windows(process.pid)[:1]:
            _move(window, screen)
            if full:
                time.sleep(0.5)
                _press_f11(window)
            return
        time.sleep(0.2)


def forward(full: bool | None = None, wait: float = 15.0, display: int | None = None) -> bool:
    """
    Bring the window that is open to the front, full screen or not if that is said, on the screen that is said. False if there
    is none, or it can't be told on this system. A prompter answers before its window is there: that is waited for, because a second browser started
    beside the first takes its place, and the prompter would think its window was closed.
    """
    if sys.platform != "win32" or browser() is None:
        return False
    until = time.monotonic() + wait
    while True:
        pid = suite.read(folder() / NOTE).get("pid")
        found = _windows(pid) if isinstance(pid, int) else []
        if found or time.monotonic() >= until:
            break
        time.sleep(0.2)
    user = _user32()
    for window in found[:1]:
        if user.IsIconic(window):
            user.ShowWindow(window, 9)          # SW_RESTORE
        user.SetForegroundWindow(window)
        there = screens() if display is not None else []
        if display is not None and 1 <= display <= len(there) and not _is_on(window, there[display - 1]):
            was = _fills_screen(window)
            if was:
                _press_f11(window)
                time.sleep(0.5)
            _move(window, there[display - 1])
            time.sleep(0.5)
            if was if full is None else full:
                _press_f11(window)
        elif full is not None and full != _fills_screen(window):
            _press_f11(window)
    return bool(found)


def _where(window: Any) -> Screen:
    import ctypes
    from ctypes import wintypes
    r = wintypes.RECT()
    _user32().GetWindowRect(window, ctypes.byref(r))
    return (r.left, r.top, r.right - r.left, r.bottom - r.top)


def _fills_screen(window: Any) -> bool:
    """Whether a window is full screen (a maximized one leaves room for the taskbar, or has its frame still)."""
    return _where(window) in screens()


def _is_on(window: Any, screen: Screen) -> bool:
    """Whether the middle of a window is on a screen."""
    left, top, width, height = _where(window)
    x, y = left + width // 2, top + height // 2
    return screen[0] <= x < screen[0] + screen[2] and screen[1] <= y < screen[1] + screen[3]


def address(host: str, port: int) -> str:
    """Where the prompter is, asked from this computer."""
    return f"http://{'127.0.0.1' if host in ('', '0.0.0.0', '::', 'localhost') else host}:{port}/"


def has_one(port: int) -> bool:
    """Whether the prompter on this port was started with a window, which may still be on its way. Studio starts it without."""
    with contextlib.suppress(OSError, ValueError), urllib.request.urlopen(f"http://127.0.0.1:{port}/api/ping", timeout=2) as r:
        return json.loads(r.read().decode("utf-8")).get("window") is not False
    return True


def running(port: int) -> bool:
    """Whether a prompter of this computer's is open on this port: the file says so, and it answers."""
    said = suite.read(suite.shared_folder() / "running" / f"{suite.APP}.json")
    if said.get("port") != port:
        return False
    with contextlib.suppress(OSError, ValueError), urllib.request.urlopen(f"http://127.0.0.1:{port}/api/ping", timeout=2) as r:
        answer = json.loads(r.read().decode("utf-8"))
        return isinstance(answer, dict) and answer.get("app") == suite.APP and answer.get("pid", said.get("pid")) == said.get("pid")
    return False
