#!/usr/bin/env python3
"""What the apps need besides Python: dist/parts/tools (ffmpeg, ffprobe, rclone) and dist/parts/model (the speech model).

On a Mac it makes all of them. For Windows, run it on Linux first, which builds FFmpeg (it needs git, nasm, make and
gcc-mingw-w64-x86-64), then on Windows with that dist/parts/tools in place, which fetches the rest. FFmpeg is built from its
own source, without any GPL code.
"""

from __future__ import annotations

import hashlib
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

PARTS = Path(__file__).resolve().parents[1] / "dist/parts"
TOOLS, MODELS = PARTS / "tools", PARTS / "model"
OLDEST_MAC = "11.0"
FFMPEG, FFMPEG_COMMIT = "n7.1.1", "db69d06eeeab4f46da15030a80d539efb4503ca8"
CONFIGURE = "--disable-doc --disable-debug --disable-ffplay --disable-autodetect"
ON_A_MAC = "--enable-zlib --enable-videotoolbox --enable-audiotoolbox"
FOR_WINDOWS = """--arch=x86_64 --target-os=mingw32 --cross-prefix=x86_64-w64-mingw32- --enable-cross-compile --enable-shared --disable-static
 --enable-w32threads --extra-ldflags=-static-libgcc"""
RCLONE = "1.75.0"
RCLONE_SHA256 = {"windows-amd64": "203581f0a7baeae873f2347483a798c79e2eaf5c384a4e9d866aa374f1c89ac0",
                 "osx-arm64": "35e8f2a666ce789b29111db0dd843ddabc0d59c6b609d07bcaae5d1a07cba6f8",
                 "osx-amd64": "19edbb8e5e73096eb66e92a42abbc5c34bfa8981ea3986a53872c7eef85a22f4"}
MODEL = "vosk-model-small-en-gb-0.15"
MODEL_SHA256 = "eab539cf040c1dc907c9f10102cadd3011f17eb24c1c5f74b0460cc3e7e2804a"


def fetch(url: str, sha256: str, to: Path) -> Path:
    print("fetching", url, flush=True)
    with urllib.request.urlopen(url, timeout=120) as r, to.open("wb") as f:
        shutil.copyfileobj(r, f)
    if hashlib.sha256(to.read_bytes()).hexdigest() != sha256:
        sys.exit(f"{url} isn't the file this script was written for")
    return to


def ffmpeg(work: Path, options: str) -> Path:
    """Built in ``work``; returns the folder it was put in."""
    source, out = work / "ffmpeg", work / "out"
    subprocess.run(["git", "clone", "-q", "--depth", "1", "-b", FFMPEG, "https://github.com/FFmpeg/FFmpeg", str(source)], check=True)
    if subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=source, text=True).strip() != FFMPEG_COMMIT:
        sys.exit("FFmpeg's source isn't the one this script was written for")
    env = {**os.environ, "MACOSX_DEPLOYMENT_TARGET": OLDEST_MAC}
    subprocess.run(["./configure", f"--prefix={out}", *CONFIGURE.split(), *options.split()], cwd=source, env=env, check=True)
    subprocess.run(["make", f"-j{os.cpu_count() or 2}"], cwd=source, env=env, check=True)
    subprocess.run(["make", "install"], cwd=source, env=env, check=True)
    return out / "bin"


def rclone_and_model(work: Path, machine: str) -> None:
    program = "rclone.exe" if machine.startswith("windows") else "rclone"
    name = f"rclone-v{RCLONE}-{machine}"
    with zipfile.ZipFile(fetch(f"https://github.com/rclone/rclone/releases/download/v{RCLONE}/{name}.zip", RCLONE_SHA256[machine], work / "rclone.zip")) as z:
        (TOOLS / program).write_bytes(z.read(f"{name}/{program}"))
    with zipfile.ZipFile(fetch(f"https://alphacephei.com/vosk/models/{MODEL}.zip", MODEL_SHA256, work / "model.zip")) as z:
        z.extractall(MODELS)


def main() -> None:
    if sys.platform != "win32":         # there, FFmpeg is in place already
        shutil.rmtree(PARTS, ignore_errors=True)
    for folder in (TOOLS, MODELS):
        folder.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        if sys.platform == "win32":
            if not (TOOLS / "ffmpeg.exe").is_file():
                sys.exit("Build FFmpeg on Linux first (see above)")
            rclone_and_model(work, "windows-amd64")
            return
        made = ffmpeg(work, ON_A_MAC if sys.platform == "darwin" else FOR_WINDOWS)
        for program in made.iterdir():
            if program.suffix in ("", ".exe", ".dll"):
                shutil.copyfile(program, TOOLS / program.name)
        if sys.platform == "darwin":
            rclone_and_model(work, "osx-arm64" if platform.machine() == "arm64" else "osx-amd64")
    for program in TOOLS.iterdir():
        program.chmod(0o755)
    if sys.platform == "darwin":
        print(subprocess.check_output([str(TOOLS / "ffmpeg"), "-version"], text=True))


if __name__ == "__main__":
    main()
