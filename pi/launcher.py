#!/usr/bin/env python3
"""
Starts the PiPrompter, and is what goes back when an update doesn't start.

autocue.service runs this, never the prompter itself. It is put in ~/apps by the installer and is not part of an update,
so a broken update can't break it. It needs nothing but Python's own library.

Usually it finds the version that ~/apps/piprompter/current points at and becomes it. The updater (updates.py) asks
for a change by leaving ~/apps/update.json, whose "phase" is:

    ready   the new versions are installed and tried: change over at this start
    trial   changed over, not proven yet. The launcher stays, and watches
    done    both programs answered with the right version, and went on answering. The launcher stays until it has run for
            ten minutes ("settled"): one that keeps stopping before that is undone after all
    undo    going back, not finished yet
    undone  gone back: "why" says why

Each phase is written down before what it stands for is done, and doing it twice does no harm. So whenever the power
goes, the next start carries on from there, and both programs end up new or both old.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

HOME = Path(os.environ.get("PIPROMPTER_HOME") or Path.home())
STATE = HOME / "apps" / "update.json"
ROOTS = {"piprompter": HOME / "apps" / "piprompter", "multicam": HOME / "multicam" / "releases"}
LINKS = {"piprompter": HOME / "apps" / "piprompter" / "current", "multicam": HOME / "multicam" / "current"}
MARKS = {"piprompter": ".complete", "multicam": "release.json"}      # the last file an install writes
STARTS = 2              # how many times it may start without proving itself
LIMIT = float(os.environ.get("PIPROMPTER_LIMIT") or 120)     # seconds for both to answer, the camera program included
STEADY = float(os.environ.get("PIPROMPTER_STEADY") or 10)    # and how long they must go on answering
SETTLED = float(os.environ.get("PIPROMPTER_SETTLED") or 600)
RESTART = ["sudo", "-n", "systemctl", "restart", "multicam"]


def say(text: str) -> None:
    print(f"[launcher] {text}", flush=True)


# ------------------------------------------------------------------ on the card


def sync(folder: Path) -> None:
    if os.name == "posix":
        fd = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def write(path: Path, data: bytes) -> None:
    """All of it or none of it, and on the card before this returns."""
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    with part.open("wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    for last in (False,) * 40 + (True,):
        try:
            os.replace(part, path)
            break
        except PermissionError:     # Windows, where only the tests run: somebody is reading it this moment
            if last or os.name == "posix":
                raise
            time.sleep(0.05)
    sync(path.parent)


def read_state() -> dict[str, Any]:
    try:
        d = json.loads(STATE.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(state: dict[str, Any]) -> None:
    write(STATE, json.dumps(state, indent=1).encode())


def note(state: dict[str, Any]) -> None:
    """The same, where carrying on matters more than writing it down: a full card must not stop it going back."""
    try:
        save_state(state)
    except OSError as e:
        say(f"This couldn't be written down: {e}")


def pointed(app: str) -> str:
    """The version "current" points at, or nothing."""
    link = LINKS[app]
    try:
        # Windows (where only the tests run) has no links to spare: a small file says it there
        return Path(os.readlink(link)).name if os.name == "posix" else link.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def point(app: str, version: str) -> None:
    link = LINKS[app]
    if pointed(app) == version:
        return
    if os.name != "posix":
        write(link, version.encode())
        return
    link.parent.mkdir(parents=True, exist_ok=True)
    part = link.with_name("current.part")
    part.unlink(missing_ok=True)
    os.symlink(ROOTS[app] / version, part, target_is_directory=True)
    os.replace(part, link)
    sync(link.parent)


def python(app: str, version: str) -> Path:
    env = ROOTS[app] / version / "venv"
    return env / "bin" / "python" if os.name == "posix" else env / "Scripts" / "python.exe"


def whole(app: str, version: str) -> bool:
    """Installed to the end."""
    return bool(version) and (ROOTS[app] / version / MARKS[app]).is_file() and python(app, version).exists()


# --------------------------------------------------------------- the programs


def answer(url: str) -> str:
    """The version a program says it is running, or nothing."""
    if not url.startswith("http://127.0.0.1:"):
        return ""
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(url, timeout=3) as r:
            return str(json.loads(r.read(10_000)).get("version") or "")
    except (OSError, ValueError, AttributeError):
        return ""


def use(app: str, version: str, state: dict[str, Any]) -> None:
    """
    Make it the version that starts next. multicam has a command of its own for this, in each release, which keeps
    its own note of the version before. If that can't be run, its link is moved here: that is what counts.
    """
    if app == "multicam" and pointed(app) != version:
        for v in dict.fromkeys([state["from"].get(app, ""), state["to"].get(app, ""), version]):
            tool = ROOTS[app] / v / "app" / "install-linux.py"
            if not v or not tool.is_file():
                continue
            try:
                subprocess.run([sys.executable, str(tool), "--root", str(HOME / "multicam"), "use", version],
                               capture_output=True, timeout=60)
            except (OSError, subprocess.TimeoutExpired) as e:
                say(f"multicam's own switch didn't work: {e}")
            break
    point(app, version)


def restart_multicam() -> None:
    command = json.loads(os.environ["PIPROMPTER_RESTART"]) if "PIPROMPTER_RESTART" in os.environ else RESTART
    try:
        done = subprocess.run(command, capture_output=True, timeout=60)
        if done.returncode:
            say("multicam couldn't be restarted")
    except (OSError, subprocess.TimeoutExpired) as e:
        say(f"multicam couldn't be restarted: {e}")


def command(version: str) -> list[str]:
    return [str(python("piprompter", version)), "-m", "autocue.main", *sys.argv[1:]]


def environment() -> dict[str, str]:
    return {**os.environ, "PIPROMPTER_LAUNCHER": "1"}


class Child:
    """The prompter while it is being watched. Stopping the launcher stops it."""

    def __init__(self) -> None:
        self.process: subprocess.Popen[bytes] | None = None
        self.stopping = False
        for s in (signal.SIGTERM, signal.SIGINT):
            signal.signal(s, self._told)

    def _told(self, *_: Any) -> None:
        self.stopping = True
        if self.process and self.process.poll() is None:
            self.process.terminate()

    def start(self, version: str) -> None:
        self.process = subprocess.Popen(command(version), env=environment())

    def gone(self) -> bool:
        return self.process is None or self.process.poll() is not None

    def stop(self) -> None:
        if self.process is None or self.gone():
            return
        self.process.terminate()
        try:
            self.process.wait(15)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()

    def follow(self, limit: float | None = None) -> int | None:
        """Stay until it ends: it is the service now. None if it is still going after `limit` seconds."""
        try:
            return self.process.wait(limit) if self.process else 1
        except subprocess.TimeoutExpired:
            return None


# ----------------------------------------------------------- changing, going back


def undo(state: dict[str, Any], why: str) -> None:
    """Back to the versions before, with the settings as they were then. Twice over does no harm."""
    say(f"Going back: {why}")
    state.update(phase="undo", why=state.get("why") or why)
    note(state)
    for app, version in state["from"].items():
        use(app, version, state)
    for copy, place in state.get("settings", []):
        try:
            data = Path(copy).read_bytes()
            if data != Path(place).read_bytes():
                mode = Path(place).stat().st_mode & 0o777
                write(Path(place), data)
                os.chmod(place, mode)
        except OSError as e:
            say(f"A settings file couldn't be put back: {e}")
    if "multicam" in state["from"]:
        restart_multicam()
    state.update(phase="undone", at=int(time.time()))
    note(state)


def trial(state: dict[str, Any], child: Child) -> str:
    """Change over and watch. Returns nothing once it has proved itself, or why it is to be undone."""
    to = state["to"]
    for app, version in to.items():
        if not whole(app, version):
            return "the new version wasn't all there"
    for app, version in to.items():
        use(app, version, state)
    if "multicam" in to and answer(state["ask"]["multicam"]) != to["multicam"]:
        restart_multicam()
    end, good_since = time.monotonic() + LIMIT, None
    while not child.stopping:
        if child.gone():
            state["starts"] = int(state.get("starts") or 0) + 1
            note(state)
            if state["starts"] > STARTS:
                return "the new version kept stopping"
            child.start(to["piprompter"])
        good = all(answer(state["ask"][app]) == version for app, version in to.items())
        now = time.monotonic()
        good_since = (good_since or now) if good else None
        if good_since is not None and now - good_since >= STEADY:
            return ""
        if now > end:
            return "the new version didn't answer in time"
        time.sleep(0.5)
    return ""


def settle(state: dict[str, Any], child: Child) -> int | None:
    """An update that is in, until it has run for long enough. Returns the exit code, or None once it has been undone."""
    while True:
        if child.gone():
            child.start(state["to"]["piprompter"])
        code = child.follow(SETTLED)
        if code is None:
            state["settled"] = True
            note(state)
            return child.follow()
        if code == 0 or child.stopping:
            return code
        state["faints"] = int(state.get("faints") or 0) + 1
        note(state)
        if state["faints"] > STARTS:
            undo(state, "the new version kept stopping")
            return None
        time.sleep(1)


def carry_on(state: dict[str, Any]) -> int | None:
    """Whatever an update has left to do. Returns the exit code if the prompter ran from here, or None to start it as usual."""
    if state.get("phase") == "ready":
        state.update(phase="trial", starts=0)
        save_state(state)
    if state.get("phase") == "trial":
        child = Child()
        # What is started must have the new prompter's version to say, changed or not
        state["to"].setdefault("piprompter", pointed("piprompter"))
        why = trial(state, child)
        if child.stopping:
            return child.follow()
        if not why:
            state.update(phase="done", at=int(time.time()))
            note(state)
            say("The update is good")
            return settle(state, child)
        child.stop()
        undo(state, why)
    elif state.get("phase") == "done" and not state.get("settled") and state["to"].get("piprompter") == pointed("piprompter") and state["from"]:
        return settle(state, Child())
    elif state.get("phase") == "undo":
        undo(state, "")
    return None


def main() -> int:
    state = read_state()
    try:
        code = carry_on(state)
        if code is not None:
            return code
    except (KeyError, TypeError, AttributeError, ValueError, OSError) as e:
        say(f"The update couldn't be carried on with: {type(e).__name__}: {e}")
    version = pointed("piprompter")
    if not whole("piprompter", version):
        # It should never come to this, but a prompter that starts is worth more than the right one
        others = sorted((p.name for p in ROOTS["piprompter"].iterdir() if p.is_dir() and whole("piprompter", p.name)),
                        key=lambda v: [int(x) if x.isdigit() else 0 for x in v.split(".")])
        if not others:
            say("No version of the PiPrompter is installed here")
            return 1
        before = str((state.get("from") or {}).get("piprompter") or "")
        version = before if before in others else others[-1]
        say(f"The current version isn't whole: starting {version}")
    args = command(version)
    if os.name == "posix":
        os.execve(args[0], args, environment())
    return subprocess.call(args, env=environment())


if __name__ == "__main__":
    sys.exit(main())
