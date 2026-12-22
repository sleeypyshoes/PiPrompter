"""
Before anything is published: is there something in it that should not be public?

    python tools/release/check.py                      every version of every file not on GitHub yet
    python tools/release/check.py --range v1.0.0..HEAD

It reads each file in each commit of the range, not only the newest ones, because a push publishes them all.
Passwords, keys, home addresses, device addresses, private files and Sony's SDK stop it. Words that are private to
whoever is publishing (a name, a Wi-Fi network) are read from private-words.txt beside the signing key, one a line,
so that the list itself is never in here. What is found is named by kind and place, and never printed.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

HOME = Path.home() / ".piprompter-release"
WORDS = HOME / "private-words.txt"

KINDS: dict[str, bytes] = {
    "a private key": rb"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    "a key or token": rb"sk-ant-(?!api03-x|x)[A-Za-z0-9_-]{16}|gh[pousr]_[A-Za-z0-9]{20}|github_pat_[A-Za-z0-9_]{20}|AKIA[0-9A-Z]{16}"
                      rb"|AIza[0-9A-Za-z_-]{30}|GOCSPX-(?!secret)[A-Za-z0-9_-]{16}|\b1//0[A-Za-z0-9_-]{30}|tskey-[a-z]+-[A-Za-z0-9]{8}",
    "a Google client": rb"\b\d{10,}-[a-z0-9]{28,}\.apps\.googleusercontent\.com",
    "an email address": rb"[A-Za-z0-9._%+-]+@(?!users\.noreply\.|example\.|anthropic\.com)[A-Za-z0-9-]+\.(?:com|co\.uk|net|org|io|me)\b",
    "a home folder": rb"[A-Za-z]:[\\/]+Users[\\/]+(?!YourName|you\b|name\b|me\b|<)[A-Za-z0-9]+",
    "a Tailscale address": rb"\b(?!example\.|x\.)[a-z0-9-]+\.[a-z0-9-]+\.ts\.net\b|\b100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}\b",
    "a device address": rb"\b(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}\b",
    "Sony's SDK": rb"CrDeviceProperty|CrImageSize_|namespace SCRSDK|CameraRemote_SDK\.h|Cr_Core\.(?:dll|lib)",
}
# Written for tests: nobody's
MADE_UP = re.compile(rb"^(?:00:00:00:00:00:00|11:22:33:44:55:66|02:00:00:00:00:..|AA:BB:CC:..:..:..|me@gmail\.com)$", re.I)
FILES = re.compile(r"(^|/)(\.autocue\.yaml|\.autocue-[^/]+|client_secret[^/]*\.json|signing-key[^/]*|private-words\.txt|hotspot\.conf|"
                   r"[^/]*\.(pem|p12|pfx|jks|keystore)|id_(rsa|ed25519|ecdsa)|CrSDK[^/]*|libCr[^/]*)$|(^|/)CRSDK/", re.I)


def git(*args: str, data: bytes | None = None) -> bytes:
    return subprocess.run(["git", *args], input=data, capture_output=True, check=True).stdout


def private_words(path: Path) -> list[bytes]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    return [w.strip().lower().encode() for w in lines if len(w.strip()) >= 4 and not w.lstrip().startswith("#")]


def look(data: bytes, words: list[bytes]) -> list[str]:
    """The kinds of private thing in it."""
    found = [kind for kind, pattern in KINDS.items() if any(not MADE_UP.match(m.group()) for m in re.finditer(pattern, data))]
    low = data.lower()
    if any(re.search(rb"(?<![a-z0-9])" + re.escape(w) + rb"(?![a-z0-9])", low) for w in words):
        found.append("a word on your private list")
    return found


def check(rng: list[str], words: list[bytes]) -> tuple[int, list[tuple[str, str]]]:
    """How many things were read, and (kind, where) for each found."""
    names: dict[str, str] = {}
    for line in git("rev-list", "--objects", *rng).decode("utf-8", "replace").splitlines():
        sha, _, name = line.partition(" ")
        names.setdefault(sha, name)
    kinds = git("cat-file", "--batch-check=%(objectname) %(objecttype)", data="\n".join(names).encode()).decode().split("\n")
    read, found = 0, []
    for line in filter(None, kinds):
        sha, kind = line.split()
        if kind == "tree":
            continue
        read += 1
        where = names[sha] or f"the message of commit {sha[:7]}"
        if FILES.search(names[sha]):
            found.append(("a private file", where))
        data = git("cat-file", kind, sha)
        if kind == "commit":            # who made it is public in any case: their GitHub address
            data = data.partition(b"\n\n")[2]
        found += [(k, where) for k in look(data, words)]
    return read, sorted(set(found))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Look for private things in what is about to be published")
    parser.add_argument("--range", nargs="+", default=["HEAD", "--not", "--remotes=github"], help="which commits")
    parser.add_argument("--words", type=Path, default=WORDS)
    args = parser.parse_args(argv)
    words = private_words(args.words)
    if not words:
        print(f"No private words to look for: put your name, your Wi-Fi's name and so on in {args.words}, one a line.")
        return 2
    read, found = check(args.range, words)
    for kind, where in found:
        print(f"FOUND {kind}: {where}")
    print(f"{read} files and messages read. " + (f"{len(found)} to look at: don't publish yet." if found else "Nothing private found."))
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
