"""
Copy my setup: what GORILLAGEAR Studio takes along from one of a person's
devices to another, after somebody pressed Allow on the one it comes from.

Two things are kept by the prompter: what happens after filming, and the
accounts the prompter signs in to itself. Studio on this same computer asks
for them, locks them for the one device they go to, and puts them in there.
Nothing here goes to any other address, and no key is ever written to the
log or shown on a page.

What is about this device stays: which computer it sends to, the cameras'
own Wi-Fi logins, folders and drives.
"""

from __future__ import annotations

import contextlib
import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import director as director_keys
from . import online as online_keys
from .config import load_config, save_config
from .deliver import _private

if TYPE_CHECKING:
    from .server import WebServer

VERSION = 1
FOOTAGE = ("card", "auto", "proxies", "edit")
HANDOVER = ("on", "clips", "proxies")
ACCOUNTS = ("drive", "assemblyai", "auphonic", "claude")
SPENT = "expired"       # in place of a pass that lasts an hour: whoever has the sign-in gets one of its own


def _drive(config: Path, client: Path) -> dict[str, str] | None:
    """The Google client and the sign-in, without the pass of the hour, so that it is the same every time it is asked for."""
    kept: dict[str, str] = {}
    with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
        said = json.loads(client.read_text(encoding="utf-8"))
        kept = {"id": str(said["id"]), "secret": str(said["secret"])}
    with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
        lines = dict(re.findall(r"^(\w+) = (.*)$", config.read_text(encoding="utf-8"), re.MULTILINE))
        kept = {"id": lines["client_id"], "secret": lines["client_secret"], "refresh": str(json.loads(lines["token"])["refresh_token"])}
    return kept or None


def give(server: WebServer, accounts: bool = True) -> dict[str, Any]:
    """Everything of the prompter's that is copied. With accounts, the keys are in it."""
    config = load_config()
    footage, sends = config.get("footage") or {}, server.handover_settings
    said: dict[str, Any] = {"version": VERSION, "after": {
        "delivery": dict(server.delivery.settings),
        "footage": {k: bool(footage.get(k, True)) for k in FOOTAGE},
        "handover": {k: bool(sends[k]) for k in HANDOVER}}}
    if accounts:
        online = config.get("online") or {}
        speech, auphonic = online_keys.load_key(server.online.key_file), getattr(server.enhancing.service, "key_file", None)
        said["accounts"] = {
            "drive": _drive(server.delivery.config, server.delivery.client),
            # The key only works in the place the account is in
            "assemblyai": {"key": speech, "region": online.get("region", "us"), "enabled": bool(online.get("enabled"))} if speech else None,
            "auphonic": {"key": key} if auphonic and (key := online_keys.load_key(auphonic)) else None,
            "claude": {"key": key} if (key := director_keys.load_key(server.line_check.director.key_file)) else None}
    return said


async def take(server: WebServer, said: dict[str, Any]) -> None:
    """
    Puts in what is given and leaves the rest. An account that is None is signed out here, and its key deleted.
    Raises ValueError if something makes no sense, before anything is changed, and OSError if it can't be written.
    """
    after, accounts = said.get("after"), said.get("accounts")
    if said.get("version") != VERSION or not isinstance(after, dict | None) or not isinstance(accounts, dict | None):
        raise ValueError("That comes from a different version of the prompter. Update both")
    accounts = {k: v for k, v in (accounts or {}).items() if k in ACCOUNTS}
    if any(not isinstance(v, dict | None) for v in accounts.values()) or any(not isinstance(v, dict) for v in (after or {}).values()):
        raise ValueError("That can't be read")
    _check(accounts)
    config = load_config()
    if after:
        if "delivery" in after:
            config["delivery"] = server.delivery.fitting({**(config.get("delivery") or {}), **after["delivery"]})
        for part, names in (("footage", FOOTAGE), ("handover", HANDOVER)):
            config[part] = {**(config.get(part) or {}), **{k: bool(v) for k, v in after.get(part, {}).items() if k in names}}
        before = server.footage.settings
        server._now_by_itself(config, *((before[k], config["footage"].get(k, before[k])) for k in ("auto", "edit")),
                              (server.delivery.settings["auto"], config["delivery"]["auto"]))
    speech = accounts.get("assemblyai")
    if "assemblyai" in accounts:
        config["online"] = {**(config.get("online") or {}), "enabled": bool(speech and speech.get("enabled")),
                            **({"region": speech["region"]} if speech else {})}
    _write(server, accounts)
    if (after or "assemblyai" in accounts) and not save_config(config):
        raise OSError("Couldn't save the settings")
    if after:
        server.footage.configure(config["footage"])
        server.delivery.configure(config["delivery"])
        server._handover = None         # read again when it is next asked for
        server.pipeline.save()
        await server._footage_changed()
    if "assemblyai" in accounts:
        server.online.configure(config["online"])
        server.online.key_changed()
        await server._online_changed()
    if "auphonic" in accounts:
        await server.broadcast({"type": "cleaning", **server._cleaning_state()})
    if "claude" in accounts:
        await server._line_check_changed()
    if after or "drive" in accounts:
        await server._delivery_changed()


def _check(accounts: dict[str, dict[str, Any] | None]) -> None:
    for name, a in accounts.items():
        if a is None:
            continue
        if name == "drive":
            # These go into a settings file with a line for each: nothing may bring a line of its own
            wanted = ("id", "secret", "refresh") if "refresh" in a else ("id", "secret")
            if not str(a.get("id") or "").endswith(".apps.googleusercontent.com") or any(
                    not re.fullmatch(r"[\x21-\x7e]{4,2000}", str(a.get(k) or "")) for k in wanted):
                raise ValueError("The Google Drive sign-in can't be read")
        elif not re.fullmatch(r"[\x21-\x7e]{20,200}", str(a.get("key") or "")) or (
                name == "assemblyai" and a.get("region") not in online_keys.HOSTS) or (
                name == "claude" and not str(a["key"]).startswith("sk-ant-")):
            raise ValueError("A key can't be read")


def _write(server: WebServer, accounts: dict[str, dict[str, Any] | None]) -> None:
    for name, a in accounts.items():
        if name == "drive":
            if a is None or "refresh" not in a:
                server.delivery.sign_out()
            if a is None:
                server.delivery.client.unlink(missing_ok=True)
            else:
                _private(server.delivery.client, json.dumps({"id": a["id"], "secret": a["secret"]}))
                if "refresh" in a:
                    server.delivery.signin = None
                    server.delivery._write_config(a, {"access_token": SPENT, "refresh_token": a["refresh"], "expires_in": -3600})
            continue
        path, keys = {"assemblyai": (server.online.key_file, online_keys), "auphonic": (getattr(server.enhancing.service, "key_file", None), online_keys),
                      "claude": (server.line_check.director.key_file, director_keys)}[name]
        if path is None:
            continue
        if a is None:
            keys.delete_key(path)
        else:
            keys.save_key(str(a["key"]), path)
