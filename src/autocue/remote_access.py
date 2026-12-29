"""
A PIN-protected entrance to the remote, for use over the internet.

The server listens on a second port, on 127.0.0.1 only, and Tailscale
Funnel publishes that port at a public https address. Every request that
arrives through this port must carry a session cookie, which is given out
for the right PIN. The normal port (home network, Tailscale, the kiosk)
is unchanged and needs no PIN.

Wrong PINs are limited per visitor and overall, so a 6-digit PIN would
take years to guess. A shorter one is allowed far fewer tries a day, so
that it holds for about as long.

Even with the PIN, this entrance never takes the prompter off its
network and never deletes what was filmed: those are done at home.
"""

from __future__ import annotations

import hashlib
import hmac
import html
import os
import re
import secrets
import time
from collections import deque
from pathlib import Path
from typing import Any, TypedDict

from aiohttp import web

COOKIE = "autocue_pin"
COOKIE_DAYS = 30
PER_VISITOR = (5, 10 * 60)    # wrong PINs allowed per visitor per 10 minutes
OVERALL = (30, 60 * 60)       # and from everyone together per hour
OVERALL_SHORT = (30, 24 * 60 * 60)    # ... per day, for a PIN of fewer than 6: 10,000 PINs then take most of a year
LONG_PIN = 6
# What is done at home only: joining or leaving a network (the prompter would be gone from here), and deleting what was filmed
AT_HOME_ONLY = re.compile(r"/wifi/(connect|forget|hotspot)|/network/[a-z]+|/storage/(clear|delete)")
AT_HOME_MESSAGES = ("delete_recording",)      # the same, of what a screen asks for over its socket
AT_HOME = "That can only be done on the same network as the prompter, not over the internet"


class RemoteAccessConfig(TypedDict):
    """The public entrance: Tailscale Funnel points at this port."""
    port: int | None      # None = off
    pin: str | None


def load_key(path: Path) -> bytes:
    """A random key kept on disk, so sessions survive a restart."""
    try:
        key = path.read_bytes()
        if len(key) >= 32:
            return key
    except OSError:
        pass
    key = secrets.token_bytes(32)
    try:
        path.write_bytes(key)
        os.chmod(path, 0o600)
    except OSError:
        pass
    return key


class PinGate:
    """Checks the PIN cookie on requests that came in through the public port."""

    def __init__(self, port: int, pin: str, key: bytes, clock=time.time) -> None:
        self.port = port
        self.pin = str(pin)
        # Changing the PIN signs everyone out
        self.token = hmac.new(key, b"pin:" + self.pin.encode(), hashlib.sha256).hexdigest()
        self.clock = clock
        self.overall = OVERALL if len(self.pin) >= LONG_PIN else OVERALL_SHORT
        self.failures: dict[str, deque[float]] = {}
        self.all_failures: deque[float] = deque()

    # ----------------------------------------------------------- requests

    def is_public(self, request: web.Request) -> bool:
        transport = request.transport
        sock = transport.get_extra_info("sockname") if transport else None
        return bool(sock) and sock[1] == self.port

    def signed_in(self, request: web.Request) -> bool:
        return hmac.compare_digest(request.cookies.get(COOKIE, ""), self.token)

    @web.middleware
    async def middleware(self, request: web.Request, handler) -> web.StreamResponse:
        if not self.is_public(request):
            return await handler(request)
        if request.path == "/pin":
            if request.method == "POST":
                return await self._check_pin(request)
            return self._page()
        if not self.signed_in(request):
            if request.method == "GET" and request.path in ("/", "/remote", "/prompter", "/tv"):
                raise web.HTTPFound("/pin")
            if request.method == "GET" and LOOK.fullmatch(request.raw_path):
                return await handler(request)
            return web.json_response({"error": "PIN needed"}, status=401)
        if request.path == "/":
            raise web.HTTPFound("/remote")
        if request.method not in ("GET", "HEAD") and AT_HOME_ONLY.fullmatch(request.path):
            return web.json_response({"error": AT_HOME}, status=403)
        return await handler(request)

    # ------------------------------------------------------------ the PIN

    def _visitor(self, request: web.Request) -> str:
        # Funnel passes on the visitor's address. The last one: whatever stands before it, the visitor may have written
        fwd = request.headers.get("X-Forwarded-For", "")
        return fwd.split(",")[-1].strip() or "unknown"

    def _prune(self, q: deque[float], window: float) -> None:
        now = self.clock()
        while q and now - q[0] > window:
            q.popleft()

    def locked(self, visitor: str) -> bool:
        q = self.failures.setdefault(visitor, deque())
        self._prune(q, PER_VISITOR[1])
        self._prune(self.all_failures, self.overall[1])
        return len(q) >= PER_VISITOR[0] or len(self.all_failures) >= self.overall[0]

    def _fail(self, visitor: str) -> None:
        now = self.clock()
        self.failures.setdefault(visitor, deque()).append(now)
        self.all_failures.append(now)

    async def _check_pin(self, request: web.Request) -> web.StreamResponse:
        visitor = self._visitor(request)
        if self.locked(visitor):
            return self._page("Too many wrong PINs. Try again later.", status=429)
        form = await request.post()
        entered = str(form.get("pin", "")).strip()
        if not hmac.compare_digest(entered.encode(), self.pin.encode()):
            self._fail(visitor)
            return self._page("Wrong PIN", status=403)
        resp = web.HTTPFound("/remote")
        resp.set_cookie(COOKIE, self.token, max_age=COOKIE_DAYS * 86400,
                        httponly=True, secure=True, samesite="Lax", path="/")
        raise resp

    def _page(self, message: str = "", status: int = 200) -> web.Response:
        msg = f'<p class="msg">{html.escape(message)}</p>' if message else ""
        return web.Response(status=status, content_type="text/html", text=PIN_PAGE.replace("{msg}", msg))


