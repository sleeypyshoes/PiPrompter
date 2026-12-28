#!/usr/bin/env python3
"""Build PiPrompter for the Mac it runs on: dist/PiPrompter-X-mac-apple.dmg or PiPrompter-X-mac-intel.dmg.

    python packaging/parts.py
    python packaging/build_mac.py

Needs the packages build_windows.py does, and Pillow for the icon. The app is refused if it holds anything that may not be
passed on (third_party.py), can't load all it needs, or doesn't open its page when started from the finished disk image.
It isn't signed by Apple.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import parts
import third_party
import try_hearing

ROOT = Path(__file__).resolve().parents[1]
DIST, BUILD = ROOT / "dist", ROOT / "build"


def run(*command, **more) -> None:
    subprocess.run([str(c) for c in command], check=True, **more)


def disk_image(*command):
    """Run hdiutil, and again if it fails: macOS may still be looking through new files, and says "Resource busy" or "temporarily unavailable"."""
    for go in range(5):
        try:
            return run("hdiutil", *command)
        except subprocess.CalledProcessError:
            if go == 4:
                raise
            time.sleep(10)


def selftest(program: Path, version: str) -> None:
    said = BUILD / "selftest.json"
    said.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory() as home:
        code = subprocess.run([str(program), "--selftest", str(said)], timeout=300, env={**os.environ, "PIPROMPTER_HOME": home}).returncode
    result = json.loads(said.read_text(encoding="utf-8")) if said.is_file() else {"ok": False, "checks": "it said nothing"}
    print(json.dumps(result, indent=2))
    if code or not result["ok"] or result["version"] != version:
        sys.exit("The app failed its own test")


def opens(program: Path, version: str) -> None:
    """Started as a person's own, with nothing on the command line and a home of its own, it serves its pages."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as home:
        app = subprocess.Popen([str(program)], env={**os.environ, "HOME": home, "PATH": "/usr/bin:/bin:/usr/sbin:/sbin"})
        try:
            for _ in range(90):
                time.sleep(1)
                try:
                    with urllib.request.urlopen("http://127.0.0.1:8000/api/ping", timeout=3) as r:
                        said = json.loads(r.read())
                    if said.get("version") != version:
                        sys.exit(f"It answered {said}")
                    with urllib.request.urlopen("http://127.0.0.1:8000/", timeout=5) as r:
                        if b"PiPrompter" not in r.read():
                            sys.exit("It didn't serve its page")
                    print("it opened, and served its page")
                    return
                except OSError:
                    if app.poll() is not None:
                        break
            log = Path(home) / "PiPrompter/logs/piprompter.log"
            print(log.read_text(encoding="utf-8")[-5000:] if log.is_file() else "no log")
            sys.exit(f"It didn't open ({app.poll()})")
        finally:
            app.terminate()
            app.wait(30)


def main() -> None:
    if sys.platform != "darwin":
        sys.exit("Build the Mac app on a Mac")
    from PIL import Image

    version = re.search(r'__version__ = "(.+)"', (ROOT / "src/autocue/__init__.py").read_text(encoding="utf-8"))[1]
    tools, models = parts.PARTS / "tools", parts.PARTS / "model"
    for need in (*(tools / n for n in ("ffmpeg", "ffprobe", "rclone")), models / parts.MODEL / "am"):
        if not need.exists():
            sys.exit(f"Not there: {need}")
    folder, app = DIST / "PiPrompter", DIST / "PiPrompter.app"
    for old in (folder, app):
        shutil.rmtree(old, ignore_errors=True)
    BUILD.mkdir(exist_ok=True)
    icon = BUILD / "piprompter.icns"
    Image.open(ROOT / "packaging/piprompter-1024.png").save(icon)
    run(sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--distpath", DIST, "--workpath", BUILD, ROOT / "packaging/piprompter.spec",
        cwd=ROOT, env={**os.environ, "PIPROMPTER_TOOLS": str(tools), "PIPROMPTER_MODELS": str(models),
                       "PIPROMPTER_ICON": str(icon), "PIPROMPTER_VERSION": version})
    try:
        shutil.copyfile(third_party.write(folder, BUILD / "piprompter/PYZ-00.toc"), app / "Contents/Resources" / third_party.NOTICES)
    except third_party.Refused as exc:
        sys.exit(f"Refusing: {exc}")
    # Signed again, as a file was added. "-" is no one's signature: an Apple chip won't run a program without one
    run("codesign", "--force", "--deep", "--sign", "-", app)
    run("codesign", "--verify", "--deep", "--strict", app)

    image = DIST / f"PiPrompter-{version}-mac-{'apple' if platform.machine() == 'arm64' else 'intel'}.dmg"
    with tempfile.TemporaryDirectory() as tmp:
        run("ditto", app, Path(tmp) / app.name)
        os.symlink("/Applications", Path(tmp) / "Applications")
        disk_image("create", "-volname", "PiPrompter", "-srcfolder", tmp, "-format", "UDZO", "-ov", image)
    with tempfile.TemporaryDirectory() as tmp:
        disk_image("attach", image, "-nobrowse", "-readonly", "-mountpoint", Path(tmp) / "image")
        try:
            run("ditto", Path(tmp) / "image" / app.name, Path(tmp) / app.name)
        finally:
            run("hdiutil", "detach", Path(tmp) / "image")
        program = Path(tmp) / app.name / "Contents/MacOS/PiPrompter"
        selftest(program, version)
        opens(program, version)
        if not try_hearing.hears(program):
            sys.exit("It didn't hear what is said in a recording")
    digest = hashlib.sha256(image.read_bytes()).hexdigest()
    Path(f"{image}.sha256").write_text(f"{digest}  {image.name}\n", encoding="utf-8")
    print(image, f"{image.stat().st_size:,} bytes", digest)


if __name__ == "__main__":
    main()
