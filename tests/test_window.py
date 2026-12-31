"""--fullscreen, --window and --display, and a second start while it is open (window.py). No window is opened by these tests."""

import asyncio
import json
import subprocess
import sys
import threading
from types import SimpleNamespace

import pytest

from autocue import main as main_mod
from autocue import suite, window


class Process:
    pid = 1

    def __init__(self):
        self.ended = None

    def poll(self):
        return self.ended

    def terminate(self):
        self.ended = -1


@pytest.fixture
def shared(tmp_path, monkeypatch):
    monkeypatch.setenv("GORILLAGEAR_STUDIO_DIR", str(tmp_path / "Studio"))
    monkeypatch.chdir(tmp_path)
    return tmp_path


def start(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["autocue", *args])
    main_mod.main()


class TestHowItIsOpened:
    def test_the_command(self, tmp_path):
        full = window.command("chrome", "http://127.0.0.1:8000/", tmp_path, True, (1000, 0, 2000, 1000))
        assert full[:3] == ["chrome", "--app=http://127.0.0.1:8000/", f"--user-data-dir={tmp_path}"]
        assert "--window-position=1200,100" in full and "--window-size=1600,800" in full and full[-1] == "--start-fullscreen"
        plain = window.command("chrome", "x", tmp_path)
        assert not any("position" in a or "fullscreen" in a for a in plain)         # it opens where it was last

    def test_a_display_that_is_not_there_and_no_browser_are_said(self, shared, monkeypatch, capsys):
        opened = []
        monkeypatch.setattr(window, "browser", lambda: "chrome")
        monkeypatch.setattr(window, "screens", lambda: [(0, 0, 100, 100)])
        monkeypatch.setattr(window.subprocess, "Popen", lambda args, **_: opened.append(args) or Process())
        assert window.show("http://x/", display=2) is not None and "no display 2" in capsys.readouterr().out and len(opened) == 1
        monkeypatch.setattr(window, "browser", lambda: None)
        usual = []
        monkeypatch.setattr(window.webbrowser, "open", usual.append)
        assert window.show("http://x/") is None and "usual browser" in capsys.readouterr().out and usual == ["http://x/"]

    def test_where_it_is_asked_from_this_computer(self):
        assert window.address("0.0.0.0", 8000) == "http://127.0.0.1:8000/" and window.address("10.0.0.2", 81) == "http://10.0.0.2:81/"


class TestASecondStart:
    @pytest.mark.parametrize("there", [True, False])
    def test_the_open_one_comes_to_the_front_and_there_is_no_second(self, there, shared, monkeypatch, capsys):
        shown = []
        monkeypatch.setattr(window, "running", lambda port: port == 8123)
        monkeypatch.setattr(window, "forward", lambda full=None, wait=15.0, display=None: there and full is True and wait == 15.0)
        monkeypatch.setattr(window, "has_one", lambda port: there)        # with none to wait for, one is opened at once
        monkeypatch.setattr(window, "show", lambda *a: shown.append(a))
        monkeypatch.setattr(main_mod, "AutocueApp", lambda **_: pytest.fail("a second one was started"))
        start(monkeypatch, "--port", "8123", "--fullscreen")
        assert "already open" in capsys.readouterr().out and shown == ([] if there else [("http://127.0.0.1:8123/", True, None)])

    def test_a_running_file_left_behind_is_not_believed(self, shared):
        suite.Presence(None).opened(9)              # nothing answers there
        assert not window.running(9) and not window.running(8000)

    def test_both_ways_at_once_are_refused(self, shared, monkeypatch, capsys):
        with pytest.raises(SystemExit):
            start(monkeypatch, "--window", "--fullscreen")


