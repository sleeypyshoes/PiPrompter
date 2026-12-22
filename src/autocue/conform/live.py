"""The live cuts made in multicam while recording, for the edit to follow."""

from __future__ import annotations

import math
import re
from typing import Any

ROMAN = {"1": "i", "2": "ii", "3": "iii", "4": "iv", "5": "v", "6": "vi", "7": "vii"}
CLOCKS = 1.0        # seconds: multicam's own time of a cut is believed if it is this near the prompter's


def _number(value: object) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        return float(value)
    return None


def moment(event: dict[str, Any]) -> float | None:
    """
    When a cut happened, on the prompter's clock. multicam stamps the cut
    itself (`ts`, in ms): after a countdown that is when the picture
    changed, not when the button was pressed, so nothing is added for it.
    A multicam whose clock is out goes by when the prompter heard of it.
    """
    heard, own = _number(event.get("t")), _number(event.get("ts"))
    if own is not None and (heard is None or abs(own / 1000 - heard) <= CLOCKS):
        return own / 1000
    return heard


def spans(session: dict[str, Any]) -> list[tuple[float, float, str]]:
    """
    Which camera was live, and from when until when: (from, until, its
    name), in order. A cut holds until the next one or the end of its
    take: what was live after that was not logged. A take's start says
    which camera was live then (`live`); in recordings from before it did,
    nothing is known until the first cut, so nothing is said.
    """
    marks: list[tuple[float, str | None]] = []
    for event in session.get("events") or []:
        kind = event.get("event")
        if kind == "switch" and event.get("camera"):
            at, name = moment(event), str(event["camera"])
        elif kind == "take_started":
            at, name = moment(event), str(event["live"]) if event.get("live") else None
        elif kind == "take_ended":
            at, name = _number(event.get("t")), None
        else:
            continue
        if at is not None:
            marks.append((at, name))
    marks.sort(key=lambda m: m[0])
    ends = [at for at, _ in marks[1:]] + [math.inf]
    return [(at, end, name) for (at, name), end in zip(marks, ends, strict=False) if name is not None and end > at]


def _joined(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def is_model(name: str, model: str) -> bool:
    """Does a camera's name in multicam ("A7 III", "A7 III wide") say this model ("ILCE-7M3")?"""
    words = re.findall(r"[a-z0-9]+", name.lower().replace("\u03b1", "a"))
    said = {"".join(words[i:j]) for i in range(len(words)) for j in range(i + 1, len(words) + 1)}
    if not model or not said:
        return False
    sony = re.fullmatch(r"ILCE-(\d+)([A-Z]*?)(?:M(\d))?", model)
    if sony is None:
        return _joined(model) in said or _joined(model.removeprefix("ILME-")) in said
    number, letters, mark = sony.groups()
    body = f"a{number}{letters.lower()}"
    if mark is None:        # the first of its line: "A7" is also how "A7 III" begins, so only the whole name will do
        return "".join(words).removeprefix("sony") == body or _joined(model) in said
    return bool({_joined(model), f"{body}m{mark}", f"{body}{mark}", body + ROMAN.get(mark, mark)} & said)


def who(session: dict[str, Any], models: dict[str, str],
        known: dict[str, dict[str, Any]] | None = None) -> dict[str, str]:
    """
    Which of the edit's cameras each camera in multicam is: its name
    there -> the edit's letter. models: the model each letter's clips say
    they are from ("" if they do not). known: what is noted of each letter's
    camera (cameras.py), which settles it where that has its multicam id or
    its very name. Otherwise by model, then by the same name,
    and when that leaves one of each they are each other. One that cannot
    be told is left out: better no cut than a cut to the wrong picture.
    """
    events = session.get("events") or []
    names = list(dict.fromkeys([str(e["camera"]) for e in events if e.get("event") in ("recording", "switch") and e.get("camera")]
                               + [str(e["live"]) for e in events if e.get("event") == "take_started" and e.get("live")]))
    ids = {str(e["camera"]): str(e["camera_id"]) for e in events if e.get("event") == "switch" and e.get("camera") and e.get("camera_id")}
    ids |= {str(e["live"]): str(e["live_id"]) for e in events if e.get("event") == "take_started" and e.get("live") and e.get("live_id")}
    settled: dict[str, str] = {}
    for name in names:
        by_id = [c for c, about in (known or {}).items() if about.get("multicam") and about["multicam"] == ids.get(name)]
        by_name = [c for c, about in (known or {}).items() if not about.get("multicam") and about.get("name") == name]
        if len(by_id or by_name) == 1:
            settled[name] = (by_id or by_name)[0]
    fits = {name: [c for c, model in models.items() if is_model(name, model) and c not in settled.values()]
            for name in names if name not in settled}
    found = {name: c[0] for name, c in fits.items()
             if len(c) == 1 and sum(c[0] in other for other in fits.values()) == 1} | settled
    for name in names:
        if name not in found and not fits[name] and name in models and name not in found.values():
            found[name] = name
    names_left = [n for n in names if n not in found]
    letters_left = [c for c in models if c not in found.values() and c != "USB"]      # USB: the Pi's own recording
    if len(names_left) == 1 and len(letters_left) == 1:
        found[names_left[0]] = letters_left[0]
    return found
