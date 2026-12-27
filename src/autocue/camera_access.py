"""
Which phones and computers may use the PiPrompter and its cameras: one Allow for both, and no screen needed on the Pi.

A person lets a device in once: on a device that is in already, on the prompter's own screen, by typing the PIN, or
with a code read over SSH. Until then it sees only the page that asks (static/let-in.html): `door` stands in front of
every page, request and socket. The list of devices and the PIN are shared with the suite's other apps on this computer
(signin.py): in here is in multicam and the hub too, and a PIN typed there lets a device in here.

A multicam from before that list (0.17) is still told by a code for each device: the prompter vouches for it, and the
code signs that one browser in (multicam's docs/prompter.md, "Signing in from the prompter").

- The internet entrance has its own PIN (remote_access.py) and keeps it: signed in there is in, but for the cameras.
- The suite's switch (security.json) can do without all this: then whoever is on the same network is in, here and in multicam.
  Only the prompter's own screen and a device that was let in may turn it, or see and change the list. Over SSH:
  `python -m autocue.camera_access off` (or on, code, list), which also works if every device is shut out.
- `device_access: {on: false}` in the settings file is how that was before the switch, for the PiPrompter alone. It still counts.

- A device is a random key in a cookie its page cannot read. The cookie alone means nothing: it counts once a
  person has said yes, and only its hash is kept (for this user only).
- Nobody is let in for asking first. A request shows a number on both screens, runs out by itself, and goes when
  the device that asked stops waiting.
- A phone that is a camera (the Multicam Phone app) has no page and no cookie: it asks at /phone/join and is given a
  key of its own, which follows the script on /ws and opens nothing else (HANDOVER-phone-allow.md).
- Multicam's own key, its codes and the PIN are never printed, and only ever sent to this same computer.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import re
import secrets
import socket
import sys
import time
import unicodedata
from collections import deque
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

import aiohttp
from aiohttp import web

from .config import load_config, save_config
from .multicam_link import KEY_HEADER, host_key, key_headers, phones_on
from .safefile import write_safely
from .signin import COOKIE, COOKIE_AGE, MOST, SignIns, hash_of, near, new_token, only_framed_by_us
from .suite import shared_folder

OLD_COOKIE = "piprompter_device"    # up to 0.13, and what Autocue Edit on a computer sends (conform/pull.py)
COOKIES = (COOKIE, OLD_COOKIE, "multicam_pin")      # the last: a device multicam let in before the list was shared
KEY = re.compile(r"[A-Za-z0-9_-]{43}")
NAME_MOST = 30
PHONES_MOST = 30                    # phones that are cameras
LOOKS = 1.0                         # seconds between two looks at whether another app changed the list
WAITS = 120                         # seconds a request stands, not counting a read
WAITS_AT_MOST = 1800                # and counting one
STILL_THERE = 25                    # a device that hasn't looked for this long has gone
ASKING_MOST = 3                     # requests at once
AFTER_NO = 120                      # seconds before a device that was told no may ask again
ASKS = (5, 600)                     # requests from one address
ASKS_ALL = (20, 600)                # and from everyone
PIN_TRIES = (5, 600)                # wrong PINs from one address
PIN_TRIES_ALL = (30, 3600)          # and from everyone: 10,000 PINs would take two weeks
GRANTS = (12, 60)                   # codes for one device
HERE = ("127.0.0.1", "localhost", "::1")
CODE_LASTS = 600                    # seconds a code read over SSH can be typed for, once
OPENS_MULTICAM = "/cams"   # sends a device that is in on to multicam's own page: what its code on the ready screen holds
PAGES = ("/", "/remote", "/edit", "/prompter", "/tv", OPENS_MULTICAM)   # what a device that isn't in is shown the asking page for; anything else is refused
ASKING = re.compile(r"/api/ping|/phone/join|/camera-access(\.js)?|/gg/gg-[a-z0-9-]+\.(css|woff2|svg)")      # what that page needs, and the suite's ping


CAMERA_ID = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
KEY_WAITS = 60                      # seconds a phone may fetch its key again, if the answer was lost; over at its first use
# What a phone that is a camera hears on /ws, and of each message only this. It is never listened to
PHONE_HEARS = {
    "init": ("script", "scriptHtml", "totalWords", "wordIndex", "prompting", "listening", "microphone", "paused", "settings"),
    "script_updated": ("script", "scriptHtml", "totalWords", "wordIndex"),
    "position": ("wordIndex", "lineIndex", "wordOffset", "confidence", "isBacktrack"),
    "jump_to": ("wordIndex",),
    "reset": (),
    "paused": ("paused",),
    "listening": ("listening", "microphone"),
    "prompting_state": ("prompting", "paused", "wordIndex", "freestyle"),
}


# Endings that only a local network gives a computer's name: nobody can own such a name on the internet
LOCAL_ENDINGS = ("", ".local", ".lan", ".home", ".home.arpa", ".internal", ".localdomain")


HERE_ALONE = "This PiPrompter answers its own computer only"
HERE_ALONE_PAGE = """<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>PiPrompter</title><body style="margin:0;display:grid;place-items:center;min-height:100vh;background:#111;color:#eee;font:1.1rem/1.5 system-ui,sans-serif">
<main style="max-width:30rem;padding:1.5rem"><h1 style="font-size:1.4rem">This PiPrompter answers its own computer only</h1>
<p>To use a phone or tablet with it, go to that computer, open PiPrompter and press <b>Let phones connect</b> beside the code on its front page. Then open this page again.</p></main></body></html>"""


def own_name(host: str | None) -> bool:
    """Is this Host an address or a name of this computer? A website can point a name of its own at the prompter and would
    then count as its page (DNS rebinding), but the browser still says that name here."""
    name = re.sub(r":\d+$", "", host or "").strip("[]").lower().rstrip(".")
    if name in HERE or re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", name) or ":" in name:
        return True
    ours = socket.gethostname().lower().rstrip(".")
    return name == ours or name in {ours.split(".")[0] + end for end in LOCAL_ENDINGS}


def begin() -> None:
    """At the prompter's start, before it writes anything: on a computer that is new to the suite, no one has to be let in."""
    if SignIns(shared_folder()).begin(Path.home(), Path.cwd() / ".autocue.yaml"):
        print("[DEVICES] New here: anyone on the same network is in. Change it in Settings, Devices")


