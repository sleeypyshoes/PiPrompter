"""
Every clip coming in, one line each, however it comes: from a card, over
Wi-Fi, or here already. The prompter, a phone and a computer all show
this list as it is, so that whether the card can be taken out is said
once, in one place. Nothing here looks at a disk: it goes by what the
copying and the last look at the cards have noted (ingest.py).
"""

from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path
from typing import Any

from .conform.cards import CLIPS

RECENT = 24 * 3600      # seconds: what came in since then is listed, or if nothing did, what the latest recording has
MOST = 40


WORDS = {"arriving": "Arriving", "checking": "Checking", "waiting": "Waiting its turn", "ready": "Not copied yet",
         "safe": "Copied and safe", "unmatched": "Not matched yet", "away": "Not here yet", "failed": "Failed", "stopped": "Not kept"}
FILING = "Filing"        # for one that is on this machine already, and is only being put in its session: nothing is arriving


def _size(n: float) -> str:
    return f"{n / 1e9:.1f} GB" if n >= 1e9 else f"{max(1, round(n / 1e6))} MB"


def _left(seconds: float) -> str:
    return "a few seconds left" if seconds < 10 else f"{round(seconds / 5) * 5} s left" if seconds < 90 else f"{round(seconds / 60)} min left"


def _here(row: dict[str, Any]) -> bool:
    """Whether a clip is on this machine already, and is only being put in its session (it is read, and read back, all the same)."""
    return bool(row.get("ours")) and "done" in row


def the_machine(name: str) -> str:
    """How to speak of a machine: "the iPad", but "Desktop"."""
    return f"the {name}" if name in ("iPad", "iPhone", "Pi", "Android tablet", "Android phone") else name or "the other device"


def borrowed(said: Any, now: float) -> list[dict[str, Any]]:
    """
    What cameras of other devices filmed and is still on its way here: Multicam brings it, and notes how far it is in
    clips-coming.json. A note from a Multicam that has been closed since is old, and nothing comes then.
    """
    clips = said.get("clips") if isinstance(said, dict) and isinstance(said.get("at"), (int, float)) else None
    rows = []
    for c in clips if isinstance(clips, list) else ():
        if not isinstance(c, dict) or not c.get("name") or not isinstance(c.get("size"), (int, float)):
            continue
        old = now - said["at"] > 90
        fresh = not old and c.get("state") != "away"
        got, speed = min(c.get("got") or 0, c["size"]), c.get("speed") if fresh else None
        why = "" if fresh else "It goes on when Cameras is open on this machine" if old else str(c.get("why") or f"Open Studio on {the_machine(str(c.get('machine') or ''))}, and it goes on by itself")
        rows.append({"name": str(c["name"]), "camera": str(c.get("camera") or "Camera"), "machine": str(c.get("machine") or ""), "size": c["size"], "got": got,
                     "state": "away" if not fresh else "arriving" if c.get("state") == "coming" else "waiting",
                     "done": round(got / c["size"], 3) if c["size"] else 0, "speed": speed, "left": round((c["size"] - got) / speed) if speed else None, **({"why": why} if why else {})})
    return rows


def about(row: dict[str, Any]) -> str:
    """The small words under a clip's name: its camera, its size, how fast it comes, and why it did not."""
    if "machine" in row:
        where = the_machine(row["machine"])
        parts = [f"{row['camera']}, on {where}"]
        if row["state"] == "away":
            return f"{parts[0]} · {_size(row['size'])}"
        parts.append(f"Over your Wi-Fi, {row['got'] / 1e9:.1f} of {_size(row['size'])}" if row["size"] >= 1e9 else f"Over your Wi-Fi, {_size(row['size'])}")
        if row.get("left") is not None:
            parts.append(_left(row["left"]))
        return " · ".join(parts) + f". Keep Studio open on {where}"
    words = [str(row["camera"])]
    if row.get("size"):
        words.append(_size(row["size"]))
    elif row.get("got"):
        words.append(f"{_size(row['got'])} so far")
    if row["state"] == "unmatched" and row.get("seconds"):
        words.append(f"{int(row['seconds'] // 60)}:{int(row['seconds'] % 60):02d} long")
    if row["state"] == "unmatched" and row.get("written"):
        words.append(f"{datetime.fromtimestamp(row['written']).strftime('%H:%M')} by its own clock")
    if _here(row):
        words.append("already on this machine")
    elif row.get("speed"):
        words.append(f"{row['speed'] / 1e6:.0f} MB/s" if row["speed"] >= 1e6 else "under 1 MB/s")
    if row.get("left") is not None:
        words.append(_left(row["left"]))
    return " · ".join(words)


