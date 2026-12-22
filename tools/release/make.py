"""
Make the PiPrompter's part of a release: the program, as it is in the commit you are on.

    python tools/release/make.py [--out folder]

It leaves piprompter-v<version>.tar.gz and plan.json, which says which multicam it goes with and what's new
(pi/release.json, changed with each version). GitHub runs this for a version's tag, then signs and publishes it
(.github/workflows/release.yml). Run here it is only a try-out.
"""

from __future__ import annotations

import argparse
import gzip
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src" / "autocue"))      # releases.py by itself: the rest needs packages

import releases  # noqa: E402

# What goes to the Pi: the program, what it needs, and whose it is. No tests, no tools
SHIPPED = ["src", "pi", "pyproject.toml", ".autocue.default.yaml", "LICENSE", "NOTICE.md", "README.md"]


def git(*args: str) -> bytes:
    return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, check=True).stdout


def our_version() -> str:
    text = git("show", "HEAD:src/autocue/__init__.py").decode()
    found = re.search(r'^__version__ = "([^"]+)"$', text, re.M)
    if not found:
        raise SystemExit("No version in src/autocue/__init__.py")
    releases.version(found[1])
    return found[1]


def make(out: Path, tag: str = "") -> Path:
    ver = our_version()
    if tag and tag != f"v{ver}":
        raise SystemExit(f"The tag is {tag}, but this is version {ver}")
    plan = json.loads(git("show", "HEAD:pi/release.json"))
    releases.version(plan["multicam"])
    if not str(plan["notes"]).strip():
        raise SystemExit("pi/release.json doesn't say what's new")
    out.mkdir(parents=True, exist_ok=True)
    tar = git("-c", "core.autocrlf=false", "archive", "--format=tar", f"--prefix=piprompter-{ver}/", "HEAD", *SHIPPED)
    file = out / f"piprompter-v{ver}.tar.gz"
    file.write_bytes(gzip.compress(tar, 9, mtime=0))
    (out / "plan.json").write_text(json.dumps({"piprompter": ver, "multicam": plan["multicam"], "python": plan["python"],
                                               "notes": str(plan["notes"]).strip()}), encoding="utf-8")
    return file


def main() -> int:
    parser = argparse.ArgumentParser(description="Make the PiPrompter's part of a release (nothing is signed or published)")
    parser.add_argument("--out", type=Path, default=Path.home() / ".piprompter-release" / "try-out")
    parser.add_argument("--tag", default="", help="must be the version's")
    args = parser.parse_args()
    try:
        file = make(args.out, args.tag)
    except (releases.ReleaseError, KeyError, ValueError) as e:
        raise SystemExit(f"pi/release.json or the version isn't right: {e}") from e
    print(f"{file.name}  {file.stat().st_size} bytes  SHA-256 {releases.sha256(file)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
