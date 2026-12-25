"""
What is on a camera's card, whoever made the camera. Sony's keep their
clips in M4ROOT/CLIP; the others in numbered folders in DCIM, each
maker with names of its own. A card is only ever read.
"""

from __future__ import annotations

import contextlib
import re
from pathlib import Path

from . import media

RAW = (".crm", ".nev", ".r3d")          # Canon's and Nikon's RAW: kept and delivered, but the edit cannot use them
SMALL = (".lrf", ".lrv")                # the small copy of a clip DJI and GoPro cameras make: an MP4 under another name
CLIPS = media.VIDEO + RAW
# Where a Sony card keeps its clips: at the top of an exFAT card (SDXC, CFexpress), under PRIVATE on others
SONY = (Path("M4ROOT") / "CLIP", Path("PRIVATE") / "M4ROOT" / "CLIP")
MAKERS = (("DJI", r"DJI_\d{3}"), ("GoPro", r"\d{3}GOPRO"), ("Canon", r"\d{3}(CANON|EOS\w{2})"), ("Canon", r"\d{3}EOSR\w*"),
          ("Nikon", r"\d{3}(NIKON|NC\w{3}|NZ\w{3}|NIK\w{2})"), ("Panasonic", r"\d{3}_PANA"), ("Sony", r"\d{3}MSDCF"))
NAMES = (("DJI", r"DJI_\d.*"), ("GoPro", r"(G[XHLPS]\d{6}|GOPR\d{4})"), ("Canon", r"MVI_\d{4}.*"), ("Nikon", r"DSC_\d{4}"),
         ("Panasonic", r"P\d{7}"))
PHONES = re.compile(r"\d{3}(APPLE|ANDRO|_{5})", re.IGNORECASE)      # copied off a phone: numbered like a camera's, and is not one
SPLIT_AT = 3_500_000_000                # a file shorter than this was not cut off by the camera to begin another
OURS = ("Autocue",)                     # a drive recordings are kept on is no card, whatever else is on it


def _dirs(folder: Path) -> list[Path]:
    with contextlib.suppress(OSError):
        return sorted(d for d in folder.iterdir() if d.is_dir())
    return []


def _films(folder: Path) -> list[Path]:
    with contextlib.suppress(OSError):
        return sorted(p for p in folder.iterdir() if p.suffix.lower() in CLIPS + SMALL and not p.name.startswith(".") and p.is_file())
    return []


def _maker(folder: Path) -> str:
    """Whose folder one of DCIM's is: by its name, else (a camera's own numbering, renamed) by its files'. "" if no camera's."""
    for maker, name in MAKERS:
        if re.fullmatch(name, folder.name, re.IGNORECASE):
            return maker
    if not re.fullmatch(r"\d{3}\w{5}", folder.name) or PHONES.fullmatch(folder.name):
        return ""
    stems = [p.stem.upper() for p in _films(folder)]
    for maker, name in NAMES:
        if any(re.fullmatch(name, stem) for stem in stems):
            return maker
    return "Camera" if any(re.fullmatch(r"\w{4}\d{4}", stem) for stem in stems) else ""


def _numbered(dcim: Path) -> list[tuple[Path, str]]:
    return [(d, maker) for d in _dirs(dcim) if (maker := _maker(d))]


def card_at(mount: Path | str) -> Path | None:
    """
    The folder a camera card mounted there keeps its clips in, if it is
    one: Sony's CLIP, or DCIM. A card just formatted in the camera has
    nothing in them yet, or not even CLIP: it is a card all the same.
    """
    top = Path(mount)
    sony = next((top / clips for clips in SONY if (top / clips.parent).is_dir()), None)
    if sony is not None:
        return sony
    if any((top / name).is_dir() for name in OURS):
        return None
    with contextlib.suppress(OSError):
        if _numbered(top / "DCIM") or not any(p for p in (top / "DCIM").iterdir() if not p.name.startswith(".")):
            return top / "DCIM"
    return None


def maker(card: Path) -> str:
    """Who made the camera a card is from ("" if it does not say)."""
    if card.name != "DCIM":
        return "Sony"
    return next((who for _d, who in _numbered(card) if who != "Camera"), "")


def films(card: Path) -> list[Path]:
    """Every film file on a card, or in a folder of clips: clips, RAW and small copies."""
    if card.name != "DCIM":
        return _films(card)
    # Canon's newer cameras keep some of theirs beside DCIM, a folder a reel
    reels = [reel for top in ("XFVC", "CRM") for reel in _dirs(card.parent / top) if reel.name.upper().startswith("REEL_")]
    return [p for folder in [*(d for d, _who in _numbered(card)), *reels] for p in _films(folder)]


