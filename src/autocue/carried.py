"""
The settings that come along to the reader's other machine.

GORILLAGEAR Studio on two linked machines swaps two small files in the
suite's shared folder. In settings-piprompter.json the prompter lists what
was ever changed here and when, and in settings-for-piprompter.json Studio
leaves what is newer on the other machine. Each file has one writer, so
neither needs a lock. For every setting the latest change counts. What was
chosen before anybody kept count has the time 1, so it goes to a machine
where nothing was chosen, and where something was, that stays.

Only what is about the reader is in it. What is about one machine stays
there: text size, mirroring and margins (its screen and its glass), sound
devices and levels, folders, the network, PINs and keys, and whether the
microphone may listen between reads. Nothing in it sends sound away or
costs money: whether to clean online is left out too.

Without Studio, or with one machine, this is a list nobody reads.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import cleaning, suite
from .config import DEFAULT_CONFIG, get_config_path, load_config, save_config
from .ending import CHOICES as END_QUIETS
from .mover import FASTEST, SLOWEST, STEADY, VOICE
from .safefile import write_safely

if TYPE_CHECKING:
    from .server import WebServer

VERSION = 1
EVERY = 3.0                 # seconds between looks
THEMES = ("midnight", "dark", "light", "purple", "blue")
FONTS = ('"Merriweather", Georgia, serif', '"Crimson Pro", Georgia, serif', '"Playfair Display", Georgia, serif', "Georgia, serif",
         "system-ui, sans-serif")
COLOURS = ("highlightColor", "textColor", "dimColor", "backgroundColor")
# Of the cleaning: online cleaning sends the sound away and costs credit, and whether it is cleaned by itself is about how
# much one machine has to do. It came along until 0.33.0, and a laptop stopped cleaning because its Pi was set not to
STAYS = ("enhance", "processing", "auto")


def _number(low: float, high: float, whole: bool = False) -> Callable[[object], bool]:
    kinds = int if whole else (int, float)
    return lambda v: isinstance(v, kinds) and not isinstance(v, bool) and low <= v <= high     # type: ignore[operator]


def _one_of(*choices: object) -> Callable[[object], bool]:
    return lambda v: any(v == c and type(v) is type(c) for c in choices)


def _switch(v: object) -> bool:
    return isinstance(v, bool)


def _pace(v: object) -> bool:
    return v is None or _number(SLOWEST, FASTEST)(v)


# Where each is kept in the settings file, and what it may be. A screen's own choices, nothing more
PLAIN: dict[tuple[str, str], Callable[[object], bool]] = {
    ("display", "fontFamily"): _one_of(*FONTS),
    ("display", "lineHeight"): _number(1, 3),
    ("display", "pastLines"): _number(0, 5, whole=True),
    ("display", "futureLines"): _number(3, 20, whole=True),
    ("display", "showEyeLine"): _switch,
    ("tracking", "skip_headers"): _switch,
    ("tracking", "restrict_vocabulary"): _switch,
    ("tracking", "follow"): _one_of("smooth", "classic"),
    ("tracking", "scroll_feel"): _one_of("slower", "normal", "quicker"),
    ("tracking", "mover"): _one_of(VOICE, STEADY),
    ("tracking", "steady_wpm"): _pace,
    ("tracking", "learned_wpm"): _pace,
    ("line_check", "shorten_pauses"): _number(0, 10),
    ("line_check", "end_quiet"): _one_of(*END_QUIETS),
    ("line_check", "audio_bits"): _one_of(32, 24, 16),
}


def _look(display: dict[str, Any]) -> dict[str, Any]:
    """The theme and the script's four colours: one choice, or one machine's text could land on the other's background."""
    return {"theme": display.get("theme"), **{c: str(display.get(c, "")).lower() for c in COLOURS}}


def _is_look(v: object) -> bool:
    return (isinstance(v, dict) and set(v) == {"theme", *COLOURS} and v["theme"] in THEMES
            and all(isinstance(v[c], str) and re.fullmatch(r"#[0-9a-f]{6}", v[c]) for c in COLOURS))


def _cleaning(saved: object) -> dict[str, Any]:
    """All of it is one choice: a preset is what its settings are together."""
    return {k: v for k, v in cleaning.settings_of(saved).items() if k not in STAYS}


def _is_cleaning(v: object) -> bool:
    return isinstance(v, dict) and _cleaning(v) == v


def now_in(config: Any) -> dict[str, Any]:
    """Every setting that comes along, as it is in this settings file."""
    values = {f"{part}.{name}": (config.get(part) or {}).get(name) for part, name in PLAIN}
    return {**values, "look": _look(config.get("display") or {}), "cleaning": _cleaning(config.get("cleaning"))}


def makes_sense(name: str, value: object) -> bool:
    if name == "look":
        return _is_look(value)
    if name == "cleaning":
        return _is_cleaning(value)
    part, _, key = name.partition(".")
    check = PLAIN.get((part, key))
    return check is not None and check(value)


