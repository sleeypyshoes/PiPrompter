"""
Write pi/requirements.lock: every Python package the prompter runs on the Pi with, at its exact version, and the
checksum of each file PyPI has for it. pip then refuses anything else, so an update brings the same packages to
every Pi. Run it after changing pi/requirements.in:

    python tools/release/lock.py

A package with no ready-made file for the Pi is built here once into pi/wheels, which goes with the release: the Pi
never builds anything.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

PI = Path(__file__).resolve().parents[2] / "pi"
PYTHONS = ("cp311", "cp312", "cp313", "cp314")


def fits(name: str) -> bool:
    """A wheel for 64-bit Raspberry Pi OS, or for anything."""
    if not name.endswith(".whl"):
        return False
    python, abi, platform = name[:-4].split("-")[-3:]
    if platform != "any" and not re.search(r"linux.*aarch64", platform):
        return False
    return "py3" in python or any(p in python for p in PYTHONS) or abi == "abi3"


def files(name: str, version: str) -> list[str]:
    with urllib.request.urlopen(f"https://pypi.org/pypi/{name}/{version}/json", timeout=30) as r:
        return sorted(f["digests"]["sha256"] for f in json.load(r)["urls"] if fits(f["filename"]) and not f.get("yanked"))


def built(name: str, version: str) -> list[str]:
    folder = PI / "wheels"
    stem = re.sub(r"[-_.]+", "_", name).lower()

    def have() -> list[Path]:
        return [w for w in folder.glob("*.whl") if w.name.lower().startswith(f"{stem}-{version}-")]
    if not have():
        subprocess.run([sys.executable, "-m", "pip", "wheel", "-q", "--no-deps", "-w", str(folder), f"{name}=={version}"], check=True)
    if not have() or not have()[0].name.endswith("-none-any.whl"):
        raise SystemExit(f"{name} {version} has no file for the Pi, and what was built here is not for every computer")
    return [hashlib.sha256(w.read_bytes()).hexdigest() for w in have()]


def main() -> None:
    lines = ["# Written by tools/release/lock.py from requirements.in: don't edit it here"]
    for line in (PI / "requirements.in").read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        name, version = line.strip().split("==")
        found = files(name, version) or built(name, version)
        lines.append(f"{name}=={version} \\\n    " + " \\\n    ".join(f"--hash=sha256:{h}" for h in found))
        print(name, version, len(found))
    (PI / "requirements.lock").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