def small_of(path: Path, others: set[str]) -> str | None:
    """
    The clip a small copy is of, by its name without the ending; None if
    the file is a clip itself. others: the names in the same folder.
    """
    stem, suffix = path.stem, path.suffix.lower()
    if suffix in SMALL:
        gopro = re.fullmatch(r"GL(\d{6})", stem, re.IGNORECASE)
        if gopro:
            return next((Path(n).stem for n in sorted(others) if re.fullmatch(rf"G[XH]{gopro[1]}\.MP4", n, re.IGNORECASE)), "GX" + gopro[1])
        return stem
    if suffix in media.VIDEO and stem.lower().endswith("_proxy"):       # Canon
        return stem[:-6]
    if suffix == ".mp4" and any(n.lower() == f"{stem}.mov".lower() for n in others):
        return stem                     # Nikon's, of a RAW clip in a MOV. Of one in an NEV it is what the edit can use: the clip
    return None


def kept_as(path: Path, others: set[str] | None = None) -> str:
    """
    What a file is called once it is off the card: its own name, but for
    a small copy, which is an MP4 and says it is a proxy (editors go by
    the ending, and it may have its clip's very name).
    """
    if path.suffix.lower() not in SMALL + (".mp4",) or path.stem.lower().endswith("_proxy"):
        return path.name
    if others is None:
        others = {p.name for p in _films(path.parent)}
    of = small_of(path, others)
    return path.name if of is None else f"{of}_Proxy.MP4"


def sorted_out(card: Path) -> tuple[list[Path], dict[Path, list[Path]], list[Path]]:
    """A card's clips, the small copies of each, and the small copies whose clip is not there."""
    found = films(card)
    names: dict[Path, set[str]] = {}
    for path in found:
        names.setdefault(path.parent, set()).add(path.name)
    small = {path: of for path in found if (of := small_of(path, names[path.parent])) is not None}
    clips = [path for path in found if path not in small]
    by_name = {(path.parent, path.stem.lower()): path for path in clips}
    copies: dict[Path, list[Path]] = {}
    alone = []
    for path, of in small.items():
        clip = by_name.get((path.parent, of.lower()))
        if clip is None:
            alone.append(path)
        else:
            copies.setdefault(clip, []).append(path)
    return clips, copies, alone


def recordings(clips: list[Path], seconds) -> list[list[Path]]:
    """
    Clips as recordings: cameras cut a long one into several files.
    GoPro numbers the parts (GX010007, GX020007); of the others a file
    is the next part if the one before it, in the same folder, was
    about as large as cards or cameras let a file be, and it began as
    that ended. seconds: how long a clip runs, by its path (or None).
    """
    found: list[list[Path]] = []
    chapters: dict[tuple[Path, str], list[Path]] = {}
    for path in clips:
        gopro = re.fullmatch(r"(?:G[XHS](\d\d)(\d{4})|GOPR(\d{4})|GP(\d\d)(\d{4}))", path.stem, re.IGNORECASE)
        if gopro:
            number = gopro[2] or gopro[3] or gopro[5]
            key = (path.parent, number)
            if key not in chapters:
                chapters[key] = []
                found.append(chapters[key])
            chapters[key].append(path)
            chapters[key].sort(key=lambda p: (not p.stem.upper().startswith("GOPR"), p.stem.upper()))
            continue
        before = found[-1][-1] if found else None
        if before is not None and before.parent == path.parent and path.suffix.lower() == before.suffix.lower():
            with contextlib.suppress(OSError):
                was, now = before.stat(), path.stat()
                length = seconds(path) if was.st_size >= SPLIT_AT else None
                if length is not None and abs(now.st_mtime - length - was.st_mtime) <= 4:    # FAT keeps time to 2 s
                    found[-1].append(path)
                    continue
        found.append([path])
    return found


def raw_said(paths: list[Path]) -> str:
    """What to say of RAW clips, which the edit cannot use ("" if there are none)."""
    raw = [p for p in paths if p.suffix.lower() in RAW]
    if not raw:
        return ""
    twins = {(p.parent, p.stem.lower()) for p in paths if p.suffix.lower() in media.VIDEO}
    alone = [p for p in raw if (p.parent, p.stem.lower()) not in twins]
    kinds = " and ".join(sorted({p.suffix[1:].upper() for p in raw}))
    said = f"{len(raw)} RAW clip{'' if len(raw) == 1 else 's'} ({kinds}) kept and delivered, but the edit can't use RAW"
    return said + (": set the camera to MP4 or MOV" if alone else ": it uses the MP4 the camera made of each")
