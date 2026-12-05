"""
A finished session, handed to a computer on the same network.

The prompter lists what a recording's session is made of (the edit,
then the proxies, then the clips: the order Drive is sent in, and laid
out the same way) and serves each file. The computer's side is
`autocue.conform.pull`, which fetches them into a folder ready to edit
in. Nothing here needs the internet.
"""

from __future__ import annotations

from pathlib import Path


DEFAULTS: dict[str, object] = {"on": True, "to": "", "clips": True, "proxies": True}


def settings(saved: object) -> dict[str, object]:
    """What is saved, made whole and of the right kinds."""
    saved = saved if isinstance(saved, dict) else {}
    return {"on": bool(saved.get("on", True)), "to": str(saved.get("to") or "")[:80],
            "clips": bool(saved.get("clips", True)), "proxies": bool(saved.get("proxies", True))}


def files(session: Path, footage: Path | None = None, clips: bool = True, proxies: bool = True) -> list[tuple[str, Path]]:
    """
    Every file of a session as (where it goes in the folder, where it is
    here): the small ones first, so an editor can begin before the clips
    have arrived. The prompter's own working sound (Session/run_*.wav)
    is left out, as it is from Drive: the edit uses the copies in Audio.
    """
    from .conform.cli import camera_folders, places
    found: dict[str, Path] = {}
    cameras = camera_folders(footage) if footage is not None and footage.is_dir() else {}

    def add(folder: Path, under: str, skip_proxy: bool = False) -> None:
        if not folder.is_dir():
            return
        for path in sorted(p for p in folder.rglob("*") if p.is_file()):
            inside = path.relative_to(folder)
            if path.name.endswith(".part") or (skip_proxy and "Proxy" in inside.parts):
                continue
            if not under and inside.parts[:-1][-1:] == ("Session",) and path.name.startswith("run_"):
                continue
            found.setdefault("/".join(([under] if under else []) + list(inside.parts)), path)

    def sorted_in(folder: Path, under: str, tail: str = "") -> None:
        """A camera's folder for each file that has one: Footage/Camera A (model)/[Proxy/]clip."""
        if not folder.is_dir():
            return
        for path in sorted(p for p in folder.iterdir() if p.is_file() and not p.name.endswith(".part")):
            camera = cameras.get(path.name)
            found.setdefault("/".join([under] + ([camera] if camera else []) + ([tail] if tail else []) + [path.name]), path)
    add(session, "")
    if footage is not None:
        clips_in = places(session)["footage"].relative_to(session).as_posix()
        if cameras:
            if proxies:
                sorted_in(footage / "Proxy", clips_in, "Proxy")
            if clips:
                sorted_in(footage, clips_in)
        else:
            if proxies:
                add(footage / "Proxy", f"{clips_in}/Proxy")
            if clips:
                add(footage, clips_in, skip_proxy=True)
    return list(found.items())


def find(session: Path, footage: Path | None, wanted: str, clips: bool = True, proxies: bool = True) -> Path | None:
    """The file a computer asked for by its place in the folder: only ever one that is listed."""
    return next((path for inside, path in files(session, footage, clips, proxies) if inside == wanted), None)
