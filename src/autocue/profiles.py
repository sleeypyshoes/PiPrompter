"""
Sound profiles (HANDOVER-sound.md, Part D): a named set of every sound
cleaning setting and, if one was recorded, its room tone. "Home office",
"Shed", "On location". One is in use at a time; changing a setting
changes the profile in use, so it is always as it was last left.

Kept in the settings file as `sound_profiles: {current, list: {name:
{settings, room, made}}}`; room tones as `<takes>/profiles/<name>.wav`.
Choosing a profile puts its settings into the cleaning and its room tone
in place as the one kept (so it goes with the next recordings, however
long ago it was recorded: it is that place's room).

Out of the box there is one profile, "Default", with whatever the
settings are and no room tone.
"""

from __future__ import annotations

import json
import re
import shutil
import time
from pathlib import Path
from typing import Any

DEFAULT = "Default"
MOST = 20               # profiles kept at most
NOT_KEPT = ("auto", "processing", "noise_level")    # how the prompter works (or shown, not kept), not how a place sounds


def safe_name(name: object) -> str:
    """A profile's name as typed, tidied: no slashes or odd characters, at most 40 long. Empty if nothing is left."""
    text = re.sub(r"[^\w .,'&()-]", "", str(name or "")).strip().lstrip(".").strip()     # no hidden files, no ..
    return re.sub(r"\s+", " ", text)[:40]


class Profiles:
    def __init__(self, folder: Path, room_file: Path) -> None:
        self.folder, self.room_file = Path(folder), Path(room_file)
        self.current = DEFAULT
        self.items: dict[str, dict[str, Any]] = {}

    # ------------------------------------------------------------ kept

    def load(self, saved: object, settings: dict[str, Any]) -> None:
        """From the settings file; with nothing saved, one Default profile of the settings as they are."""
        items = saved.get("list") if isinstance(saved, dict) else None
        self.items = {}
        for name, item in (items or {}).items() if isinstance(items, dict) else []:
            clean = safe_name(name)
            if clean and isinstance(item, dict) and isinstance(item.get("settings"), dict):
                self.items[clean] = {"settings": dict(item["settings"]), "room": bool(item.get("room")) and self.room_of(clean).is_file(),
                                     "made": float(item.get("made") or 0)}
        if not self.items:
            self.items[DEFAULT] = {"settings": self._kept(settings), "room": False, "made": time.time()}
        wanted = saved.get("current") if isinstance(saved, dict) else None
        self.current = wanted if wanted in self.items else next(iter(self.items))

    def dump(self) -> dict[str, Any]:
        return {"current": self.current, "list": {n: dict(i) for n, i in self.items.items()}}

    def room_of(self, name: str) -> Path:
        return self.folder / f"{safe_name(name)}.wav"

    @staticmethod
    def _kept(settings: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in settings.items() if k not in NOT_KEPT}

    # ------------------------------------------------------------ changes

    def follow(self, settings: dict[str, Any]) -> None:
        """The settings were changed: the profile in use takes them."""
        if self.current in self.items:
            self.items[self.current]["settings"] = self._kept(settings)

    def use(self, name: str) -> dict[str, Any]:
        """Choose a profile. Returns its settings; its room tone becomes the one kept."""
        if name not in self.items:
            raise KeyError(f"No profile called {name}")
        self.current = name
        item = self.items[name]
        if item["room"] and self.room_of(name).is_file():
            self._room_in(self.room_of(name))
        return dict(item["settings"])

    def save_as(self, name: object, settings: dict[str, Any], with_room: bool = True) -> str:
        """A new profile (or one written over) of these settings and the room tone kept now. It is then the one in use."""
        clean = safe_name(name)
        if not clean:
            raise ValueError("Give the profile a name")
        if clean not in self.items and len(self.items) >= MOST:
            raise ValueError(f"There are {MOST} profiles already: delete one first")
        room = False
        if with_room and self.room_file.is_file():
            self.folder.mkdir(parents=True, exist_ok=True)
            shutil.copy2(self.room_file, self.room_of(clean))
            room = True
        self.items[clean] = {"settings": self._kept(settings), "room": room, "made": time.time()}
        self.current = clean
        return clean

    def keep_room(self) -> None:
        """A room tone was just recorded: it is the profile in use's room tone from now on."""
        if self.current in self.items and self.room_file.is_file():
            self.folder.mkdir(parents=True, exist_ok=True)
            shutil.copy2(self.room_file, self.room_of(self.current))
            self.items[self.current]["room"] = True

    def rename(self, old: str, new: object) -> str:
        clean = safe_name(new)
        if old not in self.items:
            raise KeyError(f"No profile called {old}")
        if not clean:
            raise ValueError("Give the profile a name")
        if clean != old and clean in self.items:
            raise ValueError(f"There is a profile called {clean} already")
        self.items = {(clean if n == old else n): i for n, i in self.items.items()}
        if self.room_of(old).is_file() and clean != old:
            self.room_of(old).replace(self.room_of(clean))
        if self.current == old:
            self.current = clean
        return clean

    def delete(self, name: str) -> None:
        """Delete a profile (never the last one). Deleting the one in use moves to the first left."""
        if name not in self.items:
            raise KeyError(f"No profile called {name}")
        if len(self.items) == 1:
            raise ValueError("The last profile cannot be deleted")
        del self.items[name]
        self.room_of(name).unlink(missing_ok=True)
        if self.current == name:
            self.current = next(iter(self.items))

    def _room_in(self, room: Path) -> None:
        """A profile's room tone becomes the one kept, as if just recorded."""
        from .soundcheck import levels
        self.room_file.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(room, self.room_file)
        self.room_file.with_suffix(".json").write_text(json.dumps({"made": time.time(), "from": self.current, **levels(room)}),
                                                       encoding="utf-8")

    # ------------------------------------------------------------ for the screens

    def state(self) -> dict[str, Any]:
        return {"current": self.current,
                "list": [{"name": n, "room": i["room"], "preset": i["settings"].get("preset"), "made": i["made"]}
                         for n, i in self.items.items()]}
