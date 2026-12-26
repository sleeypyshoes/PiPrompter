#!/usr/bin/env python3
"""Try the finished Setup file on Windows as a person would: install, open, install again over it, remove.

    python packaging/try_setup.py dist/PiPrompter-Setup-X.exe

It installs for the user who runs it: for a build machine, not for a computer that has PiPrompter.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import try_hearing

QUIET = ["/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"]
APP = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs/PiPrompter"
OWN = Path.home() / "PiPrompter"


def need(true: object, what: str) -> None:
    print("ok  " if true else "FAIL", what, flush=True)
    if not true:
        log = OWN / "logs/piprompter.log"
        said = log.read_text(encoding="utf-8")[-5000:] if log.is_file() else "no log"
        print(said.encode("ascii", "replace").decode())         # a build machine's console has few letters
        sys.exit(1)


def answer(page: str) -> bytes:
    with urllib.request.urlopen(f"http://127.0.0.1:8000{page}", timeout=3) as r:
        return r.read()


def opened(version: str) -> bool:
    for _ in range(90):
        time.sleep(1)
        try:
            return json.loads(answer("/api/ping"))["version"] == version and b"PiPrompter" in answer("/")
        except OSError:
            continue
    return False


def main() -> None:
    setup = Path(sys.argv[1]).resolve()
    version = re.search(r"Setup-(.+)\.exe", setup.name)[1]
    if sys.platform != "win32" or APP.exists():
        sys.exit("For a Windows computer without PiPrompter")
    program = APP / "PiPrompter.exe"
    need(subprocess.run([setup, *QUIET], timeout=600).returncode == 0 and program.is_file(), "installs")
    need(try_hearing.hears(program), "hears what is said in a recording")
    app = subprocess.Popen([program])
    need(opened(version), "opens, and serves its page")
    second = subprocess.run([program], timeout=120)
    need(second.returncode == 0 and app.poll() is None, "opened again, it goes to the open one")
    time.sleep(10)
    need(app.poll() is None, "is still open a while after")
    need(subprocess.run([setup, *QUIET], timeout=600).returncode != 0 and app.poll() is None, "an open one is left alone by Setup")
    subprocess.run(["taskkill", "/F", "/T", "/PID", str(app.pid)], check=True)
    app.wait(30)
    mine = OWN / "mine.txt"
    mine.write_text("a script", encoding="utf-8")
    need(subprocess.run([setup, *QUIET], timeout=600).returncode == 0 and program.is_file(), "installs again over itself")
    need(subprocess.run([APP / "unins000.exe", *QUIET], timeout=600).returncode == 0, "is removed")
    for _ in range(60):
        if not program.exists():
            break
        time.sleep(1)
    need(not program.exists() and mine.is_file(), "the program is gone, the person's own files are not")


if __name__ == "__main__":
    main()
