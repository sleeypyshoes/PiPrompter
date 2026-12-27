"""
Before an older version (0.11.15 or earlier) is put back: take the clips out of the shoot folders, to where that version
looks for them (footage_<stamp>, beside the recordings).

Those versions don't know that clips can lie in a shoot folder. They would not find them, and their "clear the edit"
deletes the whole folder, clips and all. Clips are only ever renamed on their own drive: none is copied, changed or
deleted, and one that would land on another is left where it is and said.

    python -m autocue.goback <folder of the recordings>          says what it would do
    python -m autocue.goback <folder of the recordings> --move   does it

It is safe with the prompter running and nothing being copied, and safe to run twice. This version finds the clips
there too, so putting it back on later needs nothing.
"""

import sys
from collections.abc import Callable
from pathlib import Path

from . import storage
from .conform.cli import places
from .projectfolder import homes


def shoots(media: Path) -> dict[str, Path]:
    """Each session that has a shoot folder: its stamp, and the folder."""
    found = {}
    for home in homes(media):               # with the sessions, and in each project's own folder (projectfolder.py)
        for path in sorted(home.glob("*/**/session_*.json")):
            root = home / path.relative_to(home).parts[0]
            if path.parent == places(root)["session"]:
                found.setdefault(path.stem.removeprefix("session_"), root)
    return found


def go_back(media: Path, move: bool, say: Callable[[str], None] = print) -> bool:
    """Do it, or only say it. Returns whether every clip is (or would be) where an older version finds it and can't clear it away."""
    moved, good = 0, True
    for stamp, root in shoots(media).items():
        inside, target = places(root)["footage"], media / f"footage_{stamp}"
        files = sorted(p for p in inside.rglob("*") if p.is_file()) if inside.is_dir() else []
        n = 0
        for path in files:
            to = target / path.relative_to(inside)
            if to.exists():
                say(f"LEFT: {path} (there is one of that name in {target.name})")
                good = False
                continue
            if move:
                to.parent.mkdir(parents=True, exist_ok=True)
                path.rename(to)
            n += 1
        if n:
            say(f"{root.name}: {n} file{'' if n == 1 else 's'} {'moved' if move else 'to move'} to {target.name}")
            moved += n
        for path in sorted(p for p in root.rglob("*") if p.is_file() and inside not in p.parents and p.suffix.lower() in storage.FILMED
                           and not storage.OUR_SOUND.fullmatch(p.name) and p.parent != places(root)["session"]):
            say(f"TAKE CARE: {path} was put there by someone. An older version deletes it if that session's edit is cleared")
            good = False
    say(f"{moved} file{'' if moved == 1 else 's'} {'moved' if move else 'to move. Nothing was changed: add --move to do it'}"
        if moved else "No clips to move")
    return good


def main(args: list[str]) -> int:
    folders = [a for a in args if not a.startswith("--")]
    if len(folders) != 1 or not Path(folders[0]).is_dir() or set(args) - {*folders, "--move"}:
        print("Use: python -m autocue.goback <folder of the recordings> [--move]")
        return 2
    return 0 if go_back(Path(folders[0]).resolve(), "--move" in args) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