def for_a_phone(message: Any) -> dict[str, Any] | None:
    """What a phone's key lets it hear of a message, or None: the script and where the reader is."""
    kept = PHONE_HEARS.get(message.get("type")) if isinstance(message, dict) else None
    return None if kept is None else {"type": message["type"], **{k: message[k] for k in kept if k in message}}


def clean_name(value: Any) -> str:
    """A name somebody else typed: one short line of ordinary characters."""
    text = "".join(" " if unicodedata.category(c)[0] in "CZ" else c for c in str(value or "")[:200])
    return " ".join(text.split())[:NAME_MOST].strip() or "A device"


class Limit:
    """So many in so long, for one address and for everyone."""

    def __init__(self, one: tuple[int, float], everyone: tuple[int, float] | None, clock: Any) -> None:
        self.one, self.everyone, self.clock = one, everyone, clock
        self.seen: dict[str, deque[float]] = {}
        self.all: deque[float] = deque()

    def full(self, who: str) -> bool:
        now = self.clock()
        for name in list(self.seen):
            q = self.seen[name]
            while q and now - q[0] > self.one[1]:
                q.popleft()
            if not q:
                del self.seen[name]
        while self.everyone and self.all and now - self.all[0] > self.everyone[1]:
            self.all.popleft()
        return len(self.seen.get(who, ())) >= self.one[0] or bool(self.everyone and len(self.all) >= self.everyone[0])

    def add(self, who: str) -> None:
        self.seen.setdefault(who, deque()).append(self.clock())
        self.all.append(self.clock())


