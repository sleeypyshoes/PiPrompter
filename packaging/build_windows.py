#!/usr/bin/env python3
"""Build PiPrompter for Windows: dist/PiPrompter and its installer.

    python packaging/build_windows.py --tools <folder> --model <folder> [--iscc <ISCC.exe>]

tools: ffmpeg.exe and ffprobe.exe (an LGPL build, with their DLL files) and rclone.exe. packaging/parts.py makes both folders.
model: vosk-model-small-en-gb-0.15, unpacked (https://alphacephei.com/vosk/models).

Needs this repo's requirements, bleak, anthropic, pyftpdlib and pyinstaller. The app is refused if it holds anything that may
not be passed on (third_party.py), or can't load all it needs.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import third_party

ROOT = Path(__file__).resolve().parents[1]
DIST, BUILD = ROOT / "dist", ROOT / "build"


def main() -> None:
    ap = argparse.ArgumentParser(description="Build PiPrompter for Windows")
    ap.add_argument("--tools", type=Path, required=True)
    ap.add_argument("--model", type=Path, required=True)
    ap.add_argument("--iscc", type=Path, help="Inno Setup's compiler: leave out for no installer")
    args = ap.parse_args()
    version = re.search(r'__version__ = "(.+)"', (ROOT / "src/autocue/__init__.py").read_text(encoding="utf-8"))[1]
    for need in (*(args.tools / f"{n}.exe" for n in ("ffmpeg", "ffprobe", "rclone")), args.model / "am"):
        if not need.exists():
            sys.exit(f"Not there: {need}")
    app = DIST / "PiPrompter"
    shutil.rmtree(app, ignore_errors=True)
    with tempfile.TemporaryDirectory() as tmp:
        models = Path(tmp) / "models"
        shutil.copytree(args.model, models / args.model.name)
        subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--distpath", str(DIST), "--workpath", str(BUILD),
                        str(ROOT / "packaging/piprompter.spec")], cwd=ROOT, check=True,
                       env={**os.environ, "PIPROMPTER_TOOLS": str(args.tools.resolve()), "PIPROMPTER_MODELS": str(models)})
    try:
        print("licences:", third_party.write(app, BUILD / "piprompter/PYZ-00.toc"))
    except third_party.Refused as exc:
        sys.exit(f"Refusing: {exc}")

    said = BUILD / "selftest.json"
    said.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        code = subprocess.run([str(app / "PiPrompter.exe"), "--selftest", str(said)], timeout=300, env={**os.environ, "PIPROMPTER_HOME": tmp}).returncode
    result = json.loads(said.read_text(encoding="utf-8")) if said.is_file() else {"ok": False, "checks": "it said nothing"}
    print(json.dumps(result, indent=2))
    if code or not result["ok"] or result["version"] != version:
        sys.exit("The app failed its own test")

    if args.iscc:
        subprocess.run([str(args.iscc), "/Q", f"/DAppVersion={version}", str(ROOT / "packaging/piprompter.iss")], cwd=ROOT, check=True)
        setup = DIST / f"PiPrompter-Setup-{version}.exe"
        digest = hashlib.sha256(setup.read_bytes()).hexdigest()
        Path(f"{setup}.sha256").write_text(f"{digest}  {setup.name}\n", encoding="utf-8")
        print(setup, f"{setup.stat().st_size:,} bytes", digest)


if __name__ == "__main__":
    main()