class TestTwoStartsAtOnceOnWindows:
    """Its icon pressed twice: the second start comes while the first one's window is still on its way."""

    @pytest.fixture
    def windows(self, shared, monkeypatch):
        """Which windows each process has, on a computer that says it is Windows."""
        there = {}
        monkeypatch.setattr(window.sys, "platform", "win32")
        monkeypatch.setattr(window, "browser", lambda: "chrome")
        monkeypatch.setattr(window, "_windows", lambda pid: there.get(pid, []))
        monkeypatch.setattr(window, "_user32", lambda: SimpleNamespace(IsIconic=lambda w: False, SetForegroundWindow=lambda w: None))
        window.folder().mkdir(parents=True)
        return there

    def test_the_second_waits_for_the_first_ones_window(self, windows, monkeypatch):
        """No second browser is started beside one that is still opening."""
        def later(_seconds):
            (window.folder() / window.NOTE).write_text(json.dumps({"pid": 5}), encoding="utf-8")
            windows[5] = ["window"]
        monkeypatch.setattr(window.time, "sleep", later)
        assert window.forward()

    def test_it_gives_up_when_there_is_none(self, windows):
        """A window that never comes is opened by the caller."""
        assert not window.forward(wait=0)

    def test_a_window_another_start_opened_keeps_the_prompter_open(self, windows):
        """The first browser gave way to the second's: that window is the prompter's now."""
        first = Process()
        first.ended = 0
        (window.folder() / window.NOTE).write_text(json.dumps({"pid": 5}), encoding="utf-8")
        assert not window.is_open(first)
        windows[5] = ["window"]
        assert window.is_open(first)


class TestTheOpenWindowGoesToTheScreenAskedFor:
    """30 Dec: the script went full screen on the laptop, not on the prompter's screen beside it."""

    LAPTOP, GLASS = (0, 0, 1920, 1200), (1920, 0, 1920, 1080)

    @pytest.fixture
    def desk(self, shared, monkeypatch):
        """A pretend Windows with one window on it, which can be moved, and full screen by F11."""
        it = SimpleNamespace(at=(100, 100, 800, 600), kept=None, screens=[self.LAPTOP, self.GLASS], moves=0)

        def on():
            x, y = it.at[0] + it.at[2] // 2, it.at[1] + it.at[3] // 2
            return next(s for s in it.screens if s[0] <= x < s[0] + s[2] and s[1] <= y < s[1] + s[3])

        def key(_window, message, which, _more):
            if (message, which) == (0x100, 0x7A):
                it.at, it.kept = (it.kept, None) if it.kept else (on(), it.at)

        def move(_window, _after, left, top, width, height, _how):
            assert it.kept is None, "a full screen window can't be moved"
            it.at, it.moves = (left, top, width, height), it.moves + 1
        monkeypatch.setattr(window.sys, "platform", "win32")
        monkeypatch.setattr(window, "browser", lambda: "chrome")
        monkeypatch.setattr(window, "screens", lambda: it.screens)
        monkeypatch.setattr(window, "_windows", lambda pid: ["window"])
        monkeypatch.setattr(window, "_where", lambda w: it.at)
        monkeypatch.setattr(window.time, "sleep", lambda s: None)
        monkeypatch.setattr(window, "_user32", lambda: SimpleNamespace(
            IsIconic=lambda w: False, SetForegroundWindow=lambda w: None, ShowWindow=lambda w, how: None, PostMessageW=key, SetWindowPos=move))
        window.folder().mkdir(parents=True)
        (window.folder() / window.NOTE).write_text(json.dumps({"pid": 5}), encoding="utf-8")
        return it

    @pytest.mark.parametrize("full_already", [False, True])
    def test_it_is_moved_and_fills_that_screen(self, desk, full_already):
        if full_already:
            desk.at, desk.kept = self.LAPTOP, desk.at
        assert window.forward(True, display=2) and desk.at == self.GLASS
        assert window.forward(True, display=1) and desk.at == self.LAPTOP       # and back

    def test_one_that_is_there_already_is_left_alone(self, desk):
        desk.at, desk.kept = self.GLASS, (2000, 100, 800, 600)
        assert window.forward(True, display=2) and desk.at == self.GLASS and not desk.moves

    @pytest.mark.parametrize("display", [None, 2])
    def test_with_no_such_screen_it_opens_as_it_always_has(self, desk, display):
        desk.screens = [self.LAPTOP]
        assert window.forward(True, display=display) and desk.at == self.LAPTOP and not desk.moves

    def test_a_second_start_passes_the_screen_on(self, shared, monkeypatch):
        asked = []
        monkeypatch.setattr(window, "running", lambda port: True)
        monkeypatch.setattr(window, "has_one", lambda port: True)
        monkeypatch.setattr(window, "forward", lambda *a, **k: asked.append((a, k)) or True)
        start(monkeypatch, "--fullscreen", "--display", "2")
        assert asked == [((True,), {"wait": 15.0, "display": 2})]


