"""
The levels of the prompter's own sound cards: how loud the headphones
are, and how much the microphone is turned up inside its adapter.

Asked of ALSA's own mixer through `amixer`, which needs no more rights
than playing sound does. A card has whatever controls its maker gave it:
a screen by HDMI has none, many microphones neither. What is not there
is None, and nothing is made up in its place.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Callable
from typing import Any

PLAY = ("Headphone", "Speaker", "PCM", "Master", "Headset", "Digital")      # the first of these a card has is its volume
TAKE = ("Mic", "Capture", "Microphone", "Line", "Input", "Digital")         # and of these, its input level
CARD = re.compile(r"[A-Za-z0-9_-]{1,32}")                                   # a card's id or number, and nothing else


def run_amixer(*args: str) -> str | None:
    """What amixer says, or None if it could not be asked."""
    try:
        done = subprocess.run(["amixer", *args], capture_output=True, text=True, timeout=4)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def read_controls(text: str) -> dict[str, dict[str, Any]]:
    """
    amixer's `scontents`: {control: {play, play_on, take, take_on}}, in
    per cent, and None for what the control does not have.
    """
    found: dict[str, dict[str, Any]] = {}
    for part in re.split(r"(?m)^Simple mixer control ", text)[1:]:
        name = re.match(r"'([^']*)'", part)
        if not name or name.group(1) in found:
            continue
        control: dict[str, Any] = {"play": None, "play_on": None, "take": None, "take_on": None}
        for line in part.splitlines()[1:]:
            if ":" not in line or line.lstrip().startswith(("Capabilities", "Limits", "Playback channels", "Capture channels")):
                continue
            said = line.split(":", 1)[1]
            at = said.find("Capture ")
            # A line has the playback half, the capture half or both; or, with one level for the two, neither word
            halves = (("play", said if at < 0 else said[:at]), ("take", "" if at < 0 else said[at:]))
            for what, half in halves:
                level, switch = re.search(r"\[(\d+)%\]", half), re.search(r"\[(on|off)\]", half)
                if level:
                    control[what] = max(control[what] or 0, int(level.group(1)))    # the louder of left and right
                if switch:
                    control[what + "_on"] = switch.group(1) == "on"
        found[name.group(1)] = control
    return found


def _first(controls: dict[str, dict[str, Any]], wanted: tuple[str, ...], what: str) -> str | None:
    has = [name for name, c in controls.items() if c[what] is not None]
    for want in wanted:
        for name in has:
            if name.lower() == want.lower():
                return name
    if what == "play":
        return None                 # a microphone's own way through to the headphones is not the volume
    return has[0] if has else None


class Mixer:
    """The levels of one machine's cards. `run` is amixer, or a stand-in."""

    def __init__(self, run: Callable[..., str | None] = run_amixer) -> None:
        self.run = run

    def controls(self, card: str) -> dict[str, dict[str, Any]]:
        if not CARD.fullmatch(card):
            return {}
        return read_controls(self.run("-M", "-c", card, "scontents") or "")     # -M: as the ear hears it

    def output(self, card: str) -> dict[str, Any] | None:
        """A card's volume: {control, level, muted}. `muted` is None where it has no switch."""
        controls = self.controls(card)
        name = _first(controls, PLAY, "play")
        if name is None:
            return None
        on = controls[name]["play_on"]
        return {"control": name, "level": controls[name]["play"], "muted": None if on is None else not on}

    def input(self, card: str) -> dict[str, Any] | None:
        """A card's input level: {control, level, muted}."""
        controls = self.controls(card)
        name = _first(controls, TAKE, "take")
        if name is None:
            return None
        on = controls[name]["take_on"]
        return {"control": name, "level": controls[name]["take"], "muted": None if on is None else not on}

    def set_output(self, card: str, level: int | None = None, muted: bool | None = None) -> bool:
        there = self.output(card)
        if there is None:
            return False
        done = True
        if level is not None:
            done = self.run("-M", "-q", "-c", card, "sset", there["control"], "playback", f"{_percent(level)}%") is not None
        if muted is not None and there["muted"] is not None:
            done = self.run("-q", "-c", card, "sset", there["control"], "playback", "mute" if muted else "unmute") is not None and done
        return done

    def set_input(self, card: str, level: int) -> bool:
        there = self.input(card)
        if there is None:
            return False
        done = self.run("-M", "-q", "-c", card, "sset", there["control"], "capture", f"{_percent(level)}%") is not None
        if there["muted"]:
            done = self.run("-q", "-c", card, "sset", there["control"], "capture", "cap") is not None and done
        return done

    def jack(self, card: str) -> bool | None:
        """Whether something is in the card's headphone socket: True or False where it can tell, else None."""
        if not CARD.fullmatch(card):
            return None
        said = [values == "on" for name, values in re.findall(
            r"iface=CARD,name='([^']*Jack[^']*)'[^\n]*\n(?:\s*;[^\n]*\n)*\s*: values=(on|off)", self.run("-c", card, "contents") or "")
            if re.search(r"head(phone|set)|front|speaker", name, re.IGNORECASE)]
        return any(said) if said else None


def _percent(level: int) -> int:
    return max(0, min(100, int(level)))
