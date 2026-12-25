"""
Which camera each clip of a recording is from, and which files are the
same clip. Cameras number their clips alike (every Sony has a
C0001.MP4), so a file's name says nothing about either.

A recording's footage lies in footage_<stamp>/ with a folder for each
camera that is known, its proxies in Proxy/ inside that, and
cameras.json saying which camera each folder is. Clips from a camera
that is not known lie at the top, as all clips did before 2026-12-22.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import cards, media

NOTE = "cameras.json"
PROXY = "Proxy"
DELIVERED = re.compile(r"Camera [A-Z] \((.+)\)")       # a camera's folder as the edit is sent it
SAMPLE = 64 << 10                       # what is compared of a long file, at each of three places
_PRINTS: dict[tuple[str, int, int, int], str] = {}
_BODIES: dict[tuple[str, int, int], tuple[str, str]] = {}
_DEVICE = re.compile(rb"<Device\b[^>]*>")


# ------------------------------------------------------------- one clip or two

def _print(path: Path, length: int) -> str:
    """A print of the first `length` bytes of a file: of all of them if short, of three places if long."""
    info = path.stat()
    key = (str(path), info.st_size, info.st_mtime_ns, length)
    if key not in _PRINTS:
        digest = hashlib.md5()
        with open(path, "rb") as f:
            for at in (0, max(0, length // 2 - SAMPLE // 2), max(0, length - SAMPLE)):
                f.seek(at)
                digest.update(f.read(min(SAMPLE, length - at)))
        if len(_PRINTS) > 5000:
            _PRINTS.clear()
        _PRINTS[key] = digest.hexdigest()
    return _PRINTS[key]


def fingerprint(path: Path) -> str:
    """What a clip is known by wherever it lies: its content, whatever it is called ("" if it cannot be read)."""
    try:
        size = path.stat().st_size
        return f"{size}:{_print(path, size)}"
    except OSError:
        return ""


def same(a: Path, b: Path) -> bool:
    """Whether two files are the one clip, whatever they are called."""
    try:
        size = a.stat().st_size
        return size == b.stat().st_size and _print(a, size) == _print(b, size)
    except OSError:
        return False


def replaces(new: Path, old: Path) -> bool:
    """Whether nothing is lost by putting one file where another is: it is the same, or the whole of one that was cut short."""
    try:
        size = old.stat().st_size
        return size <= new.stat().st_size and _print(new, size) == _print(old, size)
    except OSError:
        return False


def root(name: str) -> str:
    """The clip a file belongs to, by its name: C0001 for C0001.MP4, its sidecar C0001M01.XML and its proxy C0001S03.MP4 (or C0001_Proxy.MP4)."""
    stem = Path(name).stem
    if name.lower().endswith(".xml"):
        return re.sub(r"M\d\d$", "", stem)
    return re.sub(r"(S\d\d|_Proxy)$", "", stem, flags=re.IGNORECASE)


def body(path: Path, reach: int = 4 << 20) -> tuple[str, str]:
    """
    The camera a file says it is from, as (model, serial number), going
    by the file alone and not by what lies beside it. Sony writes both
    into its clips and their sidecars; others only the model, if that.
    Empty where it does not say.
    """
    try:
        info = path.stat()
        key = (str(path), info.st_size, info.st_mtime_ns)
        if key in _BODIES:
            return _BODIES[key]
        with open(path, "rb") as f:
            found = _DEVICE.search(f.read(reach))
            if found is None and info.st_size > reach:
                f.seek(max(0, info.st_size - reach))
                found = _DEVICE.search(f.read(reach))
    except OSError:
        return "", ""

    def said(what: bytes) -> str:
        value = re.search(rb"\b" + what + rb'="([^"]+)"', found.group(0)) if found else None
        return value.group(1).decode("utf-8", "replace") if value else ""
    if len(_BODIES) > 5000:
        _BODIES.clear()
    _BODIES[key] = (said(b"modelName"), said(b"serialNo")) if found else (media.model_noted(path), "")
    return _BODIES[key]


def of_one_clip(a: Path, b: Path) -> bool | None:
    """
    Whether two files with one clip's name (a clip and its proxy or
    sidecar) are of the one clip: True or False where they say so, by
    their camera or by when they were finished, None where they do not.
    """
    from ..ftpin import written
    one, two = body(a), body(b)
    if all(one) and all(two) and one != two or one[0] and two[0] and one[0] != two[0]:
        return False
    if a.suffix.lower() in media.VIDEO and b.suffix.lower() in media.VIDEO:
        ends = written(a), written(b)
        if None not in ends:
            return abs(ends[0] - ends[1]) <= 3.0    # type: ignore[operator]
    return True if all(one) and one == two else None


# ---------------------------------------------------------- a recording's footage

def notes(footage: Path) -> dict[str, dict[str, Any]]:
    """Which camera each folder of a recording's footage is: {folder: {id, name, model, serial, multicam}}."""
    try:
        found = json.loads((footage / NOTE).read_text(encoding="utf-8"))
        return {str(k): v for k, v in found.items() if isinstance(v, dict)}
    except (OSError, ValueError, AttributeError):
        return {}