def shooting(began: float, ended: float, clips: int, size: float, cards: list[str]) -> str:
    """What was shot in one go, in a line: the day, from when to when, how much of it and what with."""
    a, b = datetime.fromtimestamp(began), datetime.fromtimestamp(ended)
    until = b.strftime("%H:%M") if a.date() == b.date() else f"{b.day} {b.strftime('%b %H:%M')}"
    return " · ".join([f"{a.day} {a.strftime('%b %Y, %H:%M')} to {until}", _plural(clips, "clip"), _size(size), *cards])


def _plural(n: int, what: str) -> str:
    return f"{n} {what}{'' if n == 1 else 's'}"


def _shot(stamp: str) -> float:
    try:
        return datetime.strptime(stamp, "%Y-%m-%d_%H-%M-%S").timestamp()
    except ValueError:
        return 0.0


def copied(jobs: dict[str, dict[str, Any]], now: float) -> list[dict[str, Any]]:
    """The clips that are in: those of the last day, else the latest recording's."""
    rows: list[dict[str, Any]] = []
    for stamp, job in jobs.items():
        for key, about in (job["facts"].get("footage") or {}).items():
            if not about.get("proxy") and Path(key).suffix.lower() in CLIPS:
                rows.append({"name": Path(key).name, "camera": about.get("in") or about.get("from") or "Camera", "size": about["size"],
                             "state": "safe", "stamp": stamp, "key": key, "at": about.get("at") or _shot(stamp)})
    rows.sort(key=lambda r: (-r["at"], r["name"]))
    recent = [r for r in rows if now - r["at"] < RECENT]
    return recent or [r for r in rows if r["stamp"] == rows[0]["stamp"]]


def off(row: dict[str, Any]) -> dict[str, Any] | None:
    """
    How a clip is got rid of from the list: {"word" on the button, "ask" before it is done, "send" to /footage/clip}.
    What is ours goes in the recycle bin. A card is only ever read, so a clip on one is left there and not copied.
    """
    only = "This may be the only copy, if the camera's card has been wiped."
    if row["state"] == "safe":
        return {"word": "Delete", "ask": f"It goes in the recycle bin, where you can restore it. {only}",
                "send": {"how": "clip", "stamp": row["stamp"], "key": row["key"]}}
    if row["state"] == "stopped":
        if row.get("let"):
            return {"word": "Clear", "ask": "It is taken off this list. It isn't here unless the camera sends it.", "no": "Leave it",
                    "send": {"how": "forget", "id": row["id"], "name": row["name"]}}
        return {"word": "Let it in", "no": "Leave it", "send": {"do": "take", "id": row["id"]},
                "ask": "After this, send it again from the camera and it is kept." if row.get("wifi") else "It is copied from the card."}
    if "coming" in row:
        return {"word": "Stop", "ask": "What has come of it is thrown away. The clip stays on the camera, and isn't kept if the camera sends it again.",
                "send": {"how": "stop", "account": row["account"], "file": row["coming"]}}
    if row.get("part"):
        return {"word": "Clear", "ask": "The part of it that came is thrown away. The camera can still send it again.",
                "send": {"how": "clear", "name": row["name"]}}
    if not row.get("id"):
        return None
    send = {"how": "leave", "id": row["id"], "stamp": row.get("stamp") or ""}
    if row.get("ours"):
        return {"word": "Delete", "ask": f"It goes in the recycle bin, where you can restore it. {only}", "send": send}
    return {"word": "Stop" if row["state"] in ("arriving", "checking") else "Don't copy",
            "ask": "It stays on the card, and isn't copied unless you ask for it.", "send": send}