class TestClosingTheWindow:
    async def test_it_closes_the_prompter_but_never_in_the_middle_of_a_read(self, monkeypatch):
        process, app = Process(), main_mod.AutocueApp.__new__(main_mod.AutocueApp)
        app.show, app.running = lambda: process, True
        app.server = SimpleNamespace(is_prompting=True, free=SimpleNamespace(on=False))
        real = asyncio.sleep
        monkeypatch.setattr(main_mod.asyncio, "sleep", lambda _s: real(0.01))
        task = asyncio.create_task(app._window())
        await real(0.05)
        assert app.running and not task.done()
        process.ended = 0
        await real(0.05)
        assert app.running                          # still reading
        app.server.is_prompting = False
        await task
        assert not app.running

    async def test_the_prompter_stopping_closes_the_window(self):
        process, app = Process(), main_mod.AutocueApp.__new__(main_mod.AutocueApp)
        app.show, app.running, app.server = lambda: process, True, SimpleNamespace(is_prompting=False)
        task = asyncio.create_task(app._window())
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert process.ended == -1


def test_the_file_beside_the_window_says_which_it_is(shared, monkeypatch):
    monkeypatch.setattr(window, "browser", lambda: "chrome")
    monkeypatch.setattr(window.subprocess, "Popen", lambda args, **_: Process())
    window.show("http://x/")
    assert json.loads((window.folder() / window.NOTE).read_text()) == {"pid": 1}


@pytest.mark.skipif(sys.platform == "win32", reason="there the open window comes to the front")
class TestOneWindow:
    """Tried with Chrome and Edge: a second start with the same profile adds a window, and full screen isn't listened to."""

    @pytest.fixture
    def browser(self, shared, monkeypatch):
        """A stand-in for the browser: it stays until it is told to go."""
        program = shared / "browser"
        program.write_text("#!/bin/sh\nwhile :; do sleep 0.05; done\n")
        program.chmod(0o755)
        monkeypatch.setattr(window, "browser", lambda: str(program))
        opened = []
        yield opened
        for p in opened:
            p.kill()
            p.wait()

    def test_the_open_one_makes_way_and_the_prompter_goes_on(self, browser):
        browser.append(window.show("http://x/"))
        assert window.is_open(browser[0])
        reaper = threading.Thread(target=browser[0].wait)       # the prompter's own watch
        reaper.start()
        browser.append(window.show("http://x/", full=True))
        reaper.join(5)
        assert browser[0].poll() is not None and browser[1].args[-1] == "--start-fullscreen"
        assert window.is_open(browser[0])                       # its place is taken: not closed
        window.close(browser[0])
        browser[1].wait(5)
        assert not window.is_open(browser[0])

    def test_a_number_left_behind_is_left_alone(self, browser):
        other = subprocess.Popen(["sleep", "30"])
        try:
            window.folder().mkdir(parents=True)
            (window.folder() / window.NOTE).write_text(json.dumps({"pid": other.pid}))
            browser.append(window.show("http://x/"))
            assert other.poll() is None
        finally:
            other.kill()
            other.wait()


def test_on_a_mac_the_page_says_when_it_is_closed():
    gone = window.PageGone()
    assert not gone(0, 0) and not gone(0, 100)      # it has not opened yet
    assert not gone(1, 101) and not gone(0, 102) and not gone(0, 110) and not gone(1, 112)       # a break
    assert not gone(0, 200) and gone(0, 200 + window.GONE)
