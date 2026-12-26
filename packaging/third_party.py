"""What the Windows and Mac apps hold that isn't ours, and under which licences: THIRD-PARTY-NOTICES.txt. A part that may not be
passed on, or has no licence text, stops the build (build_windows.py, build_mac.py)."""

from __future__ import annotations

import ast
import importlib.metadata as metadata
import os
import re
import subprocess
import sys
from pathlib import Path

MAC = sys.platform == "darwin"
ROOT = Path(__file__).resolve().parents[1]
TEXTS = Path(__file__).with_name("licences")
NOTICES = "THIRD-PARTY-NOTICES.txt"
# GPL libraries FFmpeg is often built with, and Steinberg's ASIO
NO = re.compile(r"(x26[45]|xvid|postproc|vidstab|rubberband|frei0r|fdk.?aac|libreadline|asio(?=[-.\w]*\.dll))", re.I)
# Not Python packages, or ones that forgot their text: name, licence, files
PARTS = [("Vosk {VOSK} and its speech model", "Apache License 2.0", ("vosk.txt", *(() if MAC else ("vosk-windows.txt",)), "apache-2.0.txt")),
         ("PortAudio", "MIT", ("portaudio.txt",)), ("rclone", "MIT", ("rclone.txt",)),
         ("ONNX Runtime", "MIT", ("onnxruntime.txt",)), ("OpenSSL", "Apache License 2.0 (above, under Vosk)", ()), ("Expat", "MIT", ("expat.txt",)),
         ("libffi", "MIT", ("libffi.txt",)), ("zlib", "zlib", ("zlib.txt",)), ("libmpdec", "BSD 2-Clause", ("libmpdec.txt",))]
TOLD = {"vosk"}
NO_TEXT = {"sherpa-onnx-core": "apache-2.0.txt", "pyobjc-core": "pyobjc.txt", "pyobjc-framework-libdispatch": "pyobjc.txt"}


class Refused(Exception):
    pass


def refused(app: Path) -> list[str]:
    return sorted(str(p.relative_to(app)) for p in app.rglob("*") if p.is_file() and NO.search(p.name))


def modules(app: Path, toc: Path) -> set[str]:
    """The top-level names of every Python module in it: in the .exe (PyInstaller's list) and beside it."""
    listed = {entry[0].split(".")[0] for entry in ast.literal_eval(toc.read_text(encoding="utf-8"))[1]}
    return listed | {p.name.split(".")[0] for p in (app / "_internal").iterdir()}


def python_licence() -> Path:
    """On Windows beside Python itself, elsewhere among its own files."""
    beside = Path(sys.base_prefix) / "LICENSE.txt"
    return beside if beside.is_file() or sys.platform == "win32" else Path(os.__file__).with_name("LICENSE.txt")


def package(d: metadata.Distribution) -> tuple[str, str, str]:
    """A Python package's name, licence and licence text."""
    name, texts = d.metadata["Name"], []
    for f in d.files or []:
        if re.match(r"(licen[cs]e|copying|notice|authors)", f.name, re.I) and f.suffix not in (".py", ".pyc") and f.locate().is_file():
            text = f.locate().read_text(encoding="utf-8", errors="replace").strip()
            if text not in texts:
                texts.append(text)
    if not texts and name in NO_TEXT:
        texts.append((TEXTS / NO_TEXT[name]).read_text(encoding="utf-8").strip())
    if not texts:
        raise Refused(f"no licence text for {name}")
    kinds = [c.split("::")[-1].strip() for c in d.metadata.get_all("Classifier") or [] if c.startswith("License ::")]
    kind = d.metadata.get("License-Expression") or ", ".join(kinds) or (d.metadata.get("License") or "see the text").split("\n")[0]
    return f"{name} {d.version}", kind, "\n\n".join(texts)


def write(app: Path, toc: Path) -> Path:
    if bad := refused(app):
        raise Refused(f"may not be passed on: {', '.join(bad)}")
    inside = modules(app, toc)
    if "PyInstaller" in inside:
        raise Refused("PyInstaller's own modules (GPL) are in it")
    ffmpeg = subprocess.run([str(app / "_internal/tools" / ("ffmpeg" if MAC else "ffmpeg.exe")), "-hide_banner", "-version"], capture_output=True, text=True, timeout=60).stdout
    if "configuration:" not in ffmpeg or re.search(r"--enable-(gpl|nonfree)", ffmpeg):
        raise Refused(f"FFmpeg is not an LGPL build: {ffmpeg[:500]}")
    read = lambda *names: "\n\n".join((TEXTS / n).read_text(encoding="utf-8").strip() for n in names)     # noqa: E731
    dists = {d.lower() for module, ds in metadata.packages_distributions().items() if module in inside for d in ds} - TOLD
    parts = [("FFmpeg", "LGPL 2.1 or later", read("ffmpeg-source-mac.txt" if MAC else "ffmpeg-source.txt", "LGPL-2.1.txt").replace("{BUILD}", ffmpeg.strip())),
             (f"Python {sys.version.split()[0]}", "PSF License 2.0", python_licence().read_text(encoding="utf-8").strip()),
             *((name.replace("{VOSK}", metadata.version("vosk")), kind, read(*files)) for name, kind, files in PARTS),
             *(package(metadata.distribution(d)) for d in sorted(dists)),
             ("PyInstaller's starter program", "GPL 2.0 or later, with an exception that allows it in any app", "The program file begins with the starter program of PyInstaller (https://pyinstaller.org)."),
             ("Inter", "SIL Open Font License 1.1", (ROOT / "src/autocue/static/gg/gg-LICENSE-Inter.txt").read_text(encoding="utf-8").strip()),
             ("Jost", "SIL Open Font License 1.1", (ROOT / "src/autocue/static/gg/gg-LICENSE-Jost.txt").read_text(encoding="utf-8").strip()),
             ("The script's fonts", "SIL Open Font License 1.1", (ROOT / "src/autocue/static/fonts/LICENCE.txt").read_text(encoding="utf-8").strip())]
    rule = "=" * 78
    text = ["PiPrompter is built on Autocue by Ed Nutting, under the MIT License (see LICENSE). It holds the software and fonts below,",
            "which belong to their authors and come under their own licences.", "", *(f"  {name}: {kind}" for name, kind, _ in parts)]
    for name, kind, body in parts:
        text += ["", rule, f"{name}: {kind}", rule, "", body]
    out = app / "_internal" / NOTICES
    out.write_text("\n".join(text) + "\n", encoding="utf-8")
    return out
