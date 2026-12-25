#!/usr/bin/env python3
"""What build_mac.py needs besides Python: dist/parts/tools (ffmpeg, ffprobe, rclone) and dist/parts/model (the speech model).

FFmpeg is built from its own source, without any GPL code. Needs git, Apple's command line tools and, on an Intel Mac, nasm.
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
OLDEST_MAC = "11.0"
FFMPEG, FFMPEG_COMMIT = "n7.1.1", "db69d06eeeab4f46da15030a80d539efb4503ca8"
CONFIGURE = "--disable-doc --disable-debug --disable-ffplay --disable-autodetect --enable-zlib --enable-videotoolbox --enable-audiotoolbox"
RCLONE = "1.75.0"
RCLONE_SHA256 = {"arm64": "35e8f2a666ce789b29111db0dd843ddabc0d59c6b609d07bcaae5d1a07cba6f8",
                 "amd64": "19edbb8e5e73096eb66e92a42abbc5c34bfa8981ea3986a53872c7eef85a22f4"}
MODEL = "vosk-model-small-en-gb-0.15"
MODEL_SHA256 = "eab539cf040c1dc907c9f10102cadd3011f17eb24c1c5f74b0460cc3e7e2804a"


def fetch(url: str, sha256: str, to: Path) -> Path:
    print("fetching", url, flush=True)
    with urllib.request.urlopen(url, timeout=120) as r, to.open("wb") as f:
        shutil.copyfileobj(r, f)
    if hashlib.sha256(to.read_bytes()).hexdigest() != sha256:
        sys.exit(f"{url} isn't the file this script was written for")
    return to


def main() -> None:
    if sys.platform != "darwin":
        sys.exit("Run this on a Mac")
    tools, model = PARTS / "tools", PARTS / "model"
    shutil.rmtree(PARTS, ignore_errors=True)
    tools.mkdir(parents=True)
    model.mkdir()
    chip = "arm64" if platform.machine() == "arm64" else "amd64"
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        name = f"rclone-v{RCLONE}-osx-{chip}"
        with zipfile.ZipFile(fetch(f"https://github.com/rclone/rclone/releases/download/v{RCLONE}/{name}.zip", RCLONE_SHA256[chip], work / "rclone.zip")) as z:
            (tools / "rclone").write_bytes(z.read(f"{name}/rclone"))
        with zipfile.ZipFile(fetch(f"https://alphacephei.com/vosk/models/{MODEL}.zip", MODEL_SHA256, work / "model.zip")) as z:
            z.extractall(model)
        source = work / "ffmpeg"
        subprocess.run(["git", "clone", "-q", "--depth", "1", "-b", FFMPEG, "https://github.com/FFmpeg/FFmpeg", str(source)], check=True)
        if subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=source, text=True).strip() != FFMPEG_COMMIT:
            sys.exit("FFmpeg's source isn't the one this script was written for")
        env = {**os.environ, "MACOSX_DEPLOYMENT_TARGET": OLDEST_MAC}
        subprocess.run(["./configure", *CONFIGURE.split()], cwd=source, env=env, check=True)
        subprocess.run(["make", f"-j{os.cpu_count() or 2}", "ffmpeg", "ffprobe"], cwd=source, env=env, check=True)
        for program in ("ffmpeg", "ffprobe"):
            shutil.copyfile(source / program, tools / program)
    for program in tools.iterdir():
        program.chmod(0o755)
    print(subprocess.check_output([str(tools / "ffmpeg"), "-version"], text=True))


if __name__ == "__main__":
    main()