class CameraAccess:
    """The devices let in, those asking, and the codes got from multicam for them."""

    def __init__(self, server: Any, path: Path | None = None, clock: Any = time.monotonic) -> None:
        self.server, self.clock = server, clock
        self.path = path or Path.home() / ".autocue-camera-devices.json"
        self.on = (load_config().get("device_access") or {}).get("on") is not False
        # False: nothing but this computer itself is answered, whatever the PIN switch says (a new Windows or Mac copy)
        self.others = (load_config().get("network") or {}).get("others") is not False
        self.code: tuple[str, float] | None = None      # read over SSH: the code, and until when
        self.open: dict[int, tuple[web.Request, str]] = {}      # what is being answered now, and for whom
        self.following: set[int] = set()            # the requests a phone camera's key let through
        self.signins = SignIns(shared_folder())
        self.phones: list[dict[str, Any]] = []      # phones that are cameras. Kept here alone: another app would take such a key for a whole device
        self._old: list[dict[str, Any]] | None = None       # the devices from before the list was shared, until they have moved
        self._load()
        self._noticed = self.signins.sign()
        self._looker: asyncio.Task[None] | None = None
        self.asking: list[dict[str, Any]] = []
        self.told_no: dict[str, float] = {}
        self.ran_out: dict[str, float] = {}         # phones whose request nobody answered: told so once, before they may ask again
        self.given: dict[str, tuple[str, float]] = {}   # a phone's new key until it is used, and until when
        self.asks, self.pins = Limit(ASKS, ASKS_ALL, clock), Limit(PIN_TRIES, PIN_TRIES_ALL, clock)
        self.grants = Limit(GRANTS, None, clock)
        self.screens: dict[Any, str] = {}           # a screen's socket -> whose it is ("" = nobody known, "own" = the prompter's own)
        self.carded: set[Any] = set()               # the sockets that have been sent a request
        self._task: asyncio.Task[None] | None = None
        self._told = ""

    # ------------------------------------------------------------ kept
    def _load(self) -> None:
        kept: dict[str, Any] = {"devices": []}
        try:
            kept = json.loads(self.path.read_text(encoding="utf-8"))
            rows = [{"id": str(d["id"]), "hash": str(d["hash"]), "name": clean_name(d["name"]), "added": float(d["added"]),
                     "seen": float(d.get("seen") or d["added"]), "again": d.get("again") is True,
                     **({"camera": str(d["camera"])} if "camera" in d else {})}
                    for d in kept["devices"] if re.fullmatch(r"[0-9a-f]{64}", str(d["hash"]))]
        except FileNotFoundError:
            rows = []
        except (OSError, ValueError, KeyError, TypeError) as e:
            print(f"[CAMERAS] The prompter's own list of devices could not be read ({type(e).__name__})")
            rows, kept = [], {}
        self.phones = [d for d in rows if "camera" in d][:PHONES_MOST]
        if not (isinstance(kept, dict) and kept.get("shared") is True):
            self._old = [d for d in rows if "camera" not in d]
            self._move()

    def _move(self) -> None:
        """Once: the devices let in before the list was shared. The prompter's own file says that it's done, so a shared
        list that goes missing later is never filled again from this one."""
        if self._old is None:
            return
        try:
            self.signins.move_in([{"id": d["id"], "name": d["name"], "token_sha256": d["hash"], "via": "allowed", "added": round(d["added"] * 1000),
                                   "seen": round(d["seen"] * 1000), **({"again": True} if d["again"] else {})} for d in self._old])
            self._old = None
            self._save()
        except OSError as e:                # tried again when the next device is let in; nobody is in meanwhile
            print(f"[CAMERAS] The list of allowed devices could not be shared yet ({type(e).__name__})")

    def _save(self) -> None:
        """The prompter's own file: the phones that are cameras, and a copy of the shared list as the versions before it know it."""
        write_safely(self.path, json.dumps({"devices": self.devices, "shared": self._old is None}, ensure_ascii=False, indent=1))
        with contextlib.suppress(OSError):
            os.chmod(self.path, 0o600)

    @property
    def devices(self) -> list[dict[str, Any]]:
        """Everything that was let in: each sign-in on the shared list, and the phones that are cameras."""
        return [{"id": d["id"], "hash": d["token_sha256"], "name": clean_name(d.get("name")), "added": (d.get("added") or 0) / 1000,
                 "seen": (d.get("seen") or 0) / 1000, "again": d.get("again") is True} for d in self.signins.rows()] + self.phones

    def _own_change(self) -> None:
        """After a change made here: what the older versions read is kept in step, and it isn't news."""
        self._noticed = self.signins.sign()
        with contextlib.suppress(OSError):
            self._save()

    def _notice(self) -> bool:
        """Another app may have let a device in, removed one or changed the PIN: whoever is out now is cut off."""
        if self.signins.sign() == self._noticed:
            return False
        self._own_change()
        self._cut()
        return True

    async def _look(self) -> None:
        """While anything is open. A request looks for itself (door)."""
        while self.open:
            await asyncio.sleep(LOOKS)
            if self._notice():
                await self.tell()

    # ------------------------------------------------------------ who is who
    def cookie_for(self, request: web.Request, response: web.StreamResponse) -> None:
        """The remote's page: a device without a key is given one. It means nothing until a person lets it in."""
        response.set_cookie(COOKIE, self.key(request) or new_token(), max_age=COOKIE_AGE, httponly=True, samesite="Lax", path="/",
                            secure=self._public(request))

    def key(self, request: web.Request) -> str:
        """This device's key, or "". One that is in, whichever cookie holds it, before one that a person has yet to say yes to."""
        keys = [k for k in (request.cookies.get(name, "") for name in COOKIES) if k]
        return next((k for k in keys if self.signins.find(k)), "") or next(
            (k for name in (COOKIE, OLD_COOKIE) if KEY.fullmatch(k := request.cookies.get(name, ""))), "")

    def _public(self, request: web.Request) -> bool:
        gate = self.server.gate
        return gate is not None and gate.is_public(request)

    def mark(self, request: web.Request) -> str:
        """The hash of this device's key, or "" if it has none."""
        key = self.key(request)
        return hash_of(key) if key else ""

    def own_screen(self, request: web.Request) -> bool:
        """The prompter's own glass: this same computer, at its own address, not through the internet entrance or a proxy."""
        host = (request.host or "").rsplit(":", 1)[0].strip("[]").lower()
        return (request.remote in ("127.0.0.1", "::1") and host in HERE and not self._public(request)
                and not any(h in request.headers for h in ("X-Forwarded-For", "X-Forwarded-Host", "Forwarded")))

    def device(self, mark: str) -> dict[str, Any] | None:
        """The device whose key has this hash, as it is on the shared list."""
        return self.signins.find_hash(mark) if mark else None

    def phone(self, request: web.Request) -> dict[str, Any] | None:
        """The phone camera whose key this request carries (Authorization: Bearer). Its key is no cookie, and a cookie no such key."""
        scheme, _, key = request.headers.get("Authorization", "").partition(" ")
        if scheme.lower() != "bearer" or not KEY.fullmatch(key.strip()) or self._public(request):
            return None
        mark = hash_of(key.strip())
        return next((d for d in self.phones if secrets.compare_digest(d["hash"], mark)), None)

    def follows(self, request: web.Request) -> bool:
        """Whether this came in on a phone camera's key, which only follows the script."""
        return id(request) in self.following

    def may_answer(self, request: web.Request) -> bool:
        return self.own_screen(request) or self.device(self.mark(request)) is not None

    def may_look(self, request: web.Request) -> bool:
        """The cameras' pictures: for a device that was let in, and for all on the network where the suite asks nobody."""
        return self.may_answer(request) or (not self.signins.needed() and self.open_to(request))

    def may_turn(self, request: web.Request) -> bool:
        """The suite's switch: at the computer itself, or on a device that was let in at home. Never from the internet."""
        device = self.device(self.mark(request))
        return self.own_screen(request) or (device is not None and device.get("via") != "internet" and not self._public(request))

    def guarded(self) -> bool:
        """Whether a device on the network has to be let in."""
        return self.on and self.signins.needed()

    # ------------------------------------------------------------ the door
    def open_to(self, request: web.Request) -> bool:
        """Nobody has to be let in, and this is a device on the same network, at a name that is the prompter's own."""
        return not self._public(request) and (not self.on or (
            not self.signins.needed() and near(request.remote, request.headers) and own_name(request.host)))

    def shut(self, request: web.Request) -> bool:
        """Whether this device must be let in before it may do anything here."""
        return not self._public(request) and not self.may_answer(request) and not self.open_to(request)

    @web.middleware
    async def door(self, request: web.Request, handler: Any) -> web.StreamResponse:
        """In front of every page, request and socket. The internet entrance has asked for its own PIN before this."""
        self._notice()
        if self.own_screen(request):
            return await handler(request)
        if not self.others and not self._public(request):
            return self._here_alone(request)
        phone = self.phone(request)
        if phone is not None and request.path != "/phone/join":
            if request.path != "/ws" or request.method != "GET":
                return self._say({"error": "A phone camera's key can't do that"}, 403)
            self.given = {m: g for m, g in self.given.items() if hash_of(g[0]) != phone["hash"]}
            self.following.add(id(request))
            self._opened(request, phone["hash"])
            try:
                return await handler(request)
            finally:
                self.following.discard(id(request))
                del self.open[id(request)]
        page = request.method in ("GET", "HEAD") and request.path in PAGES
        if self.shut(request) and not ASKING.fullmatch(request.path):
            if not page:
                return self._say({"error": "This device hasn't been let in to the PiPrompter yet", "shut": True}, 401)
            asks = web.Response(text=(Path(__file__).parent / "static" / "let-in.html").read_text(encoding="utf-8"),
                                content_type="text/html", headers={"Cache-Control": "no-store"})
            self.cookie_for(request, asks)
            return asks
        self._opened(request, "internet" if self._public(request) else self.mark(request))
        if page and (known := self.device(self.mark(request))):
            self.signins.here(known)
            self._noticed = self.signins.sign()
        try:
            response = await handler(request)
        finally:
            del self.open[id(request)]
        if page and not response.prepared:
            self.cookie_for(request, response)
            if not self.guarded():
                response.headers["Content-Security-Policy"] = only_framed_by_us(request.host)
        return response

    def _here_alone(self, request: web.Request) -> web.Response:
        """What another device is told while this computer answers itself alone: how to be let in, and nothing else."""
        if request.method in ("GET", "HEAD") and request.path in PAGES:
            return web.Response(text=HERE_ALONE_PAGE, content_type="text/html", status=403, headers={"Cache-Control": "no-store"})
        return self._say({"error": HERE_ALONE, "here_alone": True}, 403)

    async def _let_others(self, request: web.Request, on: Any) -> web.Response:
        """Other devices on the network may reach the prompter, or may not: pressed at this computer itself."""
        if not isinstance(on, bool):
            return self._say({"error": "Bad request"}, 400)
        config = load_config()
        config["network"] = {**(config.get("network") or {}), "others": on}
        if not save_config(config):
            return self._say({"error": "Couldn't save the settings"}, 500)
        self.others = on
        if not on:                                  # whatever another device still has open ends now
            for other, _whose in list(self.open.values()):
                if not self._public(other) and other.transport is not None:
                    other.transport.close()
        print(f"[DEVICES] {'Other devices on the network may connect' if on else 'This computer alone is answered'}")
        return self._say(self.state(request))

    def _opened(self, request: web.Request, whose: str) -> None:
        self.open[id(request)] = request, whose
        if self._looker is None or self._looker.done():
            self._looker = asyncio.create_task(self._look())

    def _cut(self, but: web.Request | None = None) -> None:
        """Whatever is still open for a device that is no longer in (its socket, a download, the microphone) ends now."""
        there = {d["hash"] for d in self.devices}
        for request, mark in list(self.open.values()):
            if request is not but and mark != "internet" and mark not in there and request.transport is not None \
                    and (self.follows(request) or not self.open_to(request)) and not ASKING.fullmatch(request.path):
                request.transport.close()

    def visitor(self, request: web.Request) -> str:
        if self._public(request):
            return "internet " + (request.headers.get("X-Forwarded-For", "").split(",")[-1].strip()[:60] or "unknown")
        return request.remote or "unknown"

    # ------------------------------------------------------------ the screens
    def joined(self, ws: Any, request: web.Request) -> None:
        self.screens[ws] = "" if self.follows(request) else "own" if self.own_screen(request) else self.mark(request)

    def left(self, ws: Any) -> None:
        self.screens.pop(ws, None)
        self.carded.discard(ws)

    def _busy(self) -> bool:
        return bool(self.server.is_prompting or self.server.free.on)

    def cards(self) -> dict[str, Any]:
        """What a screen that may answer is shown. During a read there is nothing: it waits."""
        if self._busy():
            return {"type": "camera_access", "asks": []}
        return {"type": "camera_access", "asks": [{"id": a["id"], "name": a["name"], "number": a["number"], "all": self.guarded() and not a["away"], "phone": "camera" in a}
                                                  for a in self.asking]}

    async def tell(self, ws: Any = None) -> None:
        """The requests, to the screens that may answer them and to no other."""
        message = self.cards()
        for screen, who in list(self.screens.items()) if ws is None else [(ws, self.screens.get(ws, ""))]:
            if who == "own" or self.device(who):
                with contextlib.suppress(ConnectionError, RuntimeError):
                    await screen.send_json(message)
                    self.carded.add(screen)
            elif screen in self.carded:                 # removed a moment ago, with a card on it
                self.carded.discard(screen)
                with contextlib.suppress(ConnectionError, RuntimeError):
                    await screen.send_json({"type": "camera_access", "asks": []})

    async def _changed(self) -> None:
        now = json.dumps(self.cards()["asks"])
        if now != (self._told or "[]"):
            await self.tell()
            self._told = now if now != "[]" else ""

    # ------------------------------------------------------------ requests
    def _sweep(self, passed: float) -> None:
        now, busy = self.clock(), self._busy()
        for a in list(self.asking):
            if not busy:
                a["left"] -= passed
            if (a["left"] <= 0 or now - a["at"] > WAITS_AT_MOST) and "camera" in a:
                self.ran_out[a["mark"]] = now
            # Let in meanwhile, in Studio or with the PIN: nothing left to answer
            if a["left"] <= 0 or now - a["at"] > WAITS_AT_MOST or now - a["looked"] > STILL_THERE or ("camera" not in a and self.device(a["mark"])):
                self.asking.remove(a)
        self.ran_out = {m: t for m, t in self.ran_out.items() if now - t < AFTER_NO}
        self.told_no = {m: t for m, t in self.told_no.items() if now - t < AFTER_NO}

    async def _watch(self) -> None:
        was = self.clock()
        while self.asking:
            await asyncio.sleep(0.5)
            now = self.clock()
            self._sweep(now - was)
            was = now
            await self._changed()

    def _ask(self, mark: str, name: str, who: str, **more: Any) -> str:
        """A request put up. Returns why not, if it wasn't."""
        if any(a["mark"] == mark for a in self.asking):
            return ""
        if mark in self.told_no:
            return "Someone chose Not now. Try again in a couple of minutes, or type the PIN."
        if len(self.asking) >= ASKING_MOST or any(a["who"] == who for a in self.asking) or self.asks.full(who):
            return "Too many devices are asking just now. Try again in a few minutes, or type the PIN."
        self.asks.add(who)
        now = self.clock()
        numbers = set(range(10, 100)) - {a["number"] for a in self.asking}
        self.asking.append({"id": secrets.token_hex(8), "mark": mark, "name": name, "who": who, "number": secrets.choice(sorted(numbers)),
                            "at": now, "looked": now, "left": float(WAITS), "away": who.startswith("internet "), **more})
        return ""

    def _allow(self, mark: str, name: str, via: str = "allowed", here: bool = False) -> None:
        """`here`: said at this computer itself, which also puts right a list that has gone missing or can't be read."""
        self.asking = [a for a in self.asking if a["mark"] != mark]
        self._move()
        if self.device(mark):
            return
        # `again`: a person has just said yes, which an older multicam wants to hear if one had removed the device there
        self.signins.add(mark, name, via, "pp-" + hash_of("id " + mark)[:24], start=here, again=True)
        self._own_change()

    def _allow_phone(self, ask: dict[str, Any]) -> None:
        """A key for a phone that is a camera, in place of any it had. It is fetched by the phone's next question."""
        key, were = secrets.token_urlsafe(32), self.phones
        mark, now = hash_of(key), time.time()
        self.phones = [d for d in were if d.get("camera") != ask["camera"]] + [
            {"id": "pp-" + hash_of("id " + mark)[:24], "hash": mark, "name": ask["name"], "added": now, "seen": now, "again": False, "camera": ask["camera"]}]
        try:
            self._save()
        except OSError:
            self.phones = were
            raise
        self.asking.remove(ask)
        self.given[ask["mark"]] = key, self.clock() + KEY_WAITS
        self._cut()                                 # what its old key had open

    async def handle_join(self, request: web.Request) -> web.Response:
        """POST /phone/join {camera_id, name}, over and over: 202 with a code until a person presses Allow, then the key."""
        if self._public(request):
            return self._say({"error": "Only on the prompter's own network"}, 403)
        data = await self.server._recorder_body(request) if request.content_type == "application/json" else None
        camera = (data or {}).get("camera_id")
        if not isinstance(camera, str) or not CAMERA_ID.fullmatch(camera):
            return self._say({"error": "Bad request"}, 400)
        # The camera_id is no secret: the key goes to the address that asked, and to no other that says the same
        who, now = self.visitor(request), self.clock()
        mark = hash_of(f"phone {who} {camera}")
        self.given = {m: g for m, g in self.given.items() if g[1] > now and any(d["hash"] == hash_of(g[0]) for d in self.devices)}
        if mark in self.given:
            return self._say({"key": self.given[mark][0]})
        if now - self.told_no.get(mark, float("-inf")) < AFTER_NO:
            return self._say({"error": "Someone chose Not now. Try again in a couple of minutes.", "declined": True}, 403)
        if now - self.ran_out.pop(mark, float("-inf")) < AFTER_NO:
            return self._say({"error": "Nobody answered. You can ask again.", "ran_out": True}, 410)
        if self._ask(mark, clean_name(data.get("name")), who, camera=camera):
            return self._say({"error": "Too many devices are asking just now. Try again in a few minutes."}, 429)
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._watch())
        ask = next(a for a in self.asking if a["mark"] == mark)
        ask["looked"] = now
        await self._changed()
        return self._say({"code": str(ask["number"]), "waiting": True, "reading": self._busy()}, 202)

    def state(self, request: web.Request) -> dict[str, Any]:
        """How things stand for the device asking, and the list for one that may change it."""
        mark = self.mark(request)
        mine, wait = self.device(mark), next((a for a in self.asking if a["mark"] == mark), None) if mark else None
        out: dict[str, Any] = {"me": "allowed" if mine else "waiting" if wait else "no" if mark in self.told_no else "new",
                               "shut": self.shut(request), "open": self.open_to(request)}
        if self.own_screen(request):
            out["others"] = self.others             # this computer's own screen has the switch
        if wait:
            wait["looked"] = self.clock()
            out.update(number=wait["number"], reading=self._busy())
        if self.may_answer(request):
            devices: dict[str, dict[str, Any]] = {}          # each once, however many sign-ins it has
            for d in self.devices:
                one = devices.setdefault(d["id"], {"id": d["id"], "name": d["name"], "added": d["added"], "seen": d["seen"], "mine": False, "phone": "camera" in d})
                one["seen"], one["mine"] = max(one["seen"], d["seen"]), one["mine"] or bool(mine and d["id"] == mine["id"])
            out["devices"] = list(devices.values())
            out["asks"], out["on"], out["turn"] = self.cards()["asks"], self.guarded(), self.may_turn(request)
            if out["turn"] and out["on"] and (pin := self.signins.pin()):
                out["pin"] = pin
        return out

    # ------------------------------------------------------------ multicam
    def _multicam(self) -> str:
        """Multicam's address, if it is on this same computer: its key and PIN go nowhere else."""
        url = self.server.multicam_url
        return url if urlparse(url).hostname in HERE else ""

    async def _to_multicam(self, method: str, path: str, body: Any = None, headers: dict[str, str] | None = None) -> tuple[int, dict[str, Any]]:
        """(status, answer); status 0 if there was none. Nothing that is sent or answered is ever printed."""
        url = self._multicam()
        if not url:
            return 0, {}
        try:
            async with (aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5)) as session,
                        session.request(method, url + path, json=body, headers=headers, allow_redirects=False) as r):
                try:
                    data = await r.json(content_type=None)
                except ValueError:
                    data = {}
                return r.status, data if isinstance(data, dict) else {}
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError):
            return 0, {}

    async def _grant(self, request: web.Request) -> web.Response:
        """A code for multicam's page in this device's frame. `off`: there are none to be had, so its PIN page stays."""
        device, key = self.device(self.mark(request)), host_key()
        if not key or not self._multicam():
            return self._say({"off": True})
        if self.own_screen(request):                # the Pi's own screen: asked for only where multicam's trust_localhost is off
            if self.grants.full("screen"):
                return self._say({"off": True})
            self.grants.add("screen")
            status, got = await self._to_multicam("POST", "/api/auth/grant", {
                "device_id": "pp-screen", "device_name": "The PiPrompter's screen", "via": "kiosk"}, {KEY_HEADER: key})
            code = got.get("code")
            return self._say({"me": "allowed", "code": code} if status == 200 and isinstance(code, str) and code else {"off": True})
        if device is None:
            return self._say(self.state(request))
        if self.grants.full(device["id"]):
            return self._say({"off": True})
        self.grants.add(device["id"])
        public = self._public(request)
        body = {"device_id": device["id"], "device_name": clean_name(device.get("name")), "via": "internet" if public else "wifi"}
        if public:
            body["internet_auth"] = True            # the gate has seen its sign-in, or it would not be here
        if device.get("again"):
            body["approved_again"] = True
        status, got = await self._to_multicam("POST", "/api/auth/grant", body, {KEY_HEADER: key})
        code = got.get("code")
        if status == 200 and isinstance(code, str) and code:
            if device.get("again"):
                with contextlib.suppress(OSError):
                    self.signins.edit(device["token_sha256"], again=None)
                    self._own_change()
            return self._say({"me": "allowed", "code": code})
        if status == 403 and got.get("removed") is True:
            # Removed in multicam by a person: out here too, until a person says yes again
            self.signins.remove(device["id"])
            self._own_change()
            self._cut(request)
            return self._say(self.state(request))
        if status == 409:
            return self._say({"closed": True})      # its Phones and tablets is switched off: no code and no PIN would do
        print(f"[CAMERAS] multicam gave no code for a device ({status or 'no answer'})")
        return self._say({"off": True})

    async def _pin(self, request: web.Request, mark: str, name: str, pin: str) -> web.Response:
        who = self.visitor(request)
        if self.pins.full(who):
            return self._say({"error": "Too many wrong PINs. Try again later, or ask."}, 429)
        if not re.fullmatch(r"\d{4,8}", pin):
            return self._say({"error": "The PIN is 4 to 8 digits"}, 400)
        if self.code and self.clock() < self.code[1] and secrets.compare_digest(pin, self.code[0]):
            self.code = None
            self._allow(mark, name, "ssh", here=True)
            await self._changed()
            return self._say(self.state(request))
        self.pins.add(who)                          # counted before the answer, so many at once don't slip by
        if self.signins.has_pin_file():
            if self.signins.pin_fits(pin):
                self._uncount(who)
                self._allow(mark, name, "pin")
                await self._changed()
                return self._say(self.state(request))
            if self.signins.pin() is None:
                self._uncount(who)
                return self._say({"error": "The PIN has to be set again on the computer itself. Ask instead"}, 409)
            return self._say({"error": "That PIN isn't right"}, 403)
        # None is shared yet: an older multicam may have one of its own
        status, got = await self._to_multicam("POST", "/api/login", {"pin": pin})
        if status == 200 and got.get("ok") is True:
            self._uncount(who)
            self._allow(mark, name, "pin")
            await self._changed()
            return self._say(self.state(request))
        if status != 403:
            self._uncount(who)
            return self._say({"error": "That isn't a code, and multicam didn't answer about its PIN. Try again"}, 502)
        if await phones_on(self._multicam()) is False:
            self._uncount(who)
            return self._say({"error": "Phones and tablets is turned off in multicam, so its PIN can't be used. Ask instead"}, 409)
        return self._say({"error": str(got.get("error") or "That PIN isn't right")[:120]}, 403)

    def _uncount(self, who: str) -> None:
        for q in (self.pins.seen.get(who), self.pins.all):
            if q:
                q.pop()

    async def _remove(self, id_: str) -> dict[str, Any]:
        """Out here, and out of multicam at once. `ended` is false if multicam didn't say so."""
        gone = next((d for d in self.devices if d["id"] == id_), None)
        if gone is None:
            return {"ended": True}
        if "camera" in gone:                        # multicam never heard of this key
            self.phones.remove(gone)
            self._save()
            return {"ended": True}
        self.signins.remove(id_)
        self._own_change()
        status, _ = await self._to_multicam("DELETE", "/api/lan/devices/" + quote(id_, safe=""), headers=key_headers(self._multicam()))
        return {"ended": status in (200, 404)}      # 404: it had no sign-in there

    # ------------------------------------------------------------ the pages
    @staticmethod
    def _say(data: dict[str, Any], status: int = 200) -> web.Response:
        return web.json_response(data, status=status, headers={"Cache-Control": "no-store"})

    async def handle_get(self, request: web.Request) -> web.Response:
        return self._say(self.state(request))

    async def _here_only(self, do: str, data: dict[str, Any]) -> web.Response:
        """From this computer itself (its own screen, or over SSH): a code, a device let in by its hash."""
        if do == "code":
            self.code = (f"{secrets.randbelow(10 ** 6):06d}", self.clock() + CODE_LASTS)
            return self._say({"code": self.code[0], "lasts": CODE_LASTS})
        else:
            mark = str(data.get("hash") or "")
            if not re.fullmatch(r"[0-9a-f]{64}", mark):
                return self._say({"error": "Bad request"}, 400)
            if self.device(mark) is None and len(self.signins.rows()) >= MOST:
                return self._say({"error": "The list is full"}, 409)
            self._allow(mark, clean_name(data.get("name")), "ssh", here=True)
            await self._changed()
        return self._say({"on": self.guarded(), "devices": [d["name"] for d in self.devices]})

    async def _turn(self, request: web.Request, on: Any) -> web.Response:
        """The door on or off, for every app of the suite here."""
        if not isinstance(on, bool):
            return self._say({"error": "Bad request"}, 400)
        self.signins.need(on)
        if on and not self.on:                      # it was off for the PiPrompter alone
            config = load_config()
            config["device_access"] = {"on": True}
            if not save_config(config):
                return self._say({"error": "Couldn't save the settings"}, 500)
            self.on = True
        self._own_change()
        self._cut(request)
        await self.tell()
        print(f"[DEVICES] {'A device must be let in' if on else 'Anyone on the same network is in'}, in the suite's other apps too")
        return self._say(self.state(request))

    async def handle_post(self, request: web.Request) -> web.Response:
        """{do: ask | cancel | pin | allow | decline | remove | grant, door from a device that may turn it, and code | let | others from here}. Other sites are refused before this (same_site_only)."""
        if request.content_type != "application/json":
            return self._say({"error": "Bad request"}, 400)
        data = await self.server._recorder_body(request)
        do, id_ = (data or {}).get("do"), str((data or {}).get("id") or "")
        try:
            if do == "grant":
                return await self._grant(request)
            if do == "door":
                return await self._turn(request, data.get("on")) if self.may_turn(request) else self._say({"error": "This device can't do that"}, 403)
            if do == "others":
                return await self._let_others(request, data.get("on")) if self.own_screen(request) else self._say({"error": "This device can't do that"}, 403)
            if do in ("code", "let"):
                return await self._here_only(do, data) if self.own_screen(request) else self._say({"error": "This device can't do that"}, 403)
            if do in ("ask", "cancel", "pin"):
                mark, name = self.mark(request), clean_name(data.get("name"))
                if not mark:
                    return self._say({"error": "This browser keeps no cookies, so it can't be remembered. Allow them, then open the remote again."}, 400)
                if self.device(mark):
                    return self._say(self.state(request))
                if do == "pin":
                    return await self._pin(request, mark, name, str(data.get("pin") or "").strip())
                why = ""
                if do == "cancel":
                    self.asking = [a for a in self.asking if a["mark"] != mark]
                else:
                    who = self.visitor(request)
                    if self.own_screen(request) and data.get("from"):      # Studio here passes on who asked it, so that each counts for itself
                        who = f"studio {clean_name(data['from'])}"
                    why = self._ask(mark, name, who)
                    if self.asking and (self._task is None or self._task.done()):
                        self._task = asyncio.create_task(self._watch())
                await self._changed()
                return self._say({"error": why}, 429) if why else self._say(self.state(request))
            if do in ("allow", "decline", "remove"):
                if not self.may_answer(request):
                    return self._say({"error": "This device can't do that"}, 403)
                more: dict[str, Any] = {}
                if do == "remove":
                    more = await self._remove(id_)
                    self._cut(request)
                    await self.tell()
                else:
                    ask = next((a for a in self.asking if a["id"] == id_), None)
                    if ask is None:
                        await self.tell()
                        return self._say({"error": "That request has run out"}, 410)
                    if do == "allow":
                        if len(self.phones) >= PHONES_MOST if "camera" in ask else len(self.signins.rows()) >= MOST:
                            return self._say({"error": "The list is full. Remove a device under Settings first"}, 409)
                        if "camera" in ask:
                            self._allow_phone(ask)
                        else:
                            self._allow(ask["mark"], ask["name"], "internet" if ask["away"] else "allowed", here=self.own_screen(request))
                    else:
                        self.asking.remove(ask)
                        self.told_no[ask["mark"]] = self.clock()
                await self._changed()
                return self._say({**self.state(request), **more})
        except OSError as e:
            return self._say({"error": f"Couldn't save the list of devices: {type(e).__name__}"}, 500)
        return self._say({"error": "Bad request"}, 400)

    async def stop(self) -> None:
        if self._looker:
            self._looker.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._looker
            self._looker = None
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None


