"""
A PIN-protected entrance to the remote, for use over the internet.

The server listens on a second port, on 127.0.0.1 only, and Tailscale
Funnel publishes that port at a public https address. Every request that
arrives through this port must carry a session cookie, which is given out
for the right PIN. The normal port (home network, Tailscale, the kiosk)
is unchanged and needs no PIN.

Wrong PINs are limited per visitor and overall, so a 6-digit PIN would
take years to guess.
"""

from __future__ import annotations

import hashlib
import hmac
import html
import os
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
            if request.method == "GET" and request.path in ("/", "/remote"):
                raise web.HTTPFound("/pin")
            return web.json_response({"error": "PIN needed"}, status=401)
        if request.path == "/":
            raise web.HTTPFound("/remote")
        return await handler(request)

    # ------------------------------------------------------------ the PIN

    def _visitor(self, request: web.Request) -> str:
        # Funnel passes on the visitor's address
        fwd = request.headers.get("X-Forwarded-For", "")
        return fwd.split(",")[0].strip() or "unknown"

    def _prune(self, q: deque[float], window: float) -> None:
        now = self.clock()
        while q and now - q[0] > window:
            q.popleft()

    def locked(self, visitor: str) -> bool:
        q = self.failures.setdefault(visitor, deque())
        self._prune(q, PER_VISITOR[1])
        self._prune(self.all_failures, OVERALL[1])
        return len(q) >= PER_VISITOR[0] or len(self.all_failures) >= OVERALL[0]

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
    return PinGate(int(config["port"]), pin, load_key(key_path))


PIN_PAGE = """<!DOCTYPE html>
<html lang="en-GB"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Autocue</title>
<style>
  body { margin: 0; min-height: 100vh; display: flex; align-items: center; justify-content: center;
         background: #0d0d0d; color: #eee; font-family: system-ui, sans-serif; }
  form { width: 280px; text-align: center; }
  h1 { font-size: 20px; color: #ffd400; letter-spacing: 2px; }
  input { width: 100%; box-sizing: border-box; padding: 14px; font-size: 24px; text-align: center;
          letter-spacing: 6px; background: #1a1a1a; color: #fff; border: 1px solid #333; border-radius: 8px; }
  button { margin-top: 12px; width: 100%; padding: 14px; font-size: 17px; font-weight: 700;
           background: #ffd400; color: #000; border: 0; border-radius: 8px; }
  .msg { color: #ff6b6b; }
</style></head>
<body><form method="post" action="/pin">
  <h1>AUTOCUE</h1>
  {msg}
  <input name="pin" type="password" inputmode="numeric" autocomplete="current-password" placeholder="PIN" autofocus>
  <button type="submit">Open the remote</button>
</form></body></html>
"""