def make_gate(config: dict[str, Any] | None, key_path: Path) -> PinGate | None:
    """A PinGate if the public entrance is set up, else None."""
    if not config or not config.get("port"):
        return None
    pin = str(config.get("pin") or "").strip()
    if len(pin) < 4:
        raise ValueError("remote_access.pin must be set (6 or more digits recommended)")
    if len(pin) < LONG_PIN:
        print(f"[REMOTE] The internet entrance's PIN has fewer than {LONG_PIN} characters: a longer one is much harder to guess")
    return PinGate(int(config["port"]), pin, load_key(key_path))


# What the PIN page is drawn with: the theme's own files, by name, and nothing else. They say nothing about the prompter
LOOK = re.compile(r"/gg/gg-[a-z0-9-]+[.](css|woff2|svg)")

PIN_PAGE = """<!DOCTYPE html>
<html lang="en-GB" data-gg-theme="midnight"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>PiPrompter</title>
<link rel="stylesheet" href="/gg/gg-theme.css">
<style>
  body { margin: 0; min-height: 100vh; display: flex; align-items: center; justify-content: center;
         background: var(--gg-bg); color: var(--gg-text); font-family: var(--gg-font); }
  form { width: 280px; text-align: center; }
  .gg-lockup { font-size: 48px; margin-bottom: 28px; }
  input { width: 100%; box-sizing: border-box; padding: 14px; font-size: 24px; text-align: center; font-family: inherit;
          letter-spacing: 6px; background: var(--gg-panel); color: var(--gg-text); border: 1px solid var(--gg-line);
          border-radius: var(--gg-radius-sm); }
  input::placeholder { color: var(--gg-muted); }
  input:focus-visible, button:focus-visible { outline: 3px solid var(--gg-focus); outline-offset: 2px; }
  button { margin-top: 12px; width: 100%; min-height: var(--gg-touch); padding: 14px; font: 700 17px var(--gg-font);
           background: var(--gg-accent); color: var(--gg-on-accent); border: 0; border-radius: var(--gg-radius-sm); }
  .msg { color: var(--gg-error-text); }
</style></head>
<body><form method="post" action="/pin">
  <div class="gg-lockup centre"><b>PiPrompter</b><span>by <i class="gg-wordmark" role="img" aria-label="GorillaGear"></i></span></div>
  {msg}
  <input name="pin" type="password" inputmode="numeric" autocomplete="current-password" placeholder="PIN" aria-label="PIN" autofocus>
  <button type="submit">Open the remote</button>
</form></body></html>
"""
