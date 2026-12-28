"""
An interview by link, which Studio makes: its guest and its host each record themselves, into a shoot folder of Studio's
with the name the person gave it. The cameras in multicam record with it, and this app follows them with a freestyle.
Studio says which folder and name that is, so that one call is one recording however often Record is pressed in it:
the freestyle takes the call's name, its session goes into the call's folder, and the next Record carries it on.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import shoot


@dataclass
class Interview:
    folder: Path
    name: str
    stamp: str = ""     # the recording made for it
    script: str = ""    # and the script that was made of that ("" until there is one)


def told(now: Interview | None, folder: object, name: object) -> Interview | None:
    """What Studio said the call is: None for no call. Raises ValueError for a folder that is not a shoot's."""
    if not folder:
        return None
    root = Path(str(folder))
    about: dict[str, Any] | None = shoot.load(root) if root.is_absolute() and root.is_dir() else None
    if not about:
        raise ValueError("That isn't a shoot folder")
    if now is not None and now.folder == root:
        now.name = str(name or now.name)
        return now
    return Interview(root, str(name or about.get("name") or "Interview"))