def note(footage: Path, folder: str, about: dict[str, Any]) -> None:
    """Write down which camera a folder is."""
    footage.mkdir(parents=True, exist_ok=True)
    whole = {**notes(footage), folder: about}
    partial = footage / (NOTE + ".new")
    partial.write_text(json.dumps(whole, indent=1), encoding="utf-8")
    partial.replace(footage / NOTE)


def about(path: Path) -> dict[str, Any]:
    """What is known of the camera a clip in a recording's footage is from ({} if nothing is)."""
    folder = path.parent.parent if path.parent.name == PROXY else path.parent
    return notes(folder.parent).get(folder.name, {})


def label(path: Path) -> str:
    """What the camera of a clip in a recording's footage is called: by its folder, else by the model it says."""
    folder = path.parent.parent if path.parent.name == PROXY else path.parent
    if folder.name in notes(folder.parent):
        return folder.name
    delivered = DELIVERED.fullmatch(folder.name) or DELIVERED.fullmatch(folder.parent.name)
    return delivered.group(1) if delivered else media.device(path)


def folder_name(name: str) -> str:
    """A camera's name as a folder's, on any system."""
    plain = re.sub(r"\s+", " ", re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", name)).strip(" .")[:60].strip(" .") or "Camera"
    return plain + " camera" if plain.lower() == PROXY.lower() else plain


@dataclass
class Filed:
    """A file of a recording's footage: which camera it is from, and where in the delivered Footage folder it goes."""
    path: Path
    camera: str = ""            # its camera's letter ("" if it belongs to none)
    label: str = ""             # what the camera is called
    proxy: bool = False
    into: str = ""              # its folder in Footage


def _files(folder: Path) -> list[Path]:
    with contextlib.suppress(OSError):
        return sorted(p for p in folder.iterdir() if p.is_file() and p.name != NOTE and not p.name.endswith((".part", ".new")))
    return []


def folders(footage: Path) -> list[str]:
    """
    The camera folders in a recording's footage that hold anything. A
    delivered one may have more inside it, for clips of that camera
    whose names were taken ("Camera A (Canon)/Canon 2").
    """
    found: list[str] = []
    with contextlib.suppress(OSError):
        for d in sorted(d for d in footage.iterdir() if d.is_dir() and d.name != PROXY):
            inside = sorted(e for e in d.iterdir() if e.is_dir() and e.name != PROXY) if DELIVERED.fullmatch(d.name) else []
            found += [f.relative_to(footage).as_posix() for f in [d, *inside] if _files(f) or _files(f / PROXY)]
    return sorted(found)


def layout(footage: Path) -> list[Filed]:
    """
    Every file of a recording's footage with its camera. Clips are told
    apart by the camera folder they lie in, those at the top by the
    model they say; the camera with the most footage is A. With one
    camera the files are delivered as they always were, straight into
    Footage. Two files never go to one place.
    """
    said = notes(footage)
    found: list[tuple[Path, str, bool]] = []            # the file, its folder, whether it is a proxy
    for folder in ["", *folders(footage)]:
        found += [(p, folder, False) for p in _files(footage / folder)] + [(p, folder, True) for p in _files(footage / folder / PROXY)]
    groups: dict[str, str] = {}                         # folder -> the camera it is
    names: dict[str, str] = {}                          # camera -> what it is called
    models: dict[str, set[str]] = {}
    for folder in folders(footage):
        known = said.get(folder, {})
        delivered = DELIVERED.fullmatch(folder.split("/")[0]) if not known else None
        groups[folder] = str(known.get("id") or folder.split("/")[0])
        names.setdefault(groups[folder], delivered.group(1) if delivered else folder)
        if known.get("model"):
            models.setdefault(str(known["model"]), set()).add(groups[folder])
    loose: dict[str, str] = {}                          # a clip at the top -> its camera
    for path, folder, proxy in found:
        if not folder and not proxy and path.suffix.lower() in cards.CLIPS:
            model = media.device(path)
            same_model = models.get(model, set()) if model else set()
            top = said.get("", {})                      # the one camera the top is for, if it says no model
            loose[path.stem] = next(iter(same_model)) if len(same_model) == 1 else str(top["id"]) if top.get("id") and not model else "model:" + model
            names.setdefault(loose[path.stem], model or str(top.get("name") or ""))

    def whose(path: Path, folder: str) -> str | None:
        if folder:
            return groups[folder]
        own = max((stem for stem in loose if path.stem.startswith(stem)), key=len, default=None)
        return loose[own] if own is not None else None
    held: dict[str, int] = {}
    for path, folder, proxy in found:
        camera = whose(path, folder)
        if camera is not None and not proxy and path.suffix.lower() in cards.CLIPS:
            # A camera with nothing the edit can use comes after those with something
            held[camera] = held.get(camera, 0) + (path.stat().st_size if path.suffix.lower() in media.VIDEO else 0)
    ranked = sorted(held, key=lambda c: (-held[c], names[c], c))[:26]
    letters = {camera: chr(65 + n) for n, camera in enumerate(ranked)}
    out: list[Filed] = []
    taken: set[str] = set()
    aside: set[tuple[str, str]] = set()                 # a folder whose names are taken: it keeps a folder of its own
    placed: list[tuple[Filed, str, str]] = []
    # One camera's clips go straight into Footage; two of one name, and it has a folder, with another inside it
    plain = [f"{proxy}/{path.name}".lower() for path, folder, proxy in found if whose(path, folder) is not None]
    apart = len(ranked) > 1 or len(set(plain)) < len(plain)
    for path, folder, proxy in found:
        camera = whose(path, folder)
        letter = letters.get(camera or "", "")
        label = names.get(camera or "", "") if letter else ""
        top = f"Camera {letter} ({label or 'not said'})" if letter and apart else ""
        into = "/".join(filter(None, [top, PROXY if proxy else ""]))
        if f"{into}/{path.name}".lower() in taken:
            aside.add((top, folder))
        taken.add(f"{into}/{path.name}".lower())
        placed.append((Filed(path, letter, label, proxy, into), top, folder))
    for item, top, folder in placed:
        if (top, folder) in aside:
            item.into = "/".join(filter(None, [top, folder.split("/")[-1], PROXY if item.proxy else ""]))
        out.append(item)
    return out


def pick(wanted: str, found: list[tuple[str, Path]], proxy: bool = False) -> list[Path]:
    """
    Which of several files of one name a timeline means. wanted: the
    folder it lay in when the timeline was written (proxy: in its Proxy
    folder); found: (folder here, file) for each. The one in a folder of
    that name, else in a camera's folder that names it ("Camera A
    (ILCE-7M4)"), else the only one there is, or copies of one file.
    Two different files that nothing tells apart are both returned: it
    is for the person to say which, and never guessed.
    """
    def parts(folder: str) -> list[str]:
        return [p for p in folder.replace("\\", "/").split("/") if p]
    left = [f for f in found if wanted and wanted in parts(f[0])] \
        or [f for f in found if wanted and any(p.endswith(f"({wanted})") for p in parts(f[0]))] \
        or [f for f in found if "Session" not in parts(f[0])] or found        # the copies in Session are working files
    left = [f for f in left if (PROXY in parts(f[0])) == proxy] or left
    first = left[0][1]
    return [first] if all(same(first, path) for _, path in left[1:]) else [path for _, path in left]