def put(config: Any, name: str, value: Any) -> None:
    """One setting into the settings file's contents."""
    if name == "look":
        config["display"].update(value)
    elif name == "cleaning":
        config["cleaning"] = cleaning.settings_of(config.get("cleaning"), value)
    else:
        part, _, key = name.partition(".")
        config[part][key] = value
        if name == "tracking.skip_headers":         # the screens have it as well
            config["display"]["skipHeaders"] = value


def listed(path: Path) -> dict[str, dict[str, Any]] | None:
    """What is in one of the two files. None if it isn't there, is damaged or was made by a newer version."""
    found = suite.read(path)
    values = found.get("values")
    if found.get("version") != VERSION or not isinstance(values, dict):
        return None
    out = {k: v for k, v in values.items()
           if isinstance(v, dict) and "value" in v and isinstance(v.get("at"), int) and not isinstance(v["at"], bool)}
    said = out.get("cleaning", {}).get("value")
    if isinstance(said, dict):          # one written before those stayed: the rest of it is as good as ever
        out["cleaning"] = {**out["cleaning"], "value": {k: v for k, v in said.items() if k not in STAYS}}
    return out


class Carried:
    """Keeps the list, and takes what is newer. Args: server, clock (seconds since 1970)."""

    def __init__(self, server: WebServer, clock: Callable[[], float] = time.time) -> None:
        self.server, self.clock = server, clock
        self._seen: tuple[Any, ...] = ()

    @property
    def own(self) -> Path:
        return suite.shared_folder() / "settings-piprompter.json"

    @property
    def waiting(self) -> Path:
        return suite.shared_folder() / "settings-for-piprompter.json"

    def _stamps(self) -> tuple[Any, ...]:
        def stamp(path: Path) -> tuple[int, int] | None:
            try:
                found = path.stat()
                return found.st_mtime_ns, found.st_size
            except OSError:
                return None
        return stamp(get_config_path()), stamp(self.own), stamp(self.waiting)

    def free(self) -> bool:
        """Never in the middle of a read or a recording, nor while a choice made here is still to be written down."""
        s = self.server
        return not (s._busy_with() or s.mover._saving is not None)

    async def look(self) -> list[str]:
        """Note what was changed here, then take what is newer. Returns the names of what was taken."""
        stamps = self._stamps()
        if stamps == self._seen or not self.free():
            return []
        config = load_config()
        mine, taken = self._put_together(config)
        if taken and not save_config(config):
            return []               # tried again at the next look
        self._write(mine)
        self._seen = self._stamps()
        if taken:
            await self._apply(config, taken)
        return taken

    def _put_together(self, config: Any) -> tuple[dict[str, dict[str, Any]], list[str]]:
        before = listed(self.own)
        mine, values, usual = dict(before or {}), now_in(config), now_in(DEFAULT_CONFIG)
        for name, value in values.items():
            known = mine.get(name)
            if value == (known["value"] if known else usual[name]):
                continue
            last = known["at"] if known else 0
            mine[name] = {"value": value, "at": 1 if before is None else max(round(self.clock() * 1000), last + 1)}
        taken = []
        for name, given in (listed(self.waiting) or {}).items():
            if given["at"] <= mine.get(name, {"at": 0})["at"] or not makes_sense(name, given["value"]):
                continue
            mine[name] = {"value": given["value"], "at": given["at"]}
            if given["value"] != values[name]:
                put(config, name, given["value"])
                taken.append(name)
        return mine, taken

    def _write(self, mine: dict[str, dict[str, Any]]) -> None:
        if listed(self.own) != mine:
            self.own.parent.mkdir(parents=True, exist_ok=True)
            write_safely(self.own, json.dumps({"version": VERSION, "values": mine}, indent=2))

    async def _apply(self, config: Any, taken: list[str]) -> None:
        """As if each had been chosen on a screen here."""
        s = self.server
        print(f"[SETTINGS] from the other machine: {', '.join(taken)}")
        parts = {name.partition(".")[0] for name in taken}
        if "display" in parts or "look" in parts or "tracking.skip_headers" in taken:
            for name in ("skipHeaders", "theme", *COLOURS, *(key for part, key in PLAIN if part == "display")):
                s.settings[name] = config["display"][name]      # type: ignore[literal-required]
            await s.broadcast({"type": "settings_updated", "settings": s.settings})
        if "tracking" in parts:
            s.mover.configure(config["tracking"])
            s.line_check.steady = s.mover.steady
            s.apply_requested |= {"tracking", "mover"}
            s.loop_wake.set()
            await s.broadcast({"type": "tracking_settings_updated", "success": True, "message": "", "tracking": config["tracking"]})
            await s.mover.tell()
        if "cleaning" in parts:
            await s.cleaning_carried(config)
        if "line_check" in parts:
            s.line_check.configure(config["line_check"])
            await s._line_check_changed()