def main(argv: list[str] | None = None) -> int:
    """Over SSH, on the Pi: asked of the running prompter, or put in the settings file if it isn't running."""
    import urllib.request
    parser = argparse.ArgumentParser(prog="python -m autocue.camera_access", description="Who may use the PiPrompter from the network.")
    parser.add_argument("do", choices=("off", "on", "code", "list"), help="off: anyone on the same network is in, to multicam too; on: a device must be let in; "
                        "code: a code to type on a new device, once; list: the devices let in")
    do, config = parser.parse_args(argv).do, load_config()
    body = {"off": {"do": "door", "on": False}, "on": {"do": "door", "on": True}, "code": {"do": "code"}, "list": None}[do]
    request = urllib.request.Request(f"http://127.0.0.1:{config.get('port') or 8000}/camera-access", headers={"Content-Type": "application/json"},
                                     data=None if body is None else json.dumps(body).encode())
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=10) as r:
            got = json.load(r)
    except (OSError, ValueError) as e:
        if do not in ("off", "on"):
            print(f"The prompter didn't answer ({type(e).__name__}). Is it running?", file=sys.stderr)
            return 1
        SignIns(shared_folder()).need(do == "on")
        if do == "on" and (config.get("device_access") or {}).get("on") is False:
            config["device_access"] = {"on": True}
            if not save_config(config):
                return 1
        print(f"The prompter didn't answer, but it's saved for the suite: {do}, now and from its next start.")
        return 0
    if do == "code":
        print(f"{got['code']}  (type it on the new device within {got['lasts'] // 60} minutes; it works once)")
    else:
        print("A device must be let in." if got["on"] else "Anyone on the network is in.")
        for d in got["devices"] if do == "list" else []:
            print(f"  {d['name']}, since {time.strftime('%d %b %Y', time.localtime(d['added']))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