def stopped(left: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The clips the person stopped or left out, each with what has become of it: none of them is here."""
    rows = []
    for clip in left:
        if not clip.get("wifi"):
            why = "Not copied. It is only on the card"
        elif clip.get("let"):
            why = "Not here yet: send it again from the camera"
        elif clip.get("again"):
            why = f"Sent again at {datetime.fromtimestamp(clip['again']).strftime('%H:%M')}, and not kept, as you had stopped it"
        else:
            why = "You stopped it, so it isn't here"
        rows.append({**clip, "camera": "Over Wi-Fi" if clip.get("wifi") else clip.get("say") or "On the card", "size": None, "state": "stopped", "why": why})
    return rows


def live(copying: dict[str, Any] | None, now: float) -> list[dict[str, Any]]:
    """The clips of the recording being copied now: each is read in, then read back to be sure of it."""
    if not copying:
        return []
    spent = max(0.0, now - copying["since"])
    did = sum(c["did"] for c in copying["clips"])
    speed = did / spent if spent >= 2 and did else 0.0      # of both passes, as the time left is
    rows, ahead = [], 0.0
    for clip in copying["clips"]:
        if clip.get("kept") or clip.get("stopped"):
            continue                                        # checked, and in the recording's own list; or called off
        ahead += max(0, 2 * clip["size"] - clip["did"])
        begun = clip["did"] > 0
        rows.append({"name": clip["name"], "camera": clip["camera"], "size": clip["size"], "stamp": copying["stamp"],
                     "id": clip.get("id", ""), "ours": bool(clip.get("ours")),
                     "state": "waiting" if not begun else "arriving" if clip["did"] < clip["size"] else "checking",
                     "done": round(clip["did"] / (2 * clip["size"]), 3) if clip["size"] else 0,
                     "speed": round(clip["speed"]) if begun and clip["speed"] else None,
                     "left": round(ahead / speed) if speed else None})
    return rows


def the_line(rows: list[dict[str, Any]], card: bool, paused: bool, copying: bool, others: int = 0) -> tuple[str, str]:
    """
    The one line at the top, and how it is to look: "busy", "ok" or "ask" (it needs the person). `others`: clips on the
    card in no session, listed below it. Never "all copied" with those there: somebody may empty the card on the strength of it.
    """
    def of(*states: str) -> list[dict[str, Any]]:
        return [r for r in rows if r["state"] in states]
    moving = of("arriving", "checking", "waiting")
    from_card = [r for r in moving if not r.get("wifi") and "machine" not in r]
    others_have = list(dict.fromkeys(the_machine(r["machine"]) for r in moving if "machine" in r))
    if paused and moving:
        return ("Copying waits while you record. " + ("Leave the card in" if from_card and card else f"Keep Studio open on {' and '.join(others_have)}" if len(moving) and all("machine" in r for r in moving) else "Leave the camera on")), "busy"
    if from_card and all(_here(r) for r in from_card) and not any(r.get("wifi") for r in moving):
        return "Filing clips that are here already", "busy"
    if from_card or copying:
        return "Still copying, leave the card in" if card else "Still copying", "busy"
    if moving and all("machine" in r for r in moving):
        return f"Still coming in over Wi-Fi, keep Studio open on {' and '.join(others_have)}", "busy"
    if moving:
        return "Still coming in over Wi-Fi, leave the camera on", "busy"
    if failed := of("failed"):
        return f"{_plural(len(failed), 'clip')} didn't copy" + (", leave the card in" if card and any(not r.get("wifi") for r in failed) else ""), "ask"
    if away := of("away"):
        on = list(dict.fromkeys(the_machine(r["machine"]) for r in away))
        return f"{_plural(len(away), 'clip')} still on {' and '.join(on)}", "ask"
    if ready := of("ready"):
        return f"{_plural(len(ready), 'clip')} not copied yet" + (", leave the card in" if card else ""), "ask"
    if strays := of("unmatched"):
        on_card = card and any(not r.get("wifi") for r in strays)
        return f"Say where {_plural(len(strays), 'clip')} {'belongs' if len(strays) == 1 else 'belong'}" + (", leave the card in until then" if on_card else ""), "ask"
    if lost := of("stopped"):
        # Never "safe" with one of these: it isn't here, and somebody may wipe the card it is on
        rest = "The rest is copied. " if of("safe") else ""
        if not any(r.get("wifi") for r in lost):        # the person said so, and may take the card out: with this known
            return f"{rest}{_plural(len(lost), 'clip')} you didn't copy {'is' if len(lost) == 1 else 'are'} only on the card", "ok"
        return f"{rest}{_plural(len(lost), 'clip')} you stopped {'is' if len(lost) == 1 else 'are'} not here", "ask"
    if card and others:
        return f"{'Your sessions are copied. ' if rows else ''}{_plural(others, 'clip')} on the card {'is' if others == 1 else 'are'} in no session", "ok"
    if card:
        return ("All copied, safe to take the card out" if rows else "No clips of your sessions on this card"), "ok"
    return ("All copied and safe" if rows else "Nothing coming in"), "ok"


def build(jobs: dict[str, dict[str, Any]], copying: dict[str, Any] | None, waiting: list[dict[str, Any]], unmatched: list[dict[str, Any]],
          receiving: list[dict[str, Any]], cut_off: list[str], card: bool, paused: bool = False, now: float | None = None,
          others: int = 0, left: list[dict[str, Any]] | None = None, borrowing: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    now = time.time() if now is None else now
    rows = live(copying, now)
    rows += [{**r, "wifi": True, "state": "arriving"} for r in receiving]
    rows += borrowing or []
    busy_with = copying["stamp"] if copying else ""
    for clip in waiting:
        if clip["stamp"] == busy_with or clip["stamp"] not in jobs:
            continue
        stage = jobs[clip["stamp"]]["stages"].get("ingest") or {}
        failed = stage.get("state") == "failed"
        rows.append({**clip, "state": "failed" if failed else "waiting" if stage.get("asked") or stage.get("state") == "running" else "ready",
                     **({"why": stage.get("message") or "It stopped, with no reason given"} if failed else {})})
    rows += [{"name": n, "camera": "Over Wi-Fi", "size": None, "state": "failed", "wifi": True, "part": True, "why": "Cut off before the end: send it again"} for n in cut_off]
    rows += [{**c, "state": "unmatched"} for c in unmatched]
    half = {(busy_with, c["key"]) for c in copying["clips"] if c.get("key") and not c.get("kept")} if copying else set()
    done = [r for r in copied(jobs, now) if (r["stamp"], r["key"]) not in half] if jobs else []
    seen = {(r.get("stamp"), r["name"], r["camera"]) for r in done}
    out = stopped(left or [])
    rows = [r for r in rows if (r.get("stamp"), r["name"], r["camera"]) not in seen or r["state"] not in ("waiting", "ready")] + \
        [r for r in out if r.get("wifi")] + done + [r for r in out if not r.get("wifi")]
    for row in rows:
        if row.get("stamp") in jobs:
            row["to"] = jobs[row["stamp"]].get("name") or "Untitled"
        row["word"] = FILING if _here(row) and row["state"] == "arriving" else WORDS[row["state"]]
        row["about"], row["off"] = about(row), off(row)
    line, look = the_line(rows, card, paused, copying is not None, others)
    count = f"{len(done)} of {_plural(len(rows), 'clip')} in" if rows else ""
    return {"line": line, "look": look, "count": count, "rows": rows[:MOST], "more": max(0, len(rows) - MOST)}
