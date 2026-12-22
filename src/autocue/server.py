# Copyright © 2025 Ed Nutting
# SPDX-License-Identifier: MIT
# See LICENSE file for details

"""
Web server for the autocue interface.
Serves the HTML UI and handles WebSocket connections for real-time updates.
"""

import asyncio
import contextlib
import gzip
import json
import logging
import os
import re
import shutil
import socket
import time
import traceback
from collections import deque
from collections.abc import Callable, Iterator
from html import escape as html_escape
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from aiohttp import web

from . import __version__, debug_log, handover, multicam_link, storage
from . import battery as batteries
from . import director as director_keys
from . import online as online_keys
from . import recorder as recorders
from .audio import device_name, find_input, input_devices, rescan_devices
from .cleancheck import CleanCheck
from .cleaning import Cleaner
from .config import (
    DEFAULT_CONFIG,
    MODES,
    DisplaySettings,
    load_config,
    mode_of,
    save_config,
    update_config_display,
)
from .deliver import Delivery
from .devices import Bluetooth
from .devices import inputs as control_devices
from .drive_sync import DriveSync
from .enhance import Enhancing
from .freestyle_run import FreestyleRun
from .ftpin import Inbox, addresses
from .ingest import Footage
from .linecheck import LineCheck
from .monitor import Monitor, playing_to
from .monitor import inputs as bluetooth_mics
from .monitor import label as input_label
from .monitor import outputs as sound_outputs
from .monitor import write_default as sound_default
from .netwatch import NetWatch
from .online import Online
from .pipeline import Pipeline
from .power import Power
from .profiles import Profiles
from .providers import download_model_with_progress, get_all_available_models, is_model_downloaded
from .releases import ReleaseError
from .remote_access import PinGate, make_gate
from .review_player import ReviewPlayer, pieces_from
from .script_diff import remap_index
from .script_parser import ParsedScript, RawToken, parse_script, render_markdown, strip_frontmatter
from .soundcheck import SoundCheck
from .takes import TakeLog
from .updates import Updates, at_home
from .ups import Board, Ups
from .wifi import WiFi, WiFiError

logger = logging.getLogger(__name__)

# The reading fonts' file names: nothing with a slash or a dot-dot gets through
FONT_NAME = re.compile(r"[a-z0-9-]+[.]woff2")
# The shared theme's, which the PIN page may load too (remote_access.LOOK)
LOOK_NAME = re.compile(r"gg-[a-z0-9-]+[.](css|woff2|svg)")
LOOK_TYPES = {"css": "text/css", "woff2": "font/woff2", "svg": "image/svg+xml"}


class WordIndexingHTMLParser(HTMLParser):
    """HTML parser that wraps text words with span elements containing raw token indices.

    Uses the ParsedScript to map each raw token to its index, ensuring the UI
    highlights match what the tracker returns.
    """

    def __init__(self, parsed_script: ParsedScript) -> None:
        super().__init__()
        self.parsed_script: ParsedScript = parsed_script
        # Build a map from raw token text (lowercased) at each position to its index
        # This handles the case where the same word appears multiple times
        self.raw_token_iter: Iterator[RawToken] = iter(
            parsed_script.raw_tokens)
        self.current_raw_token: RawToken | None = None
        self._advance_token()
        self.output: list[str] = []
        self.tag_stack: list[str] = []

    def _advance_token(self) -> None:
        """Move to the next raw token."""
        try:
            self.current_raw_token = next(self.raw_token_iter)
        except StopIteration:
            self.current_raw_token = None

    def _token_matches(self, text: str) -> bool:
        """Check if the current raw token matches the given text."""
        if self.current_raw_token is None:
            return False
        # Compare normalized versions
        return self.current_raw_token.text.lower() == text.lower()

    @staticmethod
    def _attrs(attrs: list[tuple[str, str | None]]) -> str:
        """
        A tag's attributes, written back out so that nothing in them can
        run: values are escaped (a quote in a link's title cannot end the
        attribute), handlers are left out, and a link or picture that is
        not an ordinary address goes nowhere.
        """
        out = []
        for key, value in attrs:
            key = key.lower()
            if key.startswith("on") or not re.fullmatch(r"[a-z][a-z0-9-]*", key):
                continue
            if value is None:
                out.append(f" {key}")
                continue
            if key in ("href", "src") and re.match(r"\s*(javascript|data|vbscript)\s*:", value, re.IGNORECASE):
                value = "#"
            out.append(f' {key}="{html_escape(value, quote=True)}"')
        return "".join(out)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Handle opening HTML tags."""
        attrs_str: str = self._attrs(attrs)
        self.output.append(f'<{tag}{attrs_str}>')
        self.tag_stack.append(tag)

    def handle_endtag(self, tag: str) -> None:
        """Handle closing HTML tags."""
        self.output.append(f'</{tag}>')
        if self.tag_stack and self.tag_stack[-1] == tag:
            self.tag_stack.pop()

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Handle self-closing HTML tags."""
        attrs_str: str = self._attrs(attrs)
        self.output.append(f'<{tag}{attrs_str}/>')

    def handle_data(self, data: str) -> None:
        """Process text data, wrapping words with indexed spans."""
        if not data.strip():
            # Preserve whitespace-only text
            self.output.append(data)
            return

        # Split text into words and whitespace, preserving order
        parts = re.split(r'(\s+)', data)
        result = []

        for part in parts:
            if not part:
                continue
            if part.isspace():
                # Preserve whitespace as-is
                result.append(part)
            else:
                # Escape HTML entities
                escaped = part.replace('&', '&amp;').replace(
                    '<', '&lt;').replace('>', '&gt;')

                # Check if this matches the current raw token
                if self._token_matches(part) and self.current_raw_token is not None:
                    # Wrap with span using the raw token index
                    idx = self.current_raw_token.index
                    result.append(
                        f'<span class="word" data-word-index="{idx}">{escaped}</span>')
                    self._advance_token()
                else:
                    # No matching token - output as-is (shouldn't happen normally)
                    result.append(escaped)

        self.output.append(''.join(result))

    def handle_entityref(self, name: str) -> None:
        """Handle HTML entity references like &amp;."""
        self.output.append(f'&{name};')

    def handle_charref(self, name: str) -> None:
        """Handle HTML character references like &#39;."""
        self.output.append(f'&#{name};')

    def get_output(self) -> str:
        """Return the processed HTML output."""
        return ''.join(self.output)


def render_script_with_word_indices(script_text: str) -> tuple[str, int, ParsedScript]:
    """Render script to HTML with each word wrapped in an indexed span.

    Uses the three-version script parser to ensure:
    - Raw tokens get unique indices for UI highlighting
    - Speakable words (with punctuation expansion) are used for matching
    - Indices map correctly between tracker and UI

    Args:
        script_text: The raw script text (may contain Markdown)

    Returns:
        Tuple of (html_with_word_spans, total_raw_tokens, parsed_script)
    """
    # Step 0: Strip YAML frontmatter before processing
    script_text = strip_frontmatter(script_text)

    # Step 1: Render markdown to HTML
    raw_html = render_markdown(script_text)

    # Step 2: Parse script using three-version parser with rendered HTML
    # This extracts tokens from what actually appears in the HTML
    parsed_script = parse_script(script_text, raw_html)

    # Step 3: Parse HTML and wrap words with indexed spans
    parser = WordIndexingHTMLParser(parsed_script)
    parser.feed(raw_html)
    indexed_html = parser.get_output()

    return indexed_html, parsed_script.total_raw_tokens, parsed_script


def _safe_name(name: str) -> str:
    """A name fit for a file: no path, no characters a disk refuses."""
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", name)
    return re.sub(r"\s+", " ", name).strip(" .")[:60].strip() or "Untitled"


SCRIPT_UNDO_S = 30.0        # the remote offers Undo for 10 s; the rest is for a slow connection


class _Sending(web.FileResponse):
    """A file on its way to a computer: until it has gone, its recording is not to be deleted."""

    def __init__(self, path: Path, stamp: str, going: dict[str, int]) -> None:
        super().__init__(path, chunk_size=1 << 20)
        self._stamp, self._going = stamp, going

    async def prepare(self, request: web.BaseRequest) -> Any:
        self._going[self._stamp] = self._going.get(self._stamp, 0) + 1
        try:
            return await super().prepare(request)
        finally:
            self._going[self._stamp] -= 1


def _script_title(text: str) -> str:
    """A name for a script that has none: its first heading."""
    found = re.search(r"^#{1,6}\s+(.+?)\s*#*\s*$", text or "", re.MULTILINE)
    return _safe_name(found.group(1)) if found else "Untitled"


READ_ME = """READ ME FIRST

This folder is one recording from the Autocue prompter, ready to edit.

0. The quick way, on Windows with Premiere Pro: double-click
   "Open in Premiere (Windows).bat". It points the timelines at the media
   wherever you have put this folder, opens the project, and shows you the
   one file to import ("... - Premiere.xml"), which brings in the footage,
   the sound and both timelines in their own bins. The rest of this page is
   for doing it by hand, or in another editor.

1. In Premiere Pro (or Resolve), import one of the two XML files:
     "... - Synced.xml"   every camera clip whole and in step with the prompter's
                          microphone, with a marker on each take.
     "... - Cutdown.xml"  the takes the reader chose, cut together in script order.
   Each has its subtitles beside it or in Subtitles/.

2. The editor will ask once where the media is. Point it at the Footage folder
   (the camera's clips) and it finds the rest. The sound is in Audio/.

3. Which sound is which:
     Audio/run_NN_....wav  the prompter's microphone, one file for each run from
                           Start to Stop. This is the quality sound. The edits cut
                           into these files, so either end of any cut can be
                           pulled out for a breath or a fade.
     The camera clips' own sound is the camera's microphone: a guide only.

4. For more than one camera: select the clips on the Synced timeline, right-click,
   Multi-Camera, Enable.

Report.txt says which takes were found in which clip, and anything that was not.
"""


def _site(value: str, scheme: str = "") -> str:
    """A host and port to compare by: lower case, without the port a scheme implies."""
    value = value.strip().lower()
    for implied, port in (("http", ":80"), ("https", ":443")):
        if value.endswith(port) and scheme in ("", implied):
            value = value[:-len(port)]
    return value


@web.middleware
async def same_site_only(request: web.Request, handler: Any) -> web.StreamResponse:
    """
    A page on some other site, open in a browser on this network, could
    otherwise post to the prompter or open its socket. A browser says
    where a request comes from (Origin): if that is not this prompter
    (the Host asked for, or the one a proxy in front says was asked for)
    anything that changes something is refused. No Origin at all (curl,
    the computer's Autocue Edit window) is let through as before.
    """
    origin = request.headers.get("Origin")
    changes = (request.method not in ("GET", "HEAD", "OPTIONS")
               or request.headers.get("Upgrade", "").lower() == "websocket")
    if origin is not None and changes:
        scheme, _, where = origin.partition("://")
        asked = {_site(request.headers.get(name, "")) for name in ("Host", "X-Forwarded-Host")} - {""}
        if not where or _site(where, scheme.lower()) not in asked:
            print(f"[SERVER] Refused {request.method} {request.path} from another site: {origin[:100]}")
            return web.json_response({"error": "This request came from another site"}, status=403)
    return await handler(request)


class Screen(web.WebSocketResponse):
    """
    One screen's socket. Everything sent to it waits in its own short line
    and is sent by its own task, so a phone that has stopped reading holds
    up nobody else: not the prompter, not the main loop. A send that takes
    longer than SEND_TIMEOUT, or a line longer than MAX_WAITING, means the
    screen is gone; its connection is cut and it joins again when it can.
    The order of messages to one screen is kept. A position that is still
    waiting when a newer one comes is replaced by it: only where the reader
    is now matters.
    """

    SEND_TIMEOUT = 2.0      # seconds one message may take to leave
    MAX_WAITING = 500       # messages; more than this and the screen is not coming back
    HEARTBEAT = 10.0        # a ping this often; no answer within half of it and the screen is dropped

    def __init__(self, **kwargs: Any) -> None:
        kwargs.setdefault("heartbeat", self.HEARTBEAT)
        super().__init__(**kwargs)
        self._line: deque[object] = deque()
        self._line_wake = asyncio.Event()
        self._line_task: asyncio.Task[None] | None = None
        self._line_transport: asyncio.BaseTransport | None = None
        self.dropped = ""       # why it was cut off, once it has been

    async def prepare(self, request: web.BaseRequest) -> Any:
        writer = await super().prepare(request)
        self._line_transport = request.transport
        self._line_task = asyncio.create_task(self._send_all())
        return writer

    async def send_json(self, data: Any, *args: Any, **kwargs: Any) -> None:
        """Put a message in the line. It never waits on the screen."""
        if self.dropped or self.closed:
            raise ConnectionResetError(self.dropped or "the screen has gone")
        if isinstance(data, dict) and data.get("type") == "position":
            for i, waiting in enumerate(self._line):
                if isinstance(waiting, dict) and waiting.get("type") == "position":
                    self._line[i] = data
                    return
        if len(self._line) >= self.MAX_WAITING:
            self._drop(f"{len(self._line)} messages behind")
            raise ConnectionResetError(self.dropped)
        self._line.append(data)
        self._line_wake.set()

    async def _send_all(self) -> None:
        try:
            while not self.closed and not self.dropped:
                if not self._line:
                    self._line_wake.clear()
                    await self._line_wake.wait()
                    continue
                message = self._line.popleft()
                try:
                    text = json.dumps(message)
                except (TypeError, ValueError) as e:
                    print(f"[WS] A message could not be sent ({e}): {str(message)[:200]}")
                    continue
                await asyncio.wait_for(self.send_str(text), self.SEND_TIMEOUT)
        except asyncio.TimeoutError:
            self._drop(f"took more than {self.SEND_TIMEOUT:g} s to take a message")
        except (ConnectionError, RuntimeError) as e:
            self._drop(str(e) or type(e).__name__)

    def _drop(self, why: str) -> None:
        """Cut the connection without waiting on it: a polite close could wait for ever too."""
        if self.dropped:
            return
        self.dropped = why
        self._line.clear()
        self._line_wake.set()
        print(f"[WS] Screen dropped: {why}")
        if self._line_transport is not None:
            with contextlib.suppress(Exception):
                self._line_transport.abort()  # type: ignore[attr-defined]

    def done(self) -> None:
        """The connection has ended: stop its sender."""
        if self._line_task is not None and self._line_task is not asyncio.current_task():
            self._line_task.cancel()


class WebServer:
    """
    Serves the autocue web interface and manages WebSocket connections.
    """

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 8000,
        initial_settings: DisplaySettings | None = None,
        samples_dir: str | None = None,
        scripts_folder: str | None = None,
        takes_dir: str = "takes",
        media_dir: str | None = None,
        media_problem: str = "",
        tc_fps: int = 25,
        remote_access: dict[str, Any] | None = None,
    ) -> None:
        self.host: str = host
        self.port: int = port
        self.app: web.Application = web.Application()
        self.websockets: set[web.WebSocketResponse] = set()
        self.runner: web.AppRunner | None = None

        # Sample scripts directory
        if samples_dir:
            self.samples_dir: Path = Path(samples_dir)
        else:
            # Default to samples/ in the project root
            self.samples_dir = Path(__file__).parent.parent.parent / "samples"

        # Extra scripts folder (from config)
        self.scripts_folder: Path | None = Path(scripts_folder) if scripts_folder else None
        # A run through the lines that want redoing: their sentence numbers, and which one is up
        self.redos: list[int] | None = None
        self.redo_at = 0
        self.redo_pause = 0.8
        self._tidying = False
        self._redo_since = 0.0
        self._redo_task: asyncio.Future[None] | None = None
        self.end_pause = 1.5        # seconds on the script's last word before the read counts as finished
        self._end_task: asyncio.Future[None] | None = None
        # Scripts edited or saved on the prompter itself
        self.saved_dir: Path = Path(takes_dir) / "scripts"

        # Current state
        self.script_text: str = ""
        self.script_html: str = ""
        self.total_words: int = 0
        self.parsed_script: ParsedScript | None = None
        self.reset_requested: bool = False
        self.jump_requested: int | None = None
        # True=start, False=stop
        self.transcript_toggle_requested: bool | None = None
        # Start transcript when script loads
        self.start_transcript_on_script: bool = False
        # Currently loaded script file (for reload from disk)
        self.loaded_script_filename: str | None = None
        self.loaded_script_source: str | None = None

        # The old hand-marked take log. Nothing starts a session on it any
        # more (takes are automatic, per line: see line_check); it is kept
        # for the prompter position it carries.
        # Recordings, their sound and footage go in the media folder: the takes
        # folder unless a drive was chosen (and is there). Saved scripts stay put.
        self.takes_dir = takes_dir
        self.media_dir: str = media_dir or takes_dir
        self.media_problem = media_problem
        self.take_log: TakeLog = TakeLog(out_dir=self.media_dir, fps=tc_fps)

        # The line log: every read of a sentence is a take of that line,
        # with a verdict when the line check is on
        self.line_check: LineCheck = LineCheck(self.media_dir, self.broadcast, fps=tc_fps)
        # What is done with a recording afterwards (footage in, the edit made, sent on): a queue of jobs
        self.pipeline: Pipeline = Pipeline(self.media_dir, self._jobs_changed, lambda: bool(self.is_prompting))
        self.line_check.held = self.pipeline.unfinished
        # Footage copied from a camera or card plugged into the prompter: the ingest stage
        self.footage: Footage = Footage(self.pipeline, self.media_dir, self._footage_changed,
                                        refresh=lambda: self.pipeline.sync(self.line_check.recordings()),
                                        inbox=Inbox(Path(self.media_dir) / "ftp_inbox"))
        self.footage.configure(load_config().get("footage"))
        self.pipeline.register("conform", self._conform_work)
        # A finished recording sent on (Google Drive): the deliver stage
        self.delivery: Delivery = Delivery(self.pipeline, self.footage.target, self._delivery_changed)
        self.remote_seen = 0.0      # when a remote last said it was open and in view
        self.delivery.eased = lambda: time.monotonic() - self.remote_seen < 25
        self.delivery.configure(load_config().get("delivery"))
        self.line_check.configure(load_config().get("line_check"))
        # Video (the cameras roll with the read) or audio (sound only): each recording notes which
        self.mode: str = mode_of(load_config().get("mode"))
        self.line_check.mode = self.mode
        self.line_check.master_changed = self._sound_changed
        # Each run's recording made into a clean one beside it: the clean stage
        self.cleaning: Cleaner = Cleaner(self.pipeline, self._masters, self.line_check)
        self.cleaning.configure(load_config().get("cleaning"))
        # And, if asked for, an enhanced one made online (it goes before the edit whenever the edit is asked for)
        self.enhancing: Enhancing = Enhancing(self.pipeline, self._masters, lambda: self.cleaning.settings)
        self._enhance_wanted()
        # Room tone and the sound check (not takes; in the takes folder, not on a drive)
        self.sound_check = SoundCheck(Path(takes_dir) / "soundcheck", Path(takes_dir) / "roomtone.wav", self._sound_check_changed)
        self.sound_check.clean_fn = self._clean_check
        self.sound_check.settings_fn = lambda: self.cleaning.settings
        self.sound_check.enhancer = self.enhancing.service
        self.sound_check.room_kept = self._room_kept
        # The check after each recording: a card on the remote with the run raw, clean and enhanced
        self.clean_check = CleanCheck(Path(takes_dir) / "check")
        self.cleaning.on_cleaned = self._run_cleaned
        self.enhancing.on_enhanced = self._runs_enhanced
        # Sound profiles: every cleaning setting and a room tone, by place
        self.profiles = Profiles(Path(takes_dir) / "profiles", Path(takes_dir) / "roomtone.wav")
        self.profiles.load(load_config().get("sound_profiles"), self.cleaning.settings)
        self.line_check.profile = self.profiles.current
        self.line_check.master_kept = self._master_kept
        # Controllers, keyboards, clickers and headsets paired over Bluetooth
        self.bluetooth: Bluetooth = Bluetooth()
        self.footage.sound_only = self.sound_only

        # Optional: an accurate transcript of each take from a speech service
        self.online: Online = Online(self.broadcast)
        self.online.configure(load_config().get("online"))
        self.line_check.online = self.online
        # Cameras rolled with the prompter (off unless set up)
        self.recorder_settings: dict[str, Any] = dict(load_config().get("recorder") or {})
        # The multicam engine, a program of its own (multicam_link.py): its page is shown full screen
        self.multicam_url = multicam_link.url_of(load_config().get("multicam"))
        # Its pictures beside the sound in the review: off unless asked for, as it is a lot for a Pi
        self.review_pictures: bool = (load_config().get("multicam") or {}).get("review_pictures") is True
        self.recorder: recorders.Recorder = recorders.Off()
        self.recorder_link: Callable[[str], Any] = recorders.BleakLink
        self.free = FreestyleRun(self)              # an unscripted shoot (freestyle_run.py)
        self.recorder_busy = False
        self.recorder_usb: dict[str, Any] = {}      # the tests' stand-ins for the camera on USB and ffmpeg
        self.preview = recorders.Preview()          # what the camera on USB sees, for the remote
        self.listeners: set[asyncio.Queue[bytes]] = set()      # remotes listening to the mic
        self.mic_rate = 16000
        # The mic heard live through the prompter's own sound out (see monitor.py)
        self.monitor = Monitor(self.listeners, lambda: self.mic_rate, self._keep_mic_open)
        # The read played back on the prompter itself (review_player.py); the live mic waits meanwhile
        self.review_player = ReviewPlayer()
        self.review_player.started = self._review_started
        self.review_player.finished = self._review_finished
        self._monitor_was_on = False
        self._review_task: asyncio.Task[None] | None = None
        self._review_loop: asyncio.AbstractEventLoop | None = None
        self.sound_out = ""                 # the output chosen: an id from monitor.outputs, "" for the Pi's own
        sound = load_config().get("sound") or {}
        if isinstance(sound, dict):
            self.sound_out = str(sound.get("out") or "")
            with contextlib.suppress(TypeError, ValueError):
                self.monitor.volume = max(10, min(400, int(sound.get("volume") or 100)))
        # The level meter in the remote: wanted while one has asked lately
        self.meter_until = 0.0
        self.meter_since = 0.0
        self._levels: list[tuple[float, float, float]] = []    # (when, peak, mean square) of each chunk lately
        self.mic_opened: dict[str, int] = {}                    # the rate the mic gave, and the one asked of it
        self._recorder_task: asyncio.Future[None] | None = None

        # Settings to apply now, picked up by the main loop:
        # "audio", "transcription", "tracking", "line_check"
        self.apply_requested: set[str] = set()
        # Set when something is asked of the main loop, which looks only now and then while nothing runs
        self.loop_wake: asyncio.Event = asyncio.Event()
        # Where the reader should be after a live script edit (raw token index)
        self.script_position_hint: int | None = None

        # Prompting state control
        self.start_prompting_requested: bool = False
        # True from the moment a read can be heard (the speech model loaded) until Stop
        self.is_listening: bool = False
        # The pages as sent: name -> (when the file was changed, its bytes, the same gzipped)
        self._pages: dict[str, tuple[int, bytes, bytes]] = {}
        self.stop_prompting_requested: bool = False
        self.is_prompting: bool = False
        # Display frozen (shared by every screen and the phone remote)
        self.is_paused: bool = False
        # When someone last used a control or editor (time.monotonic())
        self.last_activity: float = time.monotonic()

        # Merge initial settings with defaults
        self.settings = DEFAULT_CONFIG["display"].copy()
        if initial_settings:
            self.settings.update(initial_settings)

        # True when no audio stream is open, so devices can be rescanned
        # (main.py sets this)
        self.audio_idle: Callable[[], bool] = lambda: True

        # Wi-Fi settings (NetworkManager; only does anything on the Pi)
        self.wifi: WiFi = WiFi()
        self.net = NetWatch(self.broadcast)          # the Wi-Fi indicator on both screens
        self.net_task: asyncio.Task[None] | None = None

        # Restart autocue / reboot / shut down (only on the Pi)
        self.power: Power = Power(self.broadcast, notes=Path(takes_dir) / "power.json")

        # PiSugar UPS: battery level, low-battery shutdown, and its clock
        # for when there is no internet time (only on the Pi)
        self.ups: Ups = Ups(self.broadcast, shutdown=lambda why: self.power.request("shutdown", "battery", why),
                            settings=load_config().get("ups"), remember=self._ups_remember,
                            busy=lambda: bool(self.is_prompting or self.free.on))
        self.ups_task: asyncio.Task[None] | None = None
        self.sound_task: asyncio.Task[None] | None = None     # follows headsets connecting (_sound_watch)

        # The V-lock battery the box runs from (only where there is Bluetooth)
        self.battery = batteries.Battery(self.broadcast, settings=load_config().get("battery"),
                                         remember=self._battery_remember, powered=lambda: self.ups.power)
        self.battery_task: asyncio.Task[None] | None = None

        # Newer versions of the prompter and multicam (updates.py)
        self.updates = Updates(
            self.broadcast, self._at_work, port=port,
            multicam=lambda: multicam_link.version(self.multicam_url),
            multicam_port=lambda: multicam_link.port_of(self.multicam_url),
            battery=lambda: (self.ups.battery if self.ups.available else None, self.ups.power is not False))
        self.updates_task: asyncio.Task[None] | None = None

        # The Google Drive folder kept in step with (main.py sets it), and scripts just deleted, for Undo
        self.drive: DriveSync | None = None
        self.drive_task: asyncio.Task[None] | None = None
        self.deleted_scripts: dict[str, dict[str, Any]] = {}
        self.copying_out: dict[str, int] = {}       # recordings a computer is taking a file of now

        # PIN-protected entrance for the internet (Tailscale Funnel)
        self.gate: PinGate | None = make_gate(
            remote_access, Path.home() / ".autocue-session-key")
        self.app.middlewares.append(same_site_only)
        if self.gate:
            self.app.middlewares.append(self.gate.middleware)

        self._setup_routes()

    def _get_sample_scripts(self) -> dict[str, list[dict[str, Any]]]:
        """Get list of available sample scripts, grouped by source."""
        result: dict[str, list[dict[str, Any]]] = {
            "saved": [],
            "samples": [],
            "extras": []
        }

        # Scripts edited or saved here: newest first
        # (in folders one deep, by name)
        result["folders"] = []
        result["drive"] = self._drive_state()  # type: ignore[assignment]
        if self.saved_dir.exists():
            folders = sorted((d for d in self.saved_dir.iterdir() if d.is_dir() and not d.name.startswith(".")),
                             key=lambda d: d.name.lower())
            result["folders"] = [{"name": d.name} for d in folders]
            for folder in [self.saved_dir, *folders]:
                for f in sorted((f for f in folder.glob("*.md") if f.is_file()), key=lambda f: f.name.lower()):
                    result["saved"].append({
                        "name": f.stem, "filename": f.relative_to(self.saved_dir).as_posix(), "source": "saved",
                        "folder": "" if folder is self.saved_dir else folder.name, "edited": round(f.stat().st_mtime),
                        # Where it sits, for the ready screen's folders, and its name without them
                        "title": f.stem, "path": [] if folder is self.saved_dir else [folder.name]})

        # Add sample scripts
        if self.samples_dir.exists():
            for f in sorted(self.samples_dir.glob("*.md")):
                result["samples"].append({
                    "name": f.stem.replace("_", " ").title(),
                    "filename": f.name,
                    "source": "samples", "edited": round(f.stat().st_mtime),
                    "title": f.stem.replace("_", " ").title(), "path": ["Samples"],
                })

        # Add extra scripts from configured folder (including subdirectories)
        if self.scripts_folder and self.scripts_folder.exists():
            for f in sorted(self.scripts_folder.rglob("*.md")):
                rel_path = f.relative_to(self.scripts_folder)
                # Skip files inside hidden directories (starting with '.')
                if any(part.startswith(".") for part in rel_path.parent.parts):
                    continue
                # Include subdirectory names in the display name
                if rel_path.parent != Path("."):
                    dir_parts = [p.replace("_", " ").title() for p in rel_path.parent.parts]
                    dir_prefix = " / ".join(dir_parts) + " / "
                else:
                    dir_prefix = ""
                result["extras"].append({
                    "name": dir_prefix + f.stem.replace("_", " ").title(),
                    "filename": str(rel_path.as_posix()),
                    "source": "extras", "edited": round(f.stat().st_mtime),
                    # Its folders as they are named (on Google Drive, say), for the ready screen to open one by one
                    "title": f.stem.replace("_", " ").title(), "path": list(rel_path.parent.parts),
                })

        # When each was last read: the scripts being worked on can be put first
        read: dict[tuple[str, str], float] = {}
        check = getattr(self, "line_check", None)
        for r in check.recordings() if check is not None else []:
            ref = r.get("script")
            if isinstance(ref, dict):
                key = (str(ref.get("source")), str(ref.get("filename")))
                read[key] = max(read.get(key, 0), float(r.get("updated") or 0))
        for group in ("saved", "samples", "extras"):
            for item in result[group]:
                item["read"] = round(read.get((item["source"], item["filename"]), 0))
        return result

    def _load_sample_script(self, filename: str, source: str = "samples") -> str | None:
        """Load a sample script by filename from the specified source."""
        if not filename:
            return None

        # Determine which directory to load from
        if source == "saved":
            base_dir = self.saved_dir
        elif source == "extras" and self.scripts_folder:
            base_dir = self.scripts_folder
        else:
            base_dir = self.samples_dir

        # Resolve the full path and verify it stays within the base directory
        script_path: Path = (base_dir / filename).resolve()
        if not script_path.is_relative_to(base_dir.resolve()):
            return None

        if script_path.exists() and script_path.suffix == ".md":
            return script_path.read_text(encoding="utf-8")
        return None

    def _setup_routes(self) -> None:
        """Set up HTTP routes."""
        self.app.router.add_get('/', self._handle_index)
        self.app.router.add_get('/edit', self._handle_editor)
        self.app.router.add_get('/remote', self._handle_remote)
        self.app.router.add_get('/fonts/{name}', self._handle_font)
        self.app.router.add_get('/gg/{name}', self._handle_look)
        self.app.router.add_get('/wifi', self._handle_wifi_status)
        self.app.router.add_get('/net', self._handle_net)
        self.app.router.add_post('/wifi/scan', self._handle_wifi_scan)
        self.app.router.add_post('/wifi/connect', self._handle_wifi_connect)
        self.app.router.add_post('/wifi/forget', self._handle_wifi_forget)
        self.app.router.add_post('/wifi/hotspot', self._handle_wifi_hotspot)
        self.app.router.add_get('/system', self._handle_system_info)
        self.app.router.add_get('/version', self._handle_version)
        self.app.router.add_get('/updates', self._handle_updates)
        self.app.router.add_get('/updates.js', self._handle_updates_script)
        self.app.router.add_post('/updates/{what:check|install|back|seen}', self._handle_updates_do)
        self.app.router.add_post('/system/{action}', self._handle_system_action)
        self.app.router.add_get('/ups', self._handle_ups)
        self.app.router.add_get('/battery', self._handle_battery)
        self.app.router.add_post('/battery', self._handle_battery_save)
        self.app.router.add_post('/battery/forget', self._handle_battery_forget)
        self.app.router.add_get('/line-check', self._handle_line_check)
        self.app.router.add_get('/line-check/cutlist.csv', self._handle_cutlist)
        self.app.router.add_get('/line-check/subtitles.srt', self._handle_subtitles)
        self.app.router.add_get('/line-check/audio/{id}', self._handle_take_audio)
        self.app.router.add_get('/line-check/timeline', self._handle_timeline)
        self.app.router.add_get('/line-check/edit.zip', self._handle_edit_zip)
        self.app.router.add_get('/recordings', self._handle_recordings)
        self.app.router.add_get('/jobs', self._handle_jobs)
        self.app.router.add_post('/jobs', self._handle_jobs_ask)
        self.app.router.add_get('/footage', self._handle_footage)
        self.app.router.add_post('/footage', self._handle_footage_save)
        self.app.router.add_post('/footage/eject', self._handle_footage_eject)
        self.app.router.add_post('/footage/wifi', self._handle_footage_wifi)
        self.app.router.add_get('/delivery', self._handle_delivery)
        self.app.router.add_post('/delivery', self._handle_delivery_save)
        self.app.router.add_post('/delivery/client', self._handle_delivery_client)
        self.app.router.add_post('/delivery/signin', self._handle_delivery_signin)
        self.app.router.add_post('/delivery/signout', self._handle_delivery_signout)
        self.app.router.add_get('/media', self._handle_media)
        self.app.router.add_get('/handover', self._handle_handover)
        self.app.router.add_get('/remote-address', self._handle_remote_address)
        self.app.router.add_get('/remote-qr.svg', self._handle_remote_qr)
        self.app.router.add_get('/handover/settings', self._handle_handover_settings)
        self.app.router.add_post('/handover/settings', self._handle_handover_save)
        self.app.router.add_get('/handover/file', self._handle_handover_file)
        self.app.router.add_get('/storage', self._handle_storage)
        self.app.router.add_post('/storage/clear', self._handle_storage_clear)
        self.app.router.add_get('/storage/browse', self._handle_storage_browse)
        self.app.router.add_post('/storage/delete', self._handle_storage_delete)
        self.app.router.add_post('/media', self._handle_media_save)
        self.app.router.add_get('/scripts/download', self._handle_script_download)
        self.app.router.add_get('/recorder', self._handle_recorder)
        self.app.router.add_get('/multicam', self._handle_multicam)
        self.app.router.add_post('/multicam', self._handle_multicam_save)
        self.app.router.add_get('/review/cameras', self._handle_review_cameras)
        self.app.router.add_get('/clips/{name}', self._handle_clip)
        self.app.router.add_get('/preview.jpg', self._handle_preview)
        self.app.router.add_get('/listen.wav', self._handle_listen)
        self.app.router.add_get('/level', self._handle_level)
        self.app.router.add_post('/recorder', self._handle_recorder_save)
        self.app.router.add_get('/devices', self._handle_devices)
        self.app.router.add_post('/devices/scan', self._handle_devices_scan)
        self.app.router.add_post('/devices/auto', self._handle_devices_auto)
        self.app.router.add_get('/sound', self._handle_sound)
        self.app.router.add_post('/sound', self._handle_sound_save)
        self.app.router.add_get('/listen.pcm', self._handle_listen_pcm)
        self.app.router.add_post('/devices/pair', self._handle_devices_do)
        self.app.router.add_post('/devices/connect', self._handle_devices_do)
        self.app.router.add_post('/devices/forget', self._handle_devices_do)
        self.app.router.add_get('/cleaning', self._handle_cleaning)
        self.app.router.add_post('/cleaning', self._handle_cleaning_save)
        self.app.router.add_get('/enhance/check', self._handle_enhance_check)
        self.app.router.add_get('/soundcheck', self._handle_soundcheck)
        self.app.router.add_get('/profiles', self._handle_profiles)
        self.app.router.add_get('/clean-check', self._handle_clean_check)
        self.app.router.add_post('/clean-check/{what}', self._handle_clean_check_do)
        self.app.router.add_get('/clean-check/audio/{kind}', self._handle_clean_check_audio)
        self.app.router.add_post('/profiles', self._handle_profiles_do)
        self.app.router.add_post('/soundcheck/{what}', self._handle_soundcheck_do)
        self.app.router.add_get('/soundcheck/audio/{kind}', self._handle_soundcheck_audio)
        self.app.router.add_post('/enhance/key', self._handle_enhance_key)
        self.app.router.add_delete('/enhance/key', self._handle_enhance_key)
        self.app.router.add_get('/mode', self._handle_mode)
        self.app.router.add_post('/mode', self._handle_mode_save)
        self.app.router.add_post('/recorder/scan', self._handle_recorder_scan)
        self.app.router.add_post('/recorder/pair', self._handle_recorder_pair)
        self.app.router.add_post('/recorder/forget', self._handle_recorder_forget)
        self.app.router.add_get('/online', self._handle_online)
        self.app.router.add_post('/online', self._handle_online_save)
        self.app.router.add_post('/online/key', self._handle_online_key)
        self.app.router.add_delete('/online/key', self._handle_online_key)
        self.app.router.add_post('/line-check', self._handle_line_check_save)
        self.app.router.add_post('/line-check/key', self._handle_line_check_key)
        self.app.router.add_post('/line-check/tidy', self._handle_tidy)
        self.app.router.add_delete('/line-check/key', self._handle_line_check_key)
        self.app.router.add_get('/ws', self._handle_websocket)
        self.app.router.add_post('/script', self._handle_script_upload)
        self.app.router.add_post('/settings', self._handle_settings)
        self.app.router.add_get('/settings', self._handle_get_settings)
        self.app.router.add_post('/save-config', self._handle_save_config)
        self.app.router.add_get(
            '/audio-devices', self._handle_get_audio_devices)

    async def _handle_index(self, request: web.Request) -> web.Response:
        """Serve the main HTML page."""
        return self._page(request, "index.html")

    async def _handle_font(self, request: web.Request) -> web.StreamResponse:
        """One of the reading fonts kept in static/fonts, and nothing else from there."""
        name = request.match_info["name"]
        path = Path(__file__).parent / "static" / "fonts" / name
        if not FONT_NAME.fullmatch(name) or not path.is_file():
            raise web.HTTPNotFound()
        # A font never changes under its name: the browser may keep it
        return web.FileResponse(path, headers={
            "Content-Type": "font/woff2", "Cache-Control": "public, max-age=604800"})

    async def _handle_look(self, request: web.Request) -> web.StreamResponse:
        """The shared GorillaGear theme's stylesheet, fonts and wordmark (static/gg), and nothing else from there."""
        name = request.match_info["name"]
        path = Path(__file__).parent / "static" / "gg" / name
        kind = LOOK_TYPES.get(name.rpartition(".")[2])
        if not LOOK_NAME.fullmatch(name) or not kind or not path.is_file():
            raise web.HTTPNotFound()
        # A font never changes under its name; the stylesheet does with a new version of the theme
        keep = "public, max-age=604800" if kind == "font/woff2" else "no-cache"
        return web.FileResponse(path, headers={"Content-Type": kind, "Cache-Control": keep})

    def _page(self, request: web.Request | None, name: str) -> web.Response:
        """
        One of the two big pages, gzipped for a browser that takes it: about
        a quarter of the size, which a phone on the hotspot feels. Squeezed
        once and kept until the file changes.
        """
        path = Path(__file__).parent / "static" / name
        changed = path.stat().st_mtime_ns
        kept = self._pages.get(name)
        if kept is None or kept[0] != changed:
            raw = path.read_bytes()
            kept = (changed, raw, gzip.compress(raw, 6))
            self._pages[name] = kept
        headers = {"Vary": "Accept-Encoding"}
        body = kept[1]
        if request is not None and "gzip" in request.headers.get("Accept-Encoding", "").lower():
            headers["Content-Encoding"] = "gzip"
            body = kept[2]
        return web.Response(body=body, content_type="text/html", charset="utf-8", headers=headers)

    # ------------------------------------------------------------------- wifi

    async def _handle_wifi_status(self, request: web.Request) -> web.Response:
        return web.json_response(await self.wifi.status())

    async def _handle_net(self, request: web.Request) -> web.Response:
        """The Wi-Fi indicator's last reading (read now if there is none yet)."""
        state = self.net.last if self.net_task else await self.net.read()
        return web.json_response(state)

    async def _handle_wifi_scan(self, request: web.Request) -> web.Response:
        return web.json_response({"networks": await self.wifi.scan()})

    async def _wifi_body(self, request: web.Request) -> dict[str, Any]:
        try:
            data = await request.json()
        except ValueError:
            data = {}
        return data if isinstance(data, dict) else {}

    async def _handle_wifi_connect(self, request: web.Request) -> web.Response:
        data = await self._wifi_body(request)
        try:
            self.wifi.connect(str(data.get("ssid", "")), str(data.get("password", "")),
                              bool(data.get("hidden", False)))
        except WiFiError as e:
            return web.json_response({"error": str(e)}, status=400)
        return web.json_response({"started": True})

    async def _handle_wifi_forget(self, request: web.Request) -> web.Response:
        data = await self._wifi_body(request)
        try:
            await self.wifi.forget(str(data.get("name", "")))
        except WiFiError as e:
            return web.json_response({"error": str(e)}, status=400)
        return web.json_response(await self.wifi.status())

    async def _handle_wifi_hotspot(self, request: web.Request) -> web.Response:
        data = await self._wifi_body(request)
        try:
            await self.wifi.hotspot(bool(data.get("on", False)))
        except WiFiError as e:
            return web.json_response({"error": str(e)}, status=400)
        return web.json_response({"ok": True})

    # ----------------------------------------------------------------- system

    async def _handle_system_info(self, request: web.Request) -> web.Response:
        return web.json_response({"available": self.power.available, "last_off": self.power.last_off, "version": __version__})

    def _at_work(self) -> str:
        """What the prompter is in the middle of, for an update to wait for; nothing if it is free."""
        recorder = self.recorder.state()
        if self.is_prompting:
            return "A script is being read"
        if self.free.on:
            return "A freestyle is being recorded"
        if recorder.get("rolling") or recorder.get("recording"):
            return "A camera is recording"
        if self.sound_check.busy():
            return "A sound check is running"
        if any(c["state"] == "copying" for c in self.footage.cards.values()) or (self.footage.inbox and self.footage.inbox.running
                and any(tray.arriving() for _i, _a, tray in self.footage.inbox.trays())):
            return "Clips are being copied from a camera"
        if any(self.pipeline.at_work(stamp) for stamp in self.pipeline.jobs):
            return "A recording is being worked on or uploaded"
        if any(self.copying_out.values()):
            return "A computer is copying a recording"
        return ""

    def _from_home(self, request: web.Request) -> bool:
        return not (self.gate and self.gate.is_public(request)) and at_home(request.remote or "", request.headers)

    async def _handle_updates(self, request: web.Request) -> web.Response:
        return web.json_response({**self.updates.state(), "here": self._from_home(request)}, headers={"Cache-Control": "no-store"})

    async def _handle_updates_script(self, request: web.Request) -> web.StreamResponse:
        return web.FileResponse(Path(__file__).parent / "static" / "updates.js", headers={"Cache-Control": "no-cache"})

    async def _handle_updates_do(self, request: web.Request) -> web.Response:
        """Check, install or switch back: only from the prompter or its own network, whatever the page thinks."""
        if not self._from_home(request):
            return web.json_response({"error": "Updates can only be started on the prompter's own network"}, status=403)
        what = request.match_info["what"]
        try:
            if what == "check":
                await self.updates.check()
            elif what == "seen":
                await self.updates.seen()
            elif what == "back":
                await self.updates.switch_back()
            else:
                try:
                    number = (await request.json())["number"]
                except (ValueError, KeyError, TypeError):
                    return web.json_response({"error": "Which update?"}, status=400)
                await self.updates.install(number)
        except ReleaseError as e:
            return web.json_response({"error": str(e)}, status=409)
        return web.json_response({**self.updates.state(), "here": True})

    async def _handle_version(self, request: web.Request) -> web.Response:
        """Which version is running: what an update waits to hear (the launcher asks this)."""
        return web.json_response({"app": "piprompter", "version": __version__})

    async def _handle_ups(self, request: web.Request) -> web.Response:
        return web.json_response(self.ups.state())

    # ------------------------------------------------------- the V-lock battery

    def _ups_remember(self, per_hour: float) -> None:
        config = load_config()
        config["ups"] = {**(config.get("ups") or {}), "usual_per_hour": per_hour}
        if not save_config(config):
            print("[UPS] Couldn't save how fast the battery falls")

    def _battery_remember(self, settings: dict[str, Any]) -> None:
        config = load_config()
        config["battery"] = settings
        if not save_config(config):
            print("[BATTERY] Couldn't save the battery settings")

    async def _handle_battery(self, request: web.Request) -> web.Response:
        return web.json_response(self.battery.state())

    async def _handle_battery_save(self, request: web.Request) -> web.Response:
        try:
            change = await request.json()
        except ValueError:
            change = None
        if not isinstance(change, dict):
            return web.json_response({"error": "Send the settings as an object"}, status=400)
        state = await self.battery.configure(change)
        self._battery_start()
        return web.json_response(state)

    async def _handle_battery_forget(self, request: web.Request) -> web.Response:
        return web.json_response(await self.battery.forget())

    def _battery_start(self) -> None:
        if self.battery_task is None and batteries.radio_present():
            self.battery.active = True
            self.battery_task = asyncio.create_task(self.battery.run())

    async def _handle_system_action(self, request: web.Request) -> web.Response:
        try:
            message = self.power.request(request.match_info["action"], request.query.get("by", "")[:20])
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=400)
        return web.json_response({"ok": True, "message": message})

    async def _handle_line_check(self, request: web.Request) -> web.Response:
        return web.json_response(self.line_check.state())

    async def _handle_cutlist(self, request: web.Request) -> web.Response:
        """The cut list of this session (or the last one) as a CSV download."""
        import csv
        import io
        if not self.line_check.results:
            return web.Response(status=404, text="No lines have been read yet")
        out = io.StringIO()
        csv.writer(out).writerows(self.line_check.cutlist_rows())
        name = self.line_check.cutlist.name if self.line_check.cutlist else "cutlist.csv"
        return web.Response(
            body=("\ufeff" + out.getvalue()).encode("utf-8"),
            content_type="text/csv", charset="utf-8",
            headers={"Content-Disposition": f'attachment; filename="{name}"'})

    async def _handle_subtitles(self, request: web.Request) -> web.Response:
        """Subtitles (SRT) for the takes in the cut list, cut back to back."""
        text = self.line_check.subtitles()
        if not text:
            return web.Response(status=404, text="No words have been noted for these takes yet")
        cutlist = self.line_check.cutlist
        name = "subtitles.srt"
        if cutlist:
            name = cutlist.name.replace("cutlist_", "subtitles_").replace(".csv", ".srt")
        return web.Response(
            body=text.encode("utf-8"), content_type="application/x-subrip", charset="utf-8",
            headers={"Content-Disposition": f'attachment; filename="{name}"'})

    async def _handle_edit_zip(self, request: web.Request) -> web.Response:
        """
        The edit, ready for Premiere or Resolve: the XML sequence, the takes'
        sound files it points at, the subtitles and the cut list, zipped.
        """
        target = await self._edit_bundle()
        if target is None:
            return web.Response(status=404, text="No takes with sound to make an edit from yet")
        return web.FileResponse(target, headers={
            "Content-Type": "application/zip", "Cache-Control": "no-store",
            "Content-Disposition": f'attachment; filename="{target.name}"'})

    async def _edit_bundle(self) -> Path | None:
        """The open recording's edit as a zip on the disk (None if it has no takes with sound)."""
        import asyncio
        import csv
        import io
        import zipfile
        check = self.line_check
        files = check.edit_files()
        if not files:
            return None
        name = check.cutlist.stem.replace("cutlist_", "autocue_") if check.cutlist else "autocue"
        table = io.StringIO()
        csv.writer(table).writerows(check.cutlist_rows())
        texts = {f"{name}.xml": check.edit_xml(), f"{name}.srt": check.edit_subtitles(),
                 f"{name}.csv": "\ufeff" + table.getvalue()}
        cut = check.edit_pieces()
        check._save()                               # the session file in the zip is as things stand now
        await check.settled()
        target = check.out_dir / f"{name}.zip"      # on disk: a long read is too big to hold in memory

        def build() -> None:
            with zipfile.ZipFile(target, "w", zipfile.ZIP_STORED) as bundle:
                for filename, text in texts.items():
                    bundle.writestr(filename, text)
                for path in files:
                    bundle.write(path, path.name)
                    # Each run's clean and enhanced versions beside it, as far as "Versions to send" takes them
                    for other in self._versions_of(path):
                        bundle.write(other, other.name)
                # The session itself (cameras, their start and stop times) and
                # every take: what a sync with the cameras' clips goes by
                bundle.writestr(f"edit_{check.stamp}.json", json.dumps({"fps": check.fps, "pieces": cut,
                                                                        "versions": self._versions_for(check.stamp)}))
                for path in (check.out_dir / f"session_{check.stamp}.json", check.file):
                    if path is not None and path.is_file():
                        bundle.write(path, path.name)
                room = check.audio_dir / "roomtone.wav" if check.audio_dir is not None else None
                if room is not None and room.is_file():
                    bundle.write(room, room.name)
        await asyncio.to_thread(build)
        return target

    def _versions_of(self, run: Path) -> list[Path]:
        """A run's clean and enhanced files that go in the edit (none for a take's own file, or with Raw only)."""
        from .cleaning import clean_path
        from .enhance import enhanced_path
        if not run.name.startswith("run_") or self._versions_for(self.line_check.stamp) == "raw":
            return []
        return [p for p in (clean_path(run), enhanced_path(run)) if p.is_file()]

    async def _conform_work(self, job: dict[str, Any], queue: Pipeline) -> str:
        """
        The edit stage: the recording's footage synced with its takes by
        sound, and a session folder made (sessions/<date time script>/)
        with the XMLs, subtitles, the mic's runs and a report, as the PC's
        Autocue Edit makes it.
        """
        import re

        from .conform import apart, cameras, cards, cli, media
        from .pipeline import Skip
        check, stamp = self.line_check, job["stamp"]
        if self.sound_only(stamp):
            return await self._voiceover_work(job, queue)
        footage = self.footage.target(stamp)
        filed = [f.path for f in await asyncio.to_thread(cameras.layout, footage) if not f.proxy]
        if not any(p.suffix.lower() in media.VIDEO for p in filed):
            raise Skip(cards.raw_said(filed) or "No footage to sync yet")
        if stamp != check.stamp or not check.results:
            raise RuntimeError("Open this recording (Scripts, Recordings), then press Make edit")
        queue.report(job, "conform", 0.1, "Gathering the takes")
        bundle = await self._edit_bundle()
        if bundle is None:
            raise Skip("No takes with sound")
        queue.report(job, "conform", 0.3, "Syncing the clips with the takes")
        said: list[str] = []
        which: dict[str, str] = {}

        try:
            # A project template folder put beside the takes is what each session folder starts as
            template = Path(self.takes_dir).parent / "template"
            # Each camera gets its own track
            specs, models = await asyncio.to_thread(cli.by_camera, footage)
            which.update(models)
            # In a process of its own: on a thread here it held the prompter up for seconds at a time
            root = await apart.make(bundle, edits=Path(self.media_dir) / "sessions", cameras=specs,
                                    template=template if template.is_dir() else None,
                                    say=lambda line: said.append(str(line)))
        finally:
            bundle.unlink(missing_ok=True)
        cams = ("\nTHE CAMERAS\n\n" + "".join(f"Camera {letter} is the {model}.\n" for letter, model in sorted(which.items())) +
                "In the Synced timeline each has its own video track (A on V1) and its own pair of audio tracks.\n"
                "The Cutdown (in the one-import Premiere file) is cut from that Synced timeline as a nested clip:\n"
                "each take is one clip on one track with both angles inside it, and the prompter mic's sound\n"
                "under it. To cut between the angles, select its clips and choose Multi-Camera, Enable.\n") if which else ""
        (root / "READ ME FIRST.txt").write_text(READ_ME + cams, encoding="utf-8")
        report = " ".join(said)
        # Each camera found its own share of the takes: the most any one found is how many were found
        each: dict[str, int] = {}
        for camera, n in re.findall(r"Camera (\S+), [^:]*: \d+ takes?, (\d+) takes? found by sound", report):
            each[camera] = each.get(camera, 0) + int(n)
        found = max(each.values(), default=0)
        takes = re.search(r": (\d+) takes?, ", report)
        clips = len(re.findall(r"takes? found by sound", report))
        job.setdefault("facts", {})["session"] = str(root)
        return (f"{found} of {takes.group(1) if takes else '?'} takes found by sound in "
                f"{clips} clip{'' if clips == 1 else 's'}" + (f" from {len(each)} cameras" if len(each) > 1 else "") +
                (f". {raw}" if (raw := cards.raw_said(filed)) else ""))

    async def _voiceover_work(self, job: dict[str, Any], queue: Pipeline) -> str:
        """
        The edit stage in audio mode: no footage to sync, so the session
        folder is made here, for a sound editor (voiceover.make): the raw
        and clean runs, the Audition XML, the finished voiceover.
        """
        import csv
        import io

        from . import voiceover
        from .conform.cli import title
        from .pipeline import Skip
        check, stamp = self.line_check, job["stamp"]
        if stamp != check.stamp or not check.results:
            raise RuntimeError("Open this recording (Library, Recordings), then press Make")
        queue.report(job, "conform", 0.1, "Gathering the takes")
        cuts, runs, missing = check.voiceover_plan()
        if not cuts:
            raise Skip("No takes with sound")
        name = title({"name": job.get("name") or check.script_name or ""}, Path(".")) or "Voiceover"
        when = re.match(r"(\d{4}-\d\d-\d\d)_(\d\d)-(\d\d)", stamp)
        root = Path(self.media_dir) / "sessions" / (f"{when.group(1)} {when.group(2)}{when.group(3)} {name}" if when else f"{stamp} {name}")
        table = io.StringIO()
        csv.writer(table).writerows(check.cutlist_rows())
        texts = {f"{name}.srt": check.edit_subtitles(), f"{name} - cut list.csv": "\ufeff" + table.getvalue()}
        check._save()
        await check.settled()
        session_files = [p for p in (check.out_dir / f"session_{stamp}.json", check.file) if p is not None]
        queue.report(job, "conform", 0.3, "Cutting the voiceover")
        room = check.audio_dir / "roomtone.wav" if check.audio_dir is not None else None
        made = await asyncio.to_thread(voiceover.make, root, name, check.fps, cuts, runs, texts, session_files,
                                       lambda line: None, self._versions_for(stamp),
                                       room if room is not None and room.is_file() else None)
        job.setdefault("facts", {})["session"] = str(root)
        told = f"{made['pieces']} lines, {made['seconds'] / 60:.1f} min"
        if made.get("enhanced"):
            told += f", {made['enhanced']} enhanced"
        if made["unclean"] and "clean" in made.get("versions", ["clean"]):
            told += f", {made['unclean']} run{'' if made['unclean'] == 1 else 's'} not cleaned"
        if missing:
            told += f", {missing} piece{'' if missing == 1 else 's'} with no recording left out"
        return told

    def _remote_url(self, request: web.Request) -> str:
        """Where a phone on the same network finds the remote: this machine's own address there."""
        address = ""
        with contextlib.suppress(OSError), socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))        # nothing is sent: it only says which address would be used
            address = s.getsockname()[0]
        if not address or address.startswith("127."):
            # No way out to ask about, as on the prompter's own hotspot: the address it has all the same
            address = next(iter(addresses()), "")
        if not address:
            return ""
        # Asked through the internet entrance, the port in the request is that one's
        public = self.gate is not None and self.gate.is_public(request)
        return f"http://{address}:{self.port if public else request.url.port or self.port}/remote"

    async def _handle_review_cameras(self, _request: web.Request) -> web.Response:
        """
        The pictures multicam kept of the open recording's takes (HANDOVER-multicam-reply-4.md):
        its takes that overlap ours, each with its cameras. The page shows them from multicam itself.
        """
        if not self.review_pictures:                # switched off: multicam is not asked at all
            return web.json_response({"off": True, "url": self.multicam_url, "port": multicam_link.port_of(self.multicam_url),
                                      "up": False, "api": 0, "takes": [], "problem": ""},
                                     headers={"Cache-Control": "no-store"})
        check = self.line_check
        spans = []
        for r in check.results:
            began = check.file_wall(r)
            if began is not None:
                spans.append((began, float(r.get("at") or began)))
        if not spans:
            return web.json_response({"url": self.multicam_url, "port": multicam_link.port_of(self.multicam_url),
                                      "up": False, "api": 0, "takes": [], "problem": "Nothing read yet"},
                                     headers={"Cache-Control": "no-store"})
        lo, hi = min(s[0] for s in spans), max(s[1] for s in spans)
        got = await multicam_link.take_pictures(self.multicam_url, lo * 1000 - 5000, hi * 1000 + 5000)
        return web.json_response(got, headers={"Cache-Control": "no-store"})

    async def _handle_multicam(self, _request: web.Request) -> web.Response:
        """Whether the multicam engine is running, on which port, and its cameras."""
        return web.json_response(await multicam_link.status(self.multicam_url), headers={"Cache-Control": "no-store"})

    async def _handle_multicam_save(self, request: web.Request) -> web.Response:
        """The prompter's own settings about multicam: {review_pictures: true or false}."""
        data = await self._recorder_body(request)
        if data is None or not isinstance(data.get("review_pictures"), bool):
            return web.json_response({"error": "Bad request"}, status=400)
        self.review_pictures = data["review_pictures"]
        config = load_config()
        config["multicam"] = {**(config.get("multicam") or {}), "review_pictures": self.review_pictures}
        save_config(config)
        await self._recorder_changed()
        return web.json_response(self._recorder_state())

    async def _handle_remote_address(self, request: web.Request) -> web.Response:
        """Where the remote is on the prompter's own network, and that Wi-Fi's name if it is on one."""
        network = ""
        with contextlib.suppress(Exception):            # no Wi-Fi to ask about: the address will do
            network = await self.wifi.name()
        return web.json_response({"url": await asyncio.to_thread(self._remote_url, request), "network": network},
                                 headers={"Cache-Control": "no-store"})

    async def _handle_remote_qr(self, request: web.Request) -> web.Response:
        """The remote's address as a code to scan, for the prompter's ready screen (needs qrencode, as the Pi has)."""
        url, tool = self._remote_url(request), shutil.which("qrencode")
        if not url or not tool:
            return web.Response(status=404)
        to = request.query.get("to", "")
        if to:      # a setting to open at, by its name in the remote
            if not re.fullmatch(r"[a-z0-9-]{1,40}", to):
                return web.Response(status=400)
            url += "#set=" + to
        process = await asyncio.create_subprocess_exec(
            tool, "-t", "SVG", "-m", "2", "-o", "-", url,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        out, _ = await process.communicate()
        if process.returncode or not out:
            return web.Response(status=404)
        return web.Response(body=out, content_type="image/svg+xml", headers={"Cache-Control": "no-store"})

    async def _on_here_message(self, ws: Any, data: dict[str, Any]) -> None:
        """A remote is open and in view (it says so every few seconds): uploads go easy on the Wi-Fi meanwhile."""
        self.remote_seen = time.monotonic()

    async def _handle_recordings(self, request: web.Request) -> web.Response:
        """Every recording kept on the prompter, the latest first."""
        return web.json_response({"recordings": self._recordings()},
                                 headers={"Cache-Control": "no-store"})

    def _recordings(self) -> list[dict[str, Any]]:
        """Each recording, with where else it is by now: uploaded to the Drive, fetched by a computer."""
        found = self.line_check.recordings()
        for r in found:
            job = self.pipeline.jobs.get(r["stamp"]) or {}
            r["drive"] = (job.get("stages") or {}).get("deliver", {}).get("state") == "done"
            r["link"] = job.get("link") or ""
            # On a computer once it has fetched every file of it; until then, partly
            taken = (job.get("facts") or {}).get("computers") or {}
            whole = {n: t for n, t in taken.items() if t.get("of") and t.get("files", 0) >= t["of"]}
            part = {n: t for n, t in taken.items() if n not in whole}
            r["computer"] = max(whole, key=lambda name: whole[name].get("at", 0)) if whole else ""
            r["fetching"] = max(part, key=lambda name: part[name].get("at", 0)) if part and not whole else ""
        return found

    # ------------------------------------------- jobs, and where things are kept

    def _jobs_state(self) -> dict[str, Any]:
        self.pipeline.sync(self.line_check.recordings())
        return self.pipeline.state()

    async def _jobs_changed(self, _state: dict[str, Any] | None = None) -> None:
        await self.broadcast({"type": "jobs", **self._jobs_state()})

    async def _handle_jobs(self, request: web.Request) -> web.Response:
        """What has been done with each recording since it was shot."""
        return web.json_response(self._jobs_state(), headers={"Cache-Control": "no-store"})

    async def _handle_jobs_ask(self, request: web.Request) -> web.Response:
        """Queue a stage of a recording's job: {stamp, stage}."""
        try:
            data = await request.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            return web.json_response({"error": "Bad request"}, status=400)
        self.pipeline.sync(self.line_check.recordings())
        problem = self.pipeline.ask(str(data.get("stamp") or ""), str(data.get("stage") or ""))
        if problem:
            return web.json_response({"error": problem}, status=409)
        await self._jobs_changed()
        return web.json_response(self.pipeline.state())

    async def _footage_changed(self) -> None:
        await self.broadcast({"type": "footage", **self.footage.state()})
        await self._jobs_changed()

    async def _handle_footage(self, request: web.Request) -> web.Response:
        return web.json_response(self.footage.state(), headers={"Cache-Control": "no-store"})

    async def _handle_footage_save(self, request: web.Request) -> web.Response:
        try:
            data = await request.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            return web.json_response({"error": "Bad request"}, status=400)
        config = load_config()
        current = {**(config.get("footage") or {}),
                   **{k: bool(v) for k, v in data.items() if k in ("card", "auto", "proxies", "edit", "ftp")}}
        config["footage"] = current
        if not save_config(config):
            return web.json_response({"error": "Couldn't save the settings"}, status=500)
        self.footage.configure(current)
        await self._footage_changed()
        return web.json_response(self.footage.state())

    async def _handle_footage_wifi(self, request: web.Request) -> web.Response:
        """
        The Wi-Fi inbox. {"do": "password"} makes a new password (with "id", for that camera's login), {"do": "clear"}
        removes what is not filed, {"do": "add", "name", "multicam"} gives a camera a login of its own,
        {"do": "change", "id", ...} renames or links it and {"do": "remove", "id"} takes the login away.
        """
        try:
            data = await request.json()
        except ValueError:
            data = None
        inbox = self.footage.inbox
        if not isinstance(data, dict) or inbox is None:
            return web.json_response({"error": "Bad request"}, status=400)
        ident = str(data.get("id") or "")
        if data.get("do") in ("add", "change", "remove") or (data.get("do") == "password" and ident):
            try:
                if data["do"] == "add":
                    inbox.add(str(data.get("name") or ""), str(data.get("multicam") or ""))
                elif ident not in inbox.accounts():
                    raise ValueError("There is no such camera")
                elif data["do"] == "change":
                    inbox.change(ident, *(None if data.get(k) is None else str(data[k]) for k in ("name", "multicam")))
                elif data["do"] == "remove":
                    inbox.remove(ident)
                else:
                    inbox.new_password(ident)
            except ValueError as e:
                return web.json_response({"error": str(e)}, status=409)
        elif data.get("do") == "password":
            inbox.new_password()
        elif data.get("do") == "clear":
            if self.is_prompting or any(c["state"] == "copying" for c in self.footage.cards.values()):
                return web.json_response({"error": "Not while clips are being filed or the prompter is running"}, status=409)
            await asyncio.get_event_loop().run_in_executor(None, inbox.clear_all)
        else:
            return web.json_response({"error": "Bad request"}, status=400)
        await self.footage.scan()
        await self._footage_changed()
        return web.json_response(self.footage.state())

    async def _handle_footage_eject(self, request: web.Request) -> web.Response:
        try:
            data = await request.json()
        except ValueError:
            data = {}
        problem = await self.footage.eject(str((data or {}).get("dev") or ""))
        if problem:
            return web.json_response({"error": problem}, status=409)
        return web.json_response(self.footage.state())

    async def _delivery_changed(self) -> None:
        await self.broadcast({"type": "delivery", **self.delivery.state()})
        await self._jobs_changed()

    async def _handle_delivery(self, request: web.Request) -> web.Response:
        return web.json_response(self.delivery.state(), headers={"Cache-Control": "no-store"})

    async def _delivery_body(self, request: web.Request) -> dict[str, Any] | None:
        try:
            data = await request.json()
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    async def _handle_delivery_save(self, request: web.Request) -> web.Response:
        data = await self._delivery_body(request)
        if data is None:
            return web.json_response({"error": "Bad request"}, status=400)
        config = load_config()
        current = {**(config.get("delivery") or {}),
                   **{k: v for k, v in data.items() if k in ("destination", "folder", "by_script", "auto", "clips",
                                                               "proxies", "limit", "emails", "role", "versions")}}
        self.delivery.configure(current)
        config["delivery"] = dict(self.delivery.settings)
        if not save_config(config):
            return web.json_response({"error": "Couldn't save the settings"}, status=500)
        await self._delivery_changed()
        return web.json_response(self.delivery.state())

    async def _handle_delivery_client(self, request: web.Request) -> web.Response:
        """Save the Google client to sign in as. It is never sent back."""
        data = await self._delivery_body(request)
        if data is None:
            return web.json_response({"error": "Bad request"}, status=400)
        try:
            self.delivery.save_client(str(data.get("id") or ""), str(data.get("secret") or ""))
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=400)
        except OSError:
            return web.json_response({"error": "Couldn't save it"}, status=500)
        await self._delivery_changed()
        return web.json_response(self.delivery.state())

    async def _handle_delivery_signin(self, request: web.Request) -> web.Response:
        problem = await self.delivery.begin_signin()
        if problem:
            return web.json_response({"error": problem}, status=409)
        await self._delivery_changed()
        return web.json_response(self.delivery.state())

    async def _handle_delivery_signout(self, request: web.Request) -> web.Response:
        self.delivery.sign_out()
        await self._delivery_changed()
        return web.json_response(self.delivery.state())

    def _media_state(self) -> dict[str, Any]:
        wanted = str((load_config().get("media") or {}).get("folder") or "")
        active = str(Path(self.media_dir).resolve())
        free, total = storage.space(active)
        return {"folder": active, "wanted": wanted, "problem": self.media_problem,
                "onCard": Path(self.media_dir) == Path(self.takes_dir),
                # Chosen but not in use yet: it takes a restart
                "pending": (str(Path(wanted).resolve()) if wanted else str(Path(self.takes_dir).resolve())) != active
                           and not self.media_problem,
                "free": free, "total": total, "low": total > 0 and free < storage.LOW,
                "drives": storage.drives()}

    async def _handle_media(self, request: web.Request) -> web.Response:
        return web.json_response(self._media_state(), headers={"Cache-Control": "no-store"})

    async def _handle_media_save(self, request: web.Request) -> web.Response:
        """Choose where recordings are kept from the next restart: {path} is a plugged-in drive, or "" for the card."""
        try:
            data = await request.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            return web.json_response({"error": "Bad request"}, status=400)
        path = str(data.get("path") or "")
        folder = None
        if path:
            drive = next((d for d in storage.drives() if d["path"] == path), None)
            if drive is None:
                return web.json_response({"error": "That drive is not plugged in"}, status=404)
            if not drive["writable"]:
                return web.json_response({"error": "The prompter can't write to that drive"}, status=409)
            folder = str(Path(path) / storage.FOLDER)
        config = load_config()
        config["media"] = {**(config.get("media") or {}), "folder": folder}
        if not save_config(config):
            return web.json_response({"error": "Couldn't save the settings"}, status=500)
        return web.json_response(self._media_state())

    # ---------------------------------------------- what is kept, and clearing it

    def _places(self) -> list[dict[str, Any]]:
        """Where recordings are or could be kept: the Pi's own card, and each drive plugged in."""
        card, active = str(Path(self.takes_dir).resolve()), str(Path(self.media_dir).resolve())
        free, total = storage.space(card)
        places = [{"path": card, "name": "The Pi's own card", "kind": "card", "folder": card,
                   "free": free, "total": total, "active": active == card}]
        for drive in storage.drives():
            folder = str(Path(drive["path"]) / storage.FOLDER)
            places.append({"path": drive["path"], "name": drive["name"], "kind": "drive", "folder": folder,
                           "free": drive["free"], "total": drive["total"], "active": active == str(Path(folder).resolve()),
                           "writable": drive["writable"]})
        return places

    def _storage_state(self) -> dict[str, Any]:
        jobs = self.pipeline.jobs
        places = self._places()
        for place in places:
            recordings = storage.kept(place["folder"])
            for r in recordings:
                job = jobs.get(r["stamp"]) if place["active"] else None
                r["sent"] = bool(job and job["stages"]["deliver"]["state"] == "done")
                r["open"] = bool(place["active"] and self.line_check.results and r["stamp"] == self.line_check.stamp)
            place["recordings"] = recordings
            place["kept"] = sum(r["total"] for r in recordings)
        return {"places": places, "prompting": bool(self.is_prompting)}

    async def _handle_storage(self, request: web.Request) -> web.Response:
        """Every place recordings are kept, what is in each and the room it takes."""
        state = await asyncio.get_event_loop().run_in_executor(None, self._storage_state)
        return web.json_response(state, headers={"Cache-Control": "no-store"})

    async def _storage_body(self, request: web.Request) -> dict[str, Any] | None:
        try:
            data = await request.json()
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    async def _handle_storage_clear(self, request: web.Request) -> web.Response:
        """Clear a recording's kept sound, copied footage or edit folder, or all of it: {place, stamp, part}."""
        data = await self._storage_body(request)
        if data is None:
            return web.json_response({"error": "Bad request"}, status=400)
        if self.is_prompting:
            return web.json_response({"error": "Stop the prompter first"}, status=409)
        place = next((p for p in self._places() if p["path"] == data.get("place")), None)
        stamp, part = str(data.get("stamp") or ""), str(data.get("part") or "")
        if place is None:
            return web.json_response({"error": "That drive is not plugged in"}, status=404)
        if place["active"] and stamp in self.pipeline.unfinished():
            return web.json_response({"error": "That recording still has work queued: wait for it, then clear"}, status=409)
        try:
            if place["active"] and part == "all":
                self.line_check.delete_recording(stamp)        # closes it if it is open, and its clips go too
            freed = await asyncio.get_event_loop().run_in_executor(None, storage.clear, place["folder"], stamp, part)
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=404)
        if place["active"]:
            await self.broadcast({"type": "line_check_state", **self.line_check.state()})
            await self._jobs_changed()
        state = await asyncio.get_event_loop().run_in_executor(None, self._storage_state)
        return web.json_response({**state, "freed": freed})

    def _browse_roots(self) -> list[str]:
        return [p["path"] for p in self._places()]

    def _handover_folders(self, stamp: str) -> tuple[Path, Path] | None:
        """A recording's session folder and footage, once its edit is made (and not being made again)."""
        job = self.pipeline.jobs.get(stamp)
        if job is None or job["stages"]["conform"]["state"] != "done" or job["stages"]["ingest"]["state"] == "running":
            return None
        session = Path(str(job.get("facts", {}).get("session") or ""))
        if not job.get("facts", {}).get("session") or not session.is_dir():
            return None
        return session, Path(self.media_dir) / f"footage_{stamp}"

    @property
    def handover_settings(self) -> dict[str, Any]:
        if getattr(self, "_handover", None) is None:
            self._handover = handover.settings(load_config().get("handover"))
        return self._handover

    def _computer(self, request: web.Request) -> dict[str, Any] | None:
        """Note the computer that is asking (by the name it gives), and when."""
        name = str(request.query.get("name") or "").strip()[:80]
        if not name:
            return None
        computers = self.__dict__.setdefault("computers", {})
        seen = computers.setdefault(name, {"name": name, "fetched": {}, "busy": 0.0})
        seen.update(seen=time.time(), address=request.remote or "")
        return seen

    def _handover_refused(self, request: web.Request) -> dict[str, Any] | None:
        """Why this computer is given nothing, if it is not."""
        wanted, name = self.handover_settings, str(request.query.get("name") or "").strip()
        if not wanted["on"]:
            return {"off": True, "why": "The prompter is not sending to computers (Settings, Post, Send to computer)."}
        if wanted["to"] and name and name != wanted["to"]:
            return {"other": wanted["to"], "why": f"The prompter sends to {wanted['to']}, not this computer "
                                                  "(Settings, Post, Send to computer)."}
        return None

    def _handover_state(self) -> dict[str, Any]:
        now = time.time()
        computers = sorted(self.__dict__.get("computers", {}).values(), key=lambda c: -c.get("seen", 0))
        jobs = self.pipeline.jobs
        return {**self.handover_settings,
                "computers": [{"name": c["name"], "address": c.get("address", ""), "ago": round(now - c.get("seen", now)),
                               "fetching": now - c.get("busy", 0.0) < 6,
                               "fetched": [{"name": (jobs.get(stamp) or {}).get("name") or stamp, "bytes": n}
                                           for stamp, n in sorted(c["fetched"].items(), reverse=True)]}
                              for c in computers]}

    async def _handle_handover_settings(self, request: web.Request) -> web.Response:
        return web.json_response(self._handover_state(), headers={"Cache-Control": "no-store"})

    async def _handle_handover_save(self, request: web.Request) -> web.Response:
        """{on, to, clips, proxies}: any of them."""
        try:
            data = await request.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            return web.json_response({"error": "Bad request"}, status=400)
        config = load_config()
        current = handover.settings({**(config.get("handover") or {}),
                                     **{k: v for k, v in data.items() if k in handover.DEFAULTS}})
        config["handover"] = current
        if not save_config(config):
            return web.json_response({"error": "Couldn't save the settings"}, status=500)
        self._handover = current
        return web.json_response(self._handover_state())

    async def _handle_handover(self, request: web.Request) -> web.Response:
        """The finished sessions, newest first, each with its files: for a computer on the network to fetch."""
        self._computer(request)
        refused = self._handover_refused(request)
        if refused is not None:
            return web.json_response({"sessions": [], **refused}, headers={"Cache-Control": "no-store"})
        what = self.handover_settings
        counts: dict[str, int] = self.__dict__.setdefault("handover_counts", {})

        def look() -> list[dict[str, Any]]:
            found = []
            for stamp in sorted(self.pipeline.jobs, reverse=True):
                folders = self._handover_folders(stamp)
                if folders is None:
                    continue
                listed = [{"path": inside, "size": path.stat().st_size}
                          for inside, path in handover.files(*folders, what["clips"], what["proxies"])]
                counts[stamp] = len(listed)         # how many files make the whole of it
                found.append({"stamp": stamp, "name": self.pipeline.jobs[stamp].get("name") or "", "folder": folders[0].name,
                              "bytes": sum(f["size"] for f in listed), "files": listed})
            return found
        sessions = await asyncio.get_event_loop().run_in_executor(None, look)
        return web.json_response({"sessions": sessions}, headers={"Cache-Control": "no-store"})

    async def _handle_handover_file(self, request: web.Request) -> web.StreamResponse:
        """One file of a finished session: ?stamp=&path= (a path the list gave, and nothing else)."""
        stamp = request.query.get("stamp", "")
        folders = self._handover_folders(stamp) if self._handover_refused(request) is None else None
        wanted, what = request.query.get("path", ""), self.handover_settings
        path = await asyncio.get_event_loop().run_in_executor(
            None, lambda: handover.find(*folders, wanted, what["clips"], what["proxies"])) if folders else None
        if path is None:
            return web.json_response({"error": "That file is not part of a finished session"}, status=404)
        computer = self._computer(request)
        if computer is not None:        # what it has taken of each recording, for the remote to show
            begun = re.match(r"bytes=(\d+)-", request.headers.get("Range", ""))
            sent = max(0, path.stat().st_size - (int(begun.group(1)) if begun else 0))
            computer["fetched"][stamp] = computer["fetched"].get(stamp, 0) + sent
            computer["busy"] = time.time()
            # Kept with the recording, so it is known to be on a computer after a restart too:
            # how many of its files that computer has had, of how many there are
            had = computer.setdefault("files", {}).setdefault(stamp, set())
            had.add(wanted)
            job = self.pipeline.jobs.get(stamp)
            if job is not None:
                job.setdefault("facts", {}).setdefault("computers", {})[computer["name"]] = {
                    "bytes": computer["fetched"][stamp], "files": len(had),
                    "of": self.__dict__.get("handover_counts", {}).get(stamp, 0), "at": round(time.time())}
                self.pipeline.save()
        return _Sending(path, stamp, self.copying_out)

    async def _handle_storage_browse(self, request: web.Request) -> web.Response:
        """What is in a folder on the card's recordings or on a plugged-in drive: ?path="""
        path = request.query.get("path", "")
        roots = self._browse_roots()
        found = await asyncio.get_event_loop().run_in_executor(None, storage.listing, path, roots)
        if found is None:
            return web.json_response({"error": "That folder can't be looked at from here"}, status=404)
        real = storage.within(path, roots) or path
        root = next((r for r in roots if storage.within(real, [r])), roots[0])
        return web.json_response({"path": real, "root": str(Path(root).resolve()), "entries": found,
                                  "deletable": root != roots[0]}, headers={"Cache-Control": "no-store"})

    async def _handle_storage_delete(self, request: web.Request) -> web.Response:
        """Delete a file or folder on a plugged-in drive: {path}. Not the prompter's own recordings (cleared by name)."""
        data = await self._storage_body(request)
        if data is None:
            return web.json_response({"error": "Bad request"}, status=400)
        if self.is_prompting:
            return web.json_response({"error": "Stop the prompter first"}, status=409)
        places = self._places()
        drives = [p["path"] for p in places if p["kind"] == "drive" and p.get("writable")]
        own = [p["folder"] for p in places] + [str(self.media_dir)]
        try:
            freed = await asyncio.get_event_loop().run_in_executor(
                None, storage.delete, str(data.get("path") or ""), drives, own)
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=409)
        except OSError as e:
            return web.json_response({"error": f"Couldn't delete it ({e.strerror or e})"}, status=500)
        return web.json_response({"freed": freed})

    async def _handle_script_download(self, request: web.Request) -> web.Response:
        """A script as a Markdown file: the one named, else the one on screen."""
        filename = request.query.get("filename", "")
        if filename:
            text = self._load_sample_script(filename, request.query.get("source", "samples"))
            name = Path(filename).stem
        else:
            text = self.script_text or None
            name = self._script_display() or "script"
        if text is None:
            return web.Response(status=404, text="No such script")
        return web.Response(text=text, content_type="text/markdown", charset="utf-8", headers={
            "Content-Disposition": f'attachment; filename="{_safe_name(name)}.md"',
            "Cache-Control": "no-store"})

    # ------------------------------------------------- scripts and recordings

    def _script_display(self, filename: str | None = None, source: str | None = None) -> str:
        """What a script file is called in the lists (the one on screen by default)."""
        if filename is None:
            filename, source = self.loaded_script_filename, self.loaded_script_source
        if not filename:
            return ""
        for item in self._get_sample_scripts().get(source or "samples", []):
            if item["filename"] == filename:
                return item["name"]
        return Path(filename).stem

    def _drive_state(self) -> dict[str, Any]:
        """How the Google Drive folder stands, for the remote to say in words."""
        drive = getattr(self, "drive", None)
        if drive is None:
            return {"on": False, "checking": False, "problem": "", "ago": None}
        return {"on": True, "checking": self.drive_task is not None and not self.drive_task.done(),
                "problem": drive.problem, "ago": None if drive.last_ok is None else round(time.time() - drive.last_ok)}

    async def on_drive_state(self) -> None:
        """The Drive folder can no longer be reached, or can again."""
        await self.broadcast({"type": "drive_state", "drive": self._drive_state()})

    async def _drive_check(self) -> None:
        drive = self.drive
        try:
            if drive is not None:
                await drive.sync_once()
        except Exception as e:  # noqa: BLE001 - said to the screens, and tried again later by itself
            logger.warning("Drive check failed: %s", e)
        finally:
            self.drive_task = None
        await self.on_drive_state()

    def _set_loaded(self, filename: str | None, source: str | None) -> None:
        self.loaded_script_filename = filename
        self.loaded_script_source = source if filename else None
        self.line_check.script_ref = self._loaded_script_info()
        self.line_check.script_name = self._script_display() or _script_title(self.script_text)

    def _saved_file(self, filename: object) -> Path | None:
        """A saved script by its path within the saved scripts (a folder at most), or None."""
        if not isinstance(filename, str) or not filename.endswith(".md"):
            return None
        target = (self.saved_dir / filename).resolve()
        if not target.is_relative_to(self.saved_dir.resolve()) or not target.is_file():
            return None
        return target

    def _saved_folder(self, name: object, must_exist: bool = True) -> Path | None:
        """A folder of the saved scripts by name ("" is the top), or None."""
        if not isinstance(name, str):
            return None
        if not name:
            return self.saved_dir
        folder = self.saved_dir / _safe_name(name)
        return folder if folder.is_dir() or not must_exist else None

    def _saved_ref(self, path: Path) -> dict[str, str]:
        return {"filename": path.resolve().relative_to(self.saved_dir.resolve()).as_posix(), "source": "saved"}

    def _new_saved_file(self, name: str, folder: Path | None = None) -> Path:
        """A file in the saved scripts for a name, not one that is there already."""
        stem = _safe_name(name)
        folder = folder or self.saved_dir
        target, n = folder / f"{stem}.md", 1
        while target.exists():
            n += 1
            target = folder / f"{stem} {n}.md"
        return target

    async def _saved_moved(self, old: dict[str, str], target: Path) -> None:
        """A saved script has a new path: its recordings and the screen follow."""
        new = self._saved_ref(target)
        self.line_check.rename_ref(old, new, target.stem)
        if self.loaded_script_source == "saved" and self.loaded_script_filename == old["filename"]:
            self._set_loaded(new["filename"], "saved")

    async def _on_new_script_message(self, _ws: web.WebSocketResponse | None, data: dict[str, object]) -> None:
        """Make an empty saved script (just its heading) and put it on screen."""
        folder = self._saved_folder(data.get("folder") or "")
        if folder is None or self.is_prompting:
            return
        name = _safe_name(str(data.get("name") or "")) if str(data.get("name") or "").strip() else "New script"
        try:
            folder.mkdir(parents=True, exist_ok=True)
            target = self._new_saved_file(name, folder)
            text = f"# {target.stem}\n\n"
            target.write_text(text, encoding="utf-8", newline="\n")
        except OSError as e:
            logger.warning("Couldn't make the script: %s", e)
            return
        await self._open_script(text, self._saved_ref(target)["filename"], "saved")
        await self._scripts_changed()

    async def _on_new_folder_message(self, _ws: web.WebSocketResponse | None, data: dict[str, object]) -> None:
        name = str(data.get("name") or "").strip()
        if not name:
            return
        try:
            (self.saved_dir / _safe_name(name)).mkdir(parents=True, exist_ok=True)
        except OSError as e:
            logger.warning("Couldn't make the folder: %s", e)
            return
        await self._scripts_changed()

    async def _on_rename_folder_message(self, _ws: web.WebSocketResponse | None, data: dict[str, object]) -> None:
        """Rename a folder of saved scripts: the scripts in it keep their recordings."""
        folder = self._saved_folder(data.get("folder"))
        name = _safe_name(str(data.get("name") or ""))
        if folder is None or folder == self.saved_dir or not str(data.get("name") or "").strip():
            return
        target = self.saved_dir / name
        if target.exists():
            return
        inside = [f.name for f in folder.glob("*.md")]
        try:
            folder.rename(target)
        except OSError as e:
            logger.warning("Couldn't rename the folder: %s", e)
            return
        for filename in inside:
            await self._saved_moved({"filename": f"{folder.name}/{filename}", "source": "saved"}, target / filename)
        await self._scripts_changed()

    async def _on_delete_folder_message(self, _ws: web.WebSocketResponse | None, data: dict[str, object]) -> None:
        """Remove a folder of saved scripts, only once it is empty."""
        folder = self._saved_folder(data.get("folder"))
        if folder is None or folder == self.saved_dir or any(folder.iterdir()):
            return
        try:
            folder.rmdir()
        except OSError as e:
            logger.warning("Couldn't remove the folder: %s", e)
            return
        await self._scripts_changed()

    async def _on_move_script_message(self, _ws: web.WebSocketResponse | None, data: dict[str, object]) -> None:
        """Move a saved script into a folder ("" for the top)."""
        old = self._saved_file(data.get("filename"))
        folder = self._saved_folder(data.get("folder") if data.get("folder") is not None else None)
        if old is None or folder is None or old.parent.resolve() == folder.resolve():
            return
        was = self._saved_ref(old)
        try:
            target = self._new_saved_file(old.stem, folder)
            old.rename(target)
        except OSError as e:
            logger.warning("Couldn't move the script: %s", e)
            return
        await self._saved_moved(was, target)
        await self._scripts_changed()

    def _autosave(self, text: str) -> bool:
        """
        Keep an edited script: in its own file if it is one saved here,
        else as a new saved script (a Drive script or a sample is never
        written over; a pasted script gets its heading as a name). Returns
        True if the list of scripts changed.
        """
        if not text.strip():
            return False
        try:
            self.saved_dir.mkdir(parents=True, exist_ok=True)
            mine = self._saved_file(self.loaded_script_filename) if self.loaded_script_source == "saved" else None
            if mine is not None:
                target, fresh = mine, False
            else:
                target = self._new_saved_file(self._script_display() or _script_title(text))
                fresh = True
            target.write_text(text, encoding="utf-8", newline="\n")
        except OSError as e:
            logger.warning("Couldn't save the script: %s", e)
            return False
        self._set_loaded(self._saved_ref(target)["filename"], "saved")
        return fresh

    async def _scripts_changed(self) -> None:
        await self.broadcast({"type": "scripts_refreshed", "samples": self._get_sample_scripts(),
                              "loadedScript": self._loaded_script_info()})

    async def _open_script(self, text: str, filename: str | None, source: str | None,
                           stamp: str | None = None) -> None:
        """
        Put a script on screen, and with it its recording: the one asked
        for, else the latest made of that script file. The recording in
        hand is put away first (it is all on disk).
        """
        check = self.line_check
        check.close()
        self.script_text = text
        self._set_loaded(filename, source)
        about = check.read_recording(stamp or check.find_recording(check.script_ref))
        if about is not None:
            # The takes sit on the lines of the script as it was; from there
            # they follow it to how it reads now
            was = str(about.get("text") or "")
            check.set_script(render_script_with_word_indices(was)[2], was)
            check.adopt(stamp or check.find_recording(check.script_ref) or "")
        if not self.is_prompting:
            self.take_log.position = 0
        await self._render_and_broadcast_script()
        if self.is_prompting:
            check.start_session()
        await self.broadcast({"type": "line_check_state", **check.state()})

    async def restore_last(self) -> None:
        """At start-up: back to the script and recording last worked on."""
        if self.script_text:
            return
        latest = next(iter(self.line_check.recordings()), None)
        if latest is not None:
            await self._on_open_recording_message(None, {"stamp": latest["stamp"]})

    async def _on_open_recording_message(self, _ws: web.WebSocketResponse | None,
                                         data: dict[str, object]) -> None:
        """Open a past recording: its script comes on screen with its takes."""
        stamp = data.get("stamp")
        about = self.line_check.read_recording(stamp)
        if about is None or not isinstance(stamp, str):
            return
        ref = about.get("script") if isinstance(about.get("script"), dict) else None
        text = self._load_sample_script(str(ref.get("filename", "")), str(ref.get("source", ""))) if ref else None
        if text is None:
            # Its script file has gone: the script as it was recorded
            await self._open_script(str(about.get("text") or ""), None, None, stamp)
        else:
            await self._open_script(text, str(ref["filename"]), str(ref["source"]), stamp)

    async def _on_delete_recording_message(self, _ws: web.WebSocketResponse | None,
                                           data: dict[str, object]) -> None:
        stamp = str(data.get("stamp"))
        why = ("That recording is being made: stop first, then delete it" if (self.is_prompting or self.free.on) and stamp == self.line_check.stamp
               else "A computer is copying that recording: wait for it, then delete" if self.copying_out.get(stamp) else "")
        if why:
            await self.broadcast({"type": "recorder_warning", "message": why})
            return
        # Discarded straight after the read: what was queued for it, and its cleaning if that has begun, is called off first
        if data.get("force") is True and not self.is_prompting:
            await self.pipeline.drop(str(data.get("stamp")))
        if self.pipeline.at_work(stamp):
            await self.broadcast({"type": "recorder_warning",
                                  "message": "That recording still has work queued: wait for it, then delete"})
            return
        if stamp in self.pipeline.unfinished():     # all that is left of it is what failed: not to be tried again
            await self.pipeline.drop(stamp)
        if self.line_check.delete_recording(data.get("stamp")):
            with contextlib.suppress(ValueError):
                storage.clear(self.media_dir, str(data.get("stamp")), "all")       # its footage and edit go with it
            await self.broadcast({"type": "line_check_state", **self.line_check.state()})
            await self._jobs_changed()

    async def _on_new_recording_message(self, _ws: web.WebSocketResponse | None,
                                        _data: dict[str, object]) -> None:
        """Put the recording in hand away and begin another of the same script."""
        self.line_check.close()
        if self.is_prompting:
            self.line_check.start_session(fresh=True)
        await self.broadcast({"type": "line_check_state", **self.line_check.state()})

    async def _on_save_script_as_message(self, _ws: web.WebSocketResponse | None,
                                         data: dict[str, object]) -> None:
        """Save the script on screen as a new saved script, and carry on in that one."""
        if not self.script_text.strip():
            return
        name = str(data.get("name") or "").strip() or (self._script_display() or _script_title(self.script_text)) + " copy"
        try:
            self.saved_dir.mkdir(parents=True, exist_ok=True)
            target = self._new_saved_file(name)
            target.write_text(self.script_text, encoding="utf-8", newline="\n")
        except OSError as e:
            logger.warning("Couldn't save the script: %s", e)
            return
        self._set_loaded(target.name, "saved")
        await self._scripts_changed()

    async def _on_rename_script_message(self, _ws: web.WebSocketResponse | None,
                                        data: dict[str, object]) -> None:
        """Rename a saved script (its recordings go with it)."""
        old = self._saved_file(data.get("filename"))
        name = _safe_name(str(data.get("name") or ""))
        if old is None or name == old.stem:
            return
        was = self._saved_ref(old)
        try:
            # Only its capitals changed: the same file, where the disk takes the two names for one
            same = old.with_name(f"{name}.md")
            target = same if same.exists() and same.samefile(old) else self._new_saved_file(name, old.parent)
            old.rename(target)
        except OSError as e:
            logger.warning("Couldn't rename the script: %s", e)
            await self.broadcast({"type": "recorder_warning", "message": "The script couldn't be renamed"})
            await self._scripts_changed()
            return
        await self._saved_moved(was, target)
        await self._scripts_changed()

    async def _on_delete_script_message(self, _ws: web.WebSocketResponse | None,
                                        data: dict[str, object]) -> None:
        """Delete a saved script. Its recordings stay: each holds the script as it was read."""
        target = self._saved_file(data.get("filename"))
        if target is None:
            return
        was = self._saved_ref(target)["filename"]
        loaded = self.loaded_script_source == "saved" and self.loaded_script_filename == was
        if loaded and self.is_prompting:
            await self.broadcast({"type": "recorder_warning", "message": "That script is being read: stop first, then delete it"})
            return
        try:
            held, st = target.read_bytes(), target.stat()
            target.unlink()
        except OSError as e:
            logger.warning("Couldn't delete the script: %s", e)
            return
        now = time.monotonic()
        self.deleted_scripts = {k: v for k, v in self.deleted_scripts.items() if now - v["at"] < SCRIPT_UNDO_S}
        self.deleted_scripts[was] = {"at": now, "held": held, "edited": (st.st_atime_ns, st.st_mtime_ns), "loaded": loaded}
        if loaded:
            self._set_loaded(None, None)
        await self._scripts_changed()

    async def _on_restore_script_message(self, _ws: web.WebSocketResponse | None, data: dict[str, object]) -> None:
        """Undo: a script deleted a moment ago is put back where it was, and its recordings are its again."""
        was = str(data.get("filename") or "")
        kept = self.deleted_scripts.get(was)
        if kept is None or time.monotonic() - kept["at"] > SCRIPT_UNDO_S:
            await self.broadcast({"type": "recorder_warning", "message": "Too late to put that script back"})
            return
        place = self.saved_dir / was
        try:
            place.parent.mkdir(parents=True, exist_ok=True)
            target = self._new_saved_file(place.stem, place.parent)
            target.write_bytes(kept["held"])
            os.utime(target, ns=kept["edited"])
        except OSError as e:
            logger.warning("Couldn't put the script back: %s", e)
            await self.broadcast({"type": "recorder_warning", "message": "The script couldn't be put back"})
            return
        del self.deleted_scripts[was]
        ref = self._saved_ref(target)
        if ref["filename"] != was:              # its name was taken in the meantime
            self.line_check.rename_ref({"filename": was, "source": "saved"}, ref, target.stem)
        # It was on screen, and nothing else has been put there since
        if kept["loaded"] and self.loaded_script_filename is None and self.script_text.strip() == kept["held"].decode("utf-8", "replace").replace("\r\n", "\n").strip():
            self._set_loaded(ref["filename"], "saved")
        await self._scripts_changed()

    async def _on_copy_script_message(self, ws: web.WebSocketResponse | None, data: dict[str, object]) -> None:
        """A saved copy of any script in the list. What is on screen stays as it is."""
        filename, source = str(data.get("filename") or ""), str(data.get("source") or "")
        text = self._load_sample_script(filename, source)
        if text is None:
            return
        mine = self._saved_file(filename) if source == "saved" else None
        try:
            self.saved_dir.mkdir(parents=True, exist_ok=True)
            target = self._new_saved_file(Path(filename).stem + (" copy" if mine else ""), mine.parent if mine else None)
            target.write_text(text, encoding="utf-8", newline="\n")
        except OSError as e:
            logger.warning("Couldn't copy the script: %s", e)
            return
        await self._scripts_changed()
        if ws is not None:
            await ws.send_json({"type": "script_copied", **self._saved_ref(target)})

    async def _handle_timeline(self, request: web.Request) -> web.Response:
        """The takes to use, in script order, for the remote's playback bar."""
        return web.json_response(self.line_check.timeline(), headers={"Cache-Control": "no-store"})

    async def _handle_take_audio(self, request: web.Request) -> web.StreamResponse:
        """The sound of one take of this session, to play in the remote."""
        try:
            path = self.line_check.audio_file(int(request.match_info["id"]))
        except ValueError:
            path = None
        if path is None:
            return web.Response(status=404, text="No sound was kept for that take")
        # Take numbers start again each session: never serve a stale copy
        return web.FileResponse(path, headers={"Cache-Control": "no-cache"})

    # --------------------------------------------------------------- recorder

    def _recorder_log(self, camera: str, event: str, t: float | None = None, **more: Any) -> None:
        """What a camera did and when, kept with the recording for syncing its clips."""
        events = self.line_check.events
        events.append({"t": round(self.line_check.wall(), 3) if t is None else t, "camera": camera, "event": event, **more})
        del events[:-2000]
        if event == "clip":
            self.line_check._save()         # a clip can end by itself (the cable pulled), with no stop to save it

    async def _handle_preview(self, request: web.Request) -> web.Response:
        """The camera's latest small frame. Asking keeps the preview running; it stops by itself when nobody does."""
        self.preview.want()
        frame = self.preview.latest()
        if frame is None:
            return web.Response(status=503, text=self.preview.problem or "Starting the preview…",
                                headers={"Cache-Control": "no-store"})
        return web.Response(body=frame, content_type="image/jpeg", headers={"Cache-Control": "no-store"})

    def hear(self, chunk: bytes, rate: int) -> None:
        """The mic's sound as it comes (16-bit mono), passed on to whoever is listening on a remote."""
        self.mic_rate = rate
        for queue in self.listeners:
            if queue.full():
                queue.get_nowait()          # a slow listener loses the oldest, and stays close to now
            queue.put_nowait(chunk)

    def meter_wanted(self) -> bool:
        return time.monotonic() < self.meter_until

    def note_level(self, chunk: bytes) -> None:
        """A chunk of the mic's sound (16-bit mono), measured for the meter."""
        import numpy as np
        samples = np.frombuffer(chunk[:len(chunk) - len(chunk) % 2], dtype="<i2").astype(np.float32) / 32768.0
        if not len(samples):
            return
        now = time.monotonic()
        self._levels.append((now, float(np.abs(samples).max()), float(np.mean(samples * samples))))
        self._levels = [entry for entry in self._levels if now - entry[0] <= 2.0]

    def level(self) -> dict[str, Any]:
        """What the meter shows: the level now, the highest of the last two seconds, in dB below full scale."""
        import math

        def db(value: float) -> float:
            return round(20 * math.log10(value), 1) if value > 1e-5 else -100.0
        now = time.monotonic()
        lately = [entry for entry in self._levels if now - entry[0] <= 2.0]
        fresh = [entry for entry in lately if now - entry[0] <= 0.3]
        is_open = not self.audio_idle() if callable(getattr(self, "audio_idle", None)) else bool(lately)
        return {"open": bool(is_open and lately), "prompting": bool(self.is_prompting),
                "now": db(max((e[1] for e in fresh), default=0.0)),
                "average": db(math.sqrt(sum(e[2] for e in fresh) / len(fresh))) if fresh else -100.0,
                "peak": db(max((e[1] for e in lately), default=0.0)),
                "clipping": any(e[1] >= 0.999 for e in lately),
                "rate": self.mic_opened.get("rate", 0), "asked": self.mic_opened.get("asked", 0),
                # Asked for a while now and still nothing: the mic is not there
                "missing": not lately and now - self.meter_since > 4.0}

    def _keep_mic_open(self) -> None:
        """Keeps the mic open (and measured) for the next few seconds, read or no read."""
        now = time.monotonic()
        if now >= self.meter_until:
            self.meter_since = now
            self.loop_wake.set()        # the mic is to be opened: at once
        self.meter_until = now + 3.0

    async def _handle_level(self, request: web.Request) -> web.Response:
        """The mic's level, for the meter. Asking keeps the mic open for the next few seconds."""
        self._keep_mic_open()
        return web.json_response(self.level(), headers={"Cache-Control": "no-store"})

    async def _handle_listen_pcm(self, request: web.Request) -> web.StreamResponse:
        """
        The prompter's mic, live, for listening on a phone with as little
        delay as can be: bare 16-bit mono sound as it comes, its rate in
        X-Rate. The page plays it straight away (Web Audio), not through a
        player that gathers seconds of it first. Keeps the mic open while
        it is listened to, read or no read.
        """
        response = web.StreamResponse(headers={"Content-Type": "application/octet-stream", "Cache-Control": "no-store",
                                               "X-Rate": str(self.mic_rate), "X-Accel-Buffering": "no"})
        await response.prepare(request)
        queue: asyncio.Queue[bytes] = asyncio.Queue(10)
        self.listeners.add(queue)
        try:
            while True:
                self._keep_mic_open()
                try:
                    chunk = await asyncio.wait_for(queue.get(), 0.5)
                except asyncio.TimeoutError:
                    continue
                await response.write(chunk)
        except (ConnectionError, RuntimeError, asyncio.CancelledError):
            pass
        finally:
            self.listeners.discard(queue)
        return response

    # --------------------------------------------- sound out, and monitoring here

    async def _paired_sound(self) -> list[dict[str, Any]]:
        return await self.bluetooth.paired() if self.bluetooth.available() else []

    async def _write_sound(self, paired: list[dict[str, Any]] | None = None) -> str:
        """~/.asoundrc as things stand: the output chosen, and an input for each paired Bluetooth mic."""
        paired = await self._paired_sound() if paired is None else paired
        now = playing_to(self.sound_out, await asyncio.to_thread(sound_outputs, paired))
        return sound_default(now["pcm"] if now else "", bluetooth_mics(paired))

    async def _sound_watch(self) -> None:
        """
        A headset or speaker connecting or dropping out moves the sound
        (playing_to), with no visit to the settings needed. bluealsa-cli
        is asked every few seconds; nothing is written unless what is
        connected has changed.
        """
        from .monitor import bluetooth_sinks
        seen: set[str] | None = None
        while True:
            try:
                now = await asyncio.to_thread(bluetooth_sinks)
                if now != seen:
                    if seen is not None:
                        await self._write_sound()
                        state = await self._sound_state()
                        playing = state.get("playing")
                        if playing and playing != self.sound_out and playing.startswith("bt:"):
                            name = next((o["name"] for o in state["outputs"] if o["id"] == playing), "the headset")
                            print(f"[SOUND] Playing through {name}")
                        if self.monitor.on:
                            found = {o["id"]: o for o in sound_outputs(await self._paired_sound())}
                            self.monitor.start(found[playing]["pcm"] if playing in found else "")
                        await self.broadcast({"type": "sound", **state})
                    seen = now
            except asyncio.CancelledError:
                raise
            except Exception as e:      # noqa: BLE001 - the watch must outlive any one failure
                print(f"[SOUND] Watch: {e}")
            await asyncio.sleep(4)

    async def _sound_state(self) -> dict[str, Any]:
        paired = await self.bluetooth.paired() if self.bluetooth.available() else []
        found = sound_outputs(paired)
        now = playing_to(self.sound_out, found)
        return {"outputs": [{k: o[k] for k in ("id", "name", "ready")} for o in found], "out": self.sound_out,
                "playing": now["id"] if now else "", "monitor": self.monitor.state(), "rate": self.mic_rate}

    async def _handle_sound(self, request: web.Request) -> web.Response:
        """Where the prompter's sound goes, what it could go to, and whether the mic is being heard here."""
        return web.json_response(await self._sound_state(), headers={"Cache-Control": "no-store"})

    async def _handle_sound_save(self, request: web.Request) -> web.Response:
        """Change any of: {out: an output's id ("" for the Pi's own choice), monitor: on or off, volume: per cent}."""
        try:
            data = await request.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            return web.json_response({"error": "Bad request"}, status=400)
        paired = await self.bluetooth.paired() if self.bluetooth.available() else []
        found = {o["id"]: o for o in sound_outputs(paired)}
        if "out" in data:
            out = str(data.get("out") or "")
            if out and out not in found:
                return web.json_response({"error": "No such output"}, status=400)
            was = self.sound_out
            self.sound_out = out
            problem = await self._write_sound(paired)
            if problem:
                self.sound_out = was
                return web.json_response({"error": problem}, status=409)
        if "volume" in data:
            try:
                self.monitor.volume = max(10, min(400, int(data["volume"])))
            except (TypeError, ValueError):
                return web.json_response({"error": "Bad volume"}, status=400)
        if "out" in data or "volume" in data:
            config = load_config()
            config["sound"] = {"out": self.sound_out, "volume": self.monitor.volume}
            save_config(config)
        now = playing_to(self.sound_out, list(found.values()))
        pcm = now["pcm"] if now else ""
        if data.get("monitor") is True or ("out" in data and self.monitor.on):
            self.monitor.start(pcm)
        elif data.get("monitor") is False:
            self.monitor.stop()
        state = await self._sound_state()
        await self.broadcast({"type": "sound", **state})
        return web.json_response(state)

    async def _handle_listen(self, request: web.Request) -> web.StreamResponse:
        """The prompter's mic, live, as a WAV with no end. Silence while the mic is not open (not prompting)."""
        import struct
        rate = self.mic_rate
        response = web.StreamResponse(headers={"Content-Type": "audio/wav", "Cache-Control": "no-store"})
        await response.prepare(request)
        queue: asyncio.Queue[bytes] = asyncio.Queue(40)
        self.listeners.add(queue)
        try:
            await response.write(b"RIFF" + struct.pack("<I", 0xFFFFFFFF) + b"WAVEfmt " +
                                 struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16) +
                                 b"data" + struct.pack("<I", 0xFFFFFFFF))
            while True:
                self._keep_mic_open()       # heard read or no read
                try:
                    chunk = await asyncio.wait_for(queue.get(), 0.5)
                except asyncio.TimeoutError:
                    chunk = bytes(rate)     # half a second of silence keeps the player going
                await response.write(chunk)
        except (ConnectionError, RuntimeError, asyncio.CancelledError):
            pass
        finally:
            self.listeners.discard(queue)
        return response

    async def _handle_clip(self, request: web.Request) -> web.StreamResponse:
        """A clip the Pi recorded from a camera on USB."""
        name = request.match_info["name"]
        path = self.line_check.clips_dir / name
        if not re.fullmatch(r"usb_[0-9_-]+[.]mov", name) or not path.is_file():
            waiting = (self.line_check.clips_dir / name).with_suffix(".mkv").is_file()
            return web.Response(status=425 if waiting else 404,
                                text="Still being finished: try again in a minute" if waiting else "No such clip")
        return web.FileResponse(path, headers={"Content-Disposition": f'attachment; filename="{name}"'})

    def _recorder_state(self) -> dict[str, Any]:
        state = {**self.recorder.state(), "backends": list(recorders.BACKENDS),
                 "press": self.recorder_settings.get("press") or "pair", "busy": self.recorder_busy, "mode": self.mode,
                 # The run's own recording of the mic: what says REC when there is no camera to
                 "sound": self.line_check.master is not None, "reviewPictures": self.review_pictures}
        if self.mode != "video":
            # None is brought up: what is set up for video mode is shown as it is, not connected
            state["backend"] = self.recorder_settings.get("backend") or "off"
            state["cameras"] = [{"name": c.get("name", ""), "address": c.get("address", ""), "connected": False,
                                 "recording": None, "error": ""} for c in self.recorder_settings.get("cameras") or []]
        return state

    async def _recorder_changed(self) -> None:
        # multicam's cameras are only known once the engine has answered: the session keeps up
        cameras = [{"name": c["name"], "address": c["address"]} for c in self.recorder.state()["cameras"]]
        if cameras and self.line_check.recorder.get("cameras") != cameras:
            self.line_check.recorder = {"recorder": self.recorder.name, "cameras": cameras}
        await self.broadcast({"type": "recorder_state", **self._recorder_state()})

    async def _recorder_restart(self) -> None:
        """Bring up the recorder the settings ask for, in place of the one running."""
        await self.recorder.close()
        # In audio mode nothing is brought up: the cameras set up are kept for video mode
        wanted = self.recorder_settings if self.mode == "video" else {**self.recorder_settings, "backend": "off"}
        self.recorder = recorders.make(wanted, self._recorder_log, self._recorder_changed,
                                       self.line_check.clips_dir, link=self.recorder_link,
                                       **{"preview": self.preview, **self.recorder_usb})
        if hasattr(self.recorder, "on_record"):
            self.recorder.on_record = self.free.cameras_recording     # REC ALL in multicam starts a freestyle shoot
        if hasattr(self.recorder, "on_mark"):
            self.recorder.on_mark = self.free.mark_wall               # Mark pressed in multicam (a phone, its own pad)
        cameras = [{"name": c["name"], "address": c["address"]} for c in self.recorder.state()["cameras"]]
        self.line_check.recorder = {"recorder": self.recorder.name, "cameras": cameras} if cameras else {}
        await self.recorder.connect()
        await self._recorder_changed()

    async def _recorder_save(self, settings: dict[str, Any]) -> web.Response:
        if self.is_prompting:
            return web.json_response({"error": "Stop the prompter first"}, status=409)
        config = load_config()
        config["recorder"] = settings
        if settings.get("backend") != "off":
            # The takes' own sound is what the clips are synced by
            takes = dict(config.get("line_check") or {})
            takes["keep_audio"] = True
            config["line_check"] = takes
            self.line_check.configure(takes)
        if not save_config(config):
            return web.json_response({"error": "Couldn't save the settings"}, status=500)
        self.recorder_settings = settings
        await self._recorder_restart()
        return web.json_response(self._recorder_state())

    async def _handle_recorder(self, request: web.Request) -> web.Response:
        return web.json_response(self._recorder_state())

    # ------------------------------------------------------------ the mode

    def sound_only(self, stamp: str) -> bool:
        """Whether a recording was made in audio mode (no cameras)."""
        about = self.line_check.read_recording(stamp)
        return bool(about) and mode_of(about.get("mode")) == "audio"

    # ------------------------------------------- controllers and other devices

    async def _devices_state(self) -> dict[str, Any]:
        return {"inputs": control_devices(), "bluetooth": self.bluetooth.available(),
                "paired": await self.bluetooth.paired(), "busy": self.bluetooth.busy}

    async def _handle_devices(self, request: web.Request) -> web.Response:
        """What is plugged in or paired to work the prompter by."""
        return web.json_response(await self._devices_state(), headers={"Cache-Control": "no-store"})

    async def _handle_devices_scan(self, request: web.Request) -> web.Response:
        """Bluetooth devices in pairing mode nearby."""
        if not self.bluetooth.available():
            return web.json_response({"error": "There is no Bluetooth here"}, status=409)
        if self.bluetooth.busy:
            return web.json_response({"error": "Busy: " + self.bluetooth.busy}, status=409)
        return web.json_response({"found": await self.bluetooth.scan(), **await self._devices_state()})

    async def _handle_devices_auto(self, request: web.Request) -> web.Response:
        """Pair with the first device of a kind that shows itself: {kind}. For a controller with nothing else to press."""
        try:
            data = await request.json()
        except ValueError:
            data = None
        kind = str(data.get("kind") or "Game controller") if isinstance(data, dict) else "Game controller"
        if not self.bluetooth.available():
            return web.json_response({"error": "There is no Bluetooth here"}, status=409)
        if self.bluetooth.busy:
            return web.json_response({"error": "Busy: " + self.bluetooth.busy}, status=409)
        name, problem = await self.bluetooth.auto(kind)
        if problem:
            return web.json_response({"error": problem}, status=409)
        return web.json_response({"paired_now": name, **await self._devices_state()})

    async def _handle_devices_do(self, request: web.Request) -> web.Response:
        """Pair with, connect to or forget a Bluetooth device: {address}. Which, by the path."""
        try:
            data = await request.json()
        except ValueError:
            data = None
        address = str(data.get("address") or "") if isinstance(data, dict) else ""
        what = request.path.rsplit("/", 1)[-1]
        if not self.bluetooth.available():
            return web.json_response({"error": "There is no Bluetooth here"}, status=409)
        if self.bluetooth.busy:
            return web.json_response({"error": "Busy: " + self.bluetooth.busy}, status=409)
        problem = await {"pair": self.bluetooth.pair, "connect": self.bluetooth.connect,
                         "forget": self.bluetooth.forget}[what](address)
        if problem:
            return web.json_response({"error": problem}, status=409)
        if what in ("pair", "forget"):
            await self._write_sound()       # a headset or mic paired is an input; forgotten, it goes
        return web.json_response(await self._devices_state())

    # ------------------------------------------------------- sound cleaning

    def _masters(self, stamp: str) -> list[Path]:
        """A recording's runs: the masters its session file names that are on the disk."""
        about = self.line_check.read_recording(stamp) or {}
        found = []
        for master in about.get("masters") or []:
            name = master.get("file") if isinstance(master, dict) else None
            path = Path(self.line_check.out_dir) / str(name)
            if name and re.fullmatch(r"audio_[\w-]+/run_[\w-]+\.wav", str(name)) and path.is_file():
                found.append(path)
        return found

    def _master_kept(self) -> None:
        """
        A run has finished and its recording is kept: it is cleaned by
        itself, if that is on, and an edit already made of the recording is
        out of date (see _edit_out_of_date).
        """
        stamp = self.line_check.stamp
        self.pipeline.sync(self.line_check.recordings())
        changed = bool(self.cleaning.settings["auto"]) and not self.pipeline.ask(stamp, "clean")
        changed = self._edit_out_of_date(stamp) or changed
        if not changed:
            return
        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop()
            asyncio.ensure_future(self._jobs_changed())

    def _edit_out_of_date(self, stamp: str) -> bool:
        """
        New takes on a voiceover whose edit was made: the edit and what was
        uploaded no longer have them. Both are marked to be done again, and
        are asked for at once if uploading or making the edit is by itself
        (the queue cleans the new run first). Else Make or Continue does it.
        Video mode is left alone: its edit waits on footage for the new takes.
        """
        job = self.pipeline.jobs.get(stamp)
        if job is None or job["stages"]["conform"]["state"] != "done" or not self.sound_only(stamp):
            return False
        job["stages"]["conform"].update(state="waiting", asked=False, progress=None, message="New takes since the edit")
        if job["stages"]["deliver"]["state"] in ("done", "failed"):
            job["stages"]["deliver"].update(state="waiting", asked=False, progress=None,
                                            message="New takes since the upload")
        if "deliver" in self.pipeline.auto and self.delivery.settings["destination"] != "none":
            self.pipeline.ask(stamp, "deliver")         # the edit is queued before it
        elif "conform" in self.pipeline.auto:
            self.pipeline.ask(stamp, "conform")
        else:
            self.pipeline.save()
        return True

    def _cleaning_state(self) -> dict[str, Any]:
        """The cleaning settings, with what the screens need about the enhanced clean (never the key itself)."""
        service = self.enhancing.service
        return {**self.cleaning.state(), "enhanceService": service.name,
                "enhanceKey": bool(getattr(service, "key", lambda: None)()),
                "enhanceCredits": getattr(service, "credits", None)}

    def _enhance_wanted(self) -> None:
        if self.cleaning.settings.get("enhance", "off") != "off" and self.cleaning.settings.get("processing") != "off":
            self.pipeline.wanted.add("enhance")
        else:
            self.pipeline.wanted.discard("enhance")

    async def _handle_cleaning(self, request: web.Request) -> web.Response:
        return web.json_response(self._cleaning_state(), headers={"Cache-Control": "no-store"})

    # ------------------------------------------------------- room tone and the sound check

    async def _sound_check_changed(self) -> None:
        await self.broadcast({"type": "soundcheck", **self.sound_check.state()})

    async def _clean_check(self, src: Path, dst: Path, settings: dict[str, Any]) -> dict[str, Any]:
        tool = shutil.which(self.cleaning.tool)
        if tool is None:
            raise RuntimeError("ffmpeg is not installed")
        return await self.cleaning.cleaner(src, dst, settings, ffmpeg=tool, deepfilter=self.cleaning.deepfilter)

    # ------------------------------------------------------- the check after each recording

    async def _run_cleaned(self, stamp: str, master: Path) -> None:
        if not self.cleaning.settings.get("check", True):
            return
        from .cleaning import clean_path
        from .enhance import enhanced_path
        job = self.pipeline.jobs.get(stamp) or {}
        enhanced = enhanced_path(master)
        await asyncio.to_thread(self.clean_check.offer, stamp, str(job.get("name") or "This recording"), master,
                                clean_path(master), enhanced if enhanced.is_file() else None)
        await self.broadcast({"type": "clean_check", **self.clean_check.state()})

    async def _runs_enhanced(self, stamp: str, masters: list[Path]) -> None:
        from .enhance import enhanced_path
        for master in masters:
            if await asyncio.to_thread(self.clean_check.enhanced, stamp, master, enhanced_path(master)):
                await self.broadcast({"type": "clean_check", **self.clean_check.state()})

    def _versions_for(self, stamp: str | None) -> str:
        """Which versions go in a recording's edit: raw only if its check card was skipped, else the delivery setting."""
        job = self.pipeline.jobs.get(str(stamp)) if stamp else None
        if job and (job.get("facts") or {}).get("versions") == "raw":
            return "raw"
        if self.cleaning.settings.get("processing") == "off":
            return "raw"
        return str(self.delivery.settings.get("versions", "all"))

    async def _handle_clean_check(self, request: web.Request) -> web.Response:
        return web.json_response(self.clean_check.state(), headers={"Cache-Control": "no-store"})

    async def _handle_clean_check_do(self, request: web.Request) -> web.Response:
        """keep, skip (raw only for this recording), adjust (the card stays), again (clean the recording again)."""
        what = request.match_info["what"]
        card = self.clean_check.card
        if card is None:
            return web.json_response({"error": "Nothing to check"}, status=404)
        stamp = card["stamp"]
        if what == "again":
            if stamp not in self.pipeline.jobs:
                return web.json_response({"error": "That recording is gone"}, status=404)
            self.pipeline.ask(stamp, "clean")
            self.clean_check.answer("adjust")
        elif self.clean_check.answer(what) is None:
            return web.json_response({"error": "No such answer"}, status=400)
        job = self.pipeline.jobs.get(stamp)
        if job is not None:
            facts = job.setdefault("facts", {})
            if what == "skip":
                facts["versions"] = "raw"
            elif what == "keep":
                facts.pop("versions", None)
            self.pipeline.save()
        await self.broadcast({"type": "clean_check", **self.clean_check.state()})
        return web.json_response(self.clean_check.state())

    async def _handle_clean_check_audio(self, request: web.Request) -> web.StreamResponse:
        kind = request.match_info["kind"]
        if kind not in ("raw", "clean", "enhanced") or not self.clean_check.file(kind).is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(self.clean_check.file(kind), headers={"Cache-Control": "no-store", "Content-Type": "audio/wav"})

    def _room_kept(self) -> None:
        """A room tone was recorded: it is the profile in use's from now on."""
        self.profiles.keep_room()
        self._save_profiles()

    def _save_profiles(self) -> bool:
        config = load_config()
        config["sound_profiles"] = self.profiles.dump()
        config["cleaning"] = dict(self.cleaning.settings)
        return save_config(config)

    async def _handle_profiles(self, request: web.Request) -> web.Response:
        return web.json_response(self.profiles.state(), headers={"Cache-Control": "no-store"})

    async def _handle_profiles_do(self, request: web.Request) -> web.Response:
        """{action: use | save | rename | delete, name, to}. Saving takes the settings and room tone as they are now."""
        try:
            data = await request.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            return web.json_response({"error": "Bad request"}, status=400)
        action, name = data.get("action"), str(data.get("name") or "")
        try:
            if action == "use":
                if self.is_prompting:
                    return web.json_response({"error": "Stop the read first"}, status=409)
                chosen = self.profiles.use(name)
                self.cleaning.configure({**chosen, "processing": self.cleaning.settings.get("processing", "auto")})
                self._enhance_wanted()
            elif action == "save":
                self.profiles.save_as(name, self.cleaning.settings, bool(data.get("room", True)))
            elif action == "rename":
                self.profiles.rename(name, data.get("to"))
            elif action == "delete":
                self.profiles.delete(name)
                self.cleaning.configure({**self.profiles.items[self.profiles.current]["settings"],
                                         "processing": self.cleaning.settings.get("processing", "auto")})
            else:
                return web.json_response({"error": "No such action"}, status=400)
        except (KeyError, ValueError) as e:
            return web.json_response({"error": str(e).strip("'")}, status=400)
        self.line_check.profile = self.profiles.current
        if not self._save_profiles():
            return web.json_response({"error": "Couldn't save the settings"}, status=500)
        await self.broadcast({"type": "profiles", **self.profiles.state()})
        await self.broadcast({"type": "cleaning", **self._cleaning_state()})
        await self._sound_check_changed()
        return web.json_response(self.profiles.state())

    async def _handle_soundcheck(self, request: web.Request) -> web.Response:
        return web.json_response(self.sound_check.state(), headers={"Cache-Control": "no-store"})

    async def _handle_soundcheck_do(self, request: web.Request) -> web.Response:
        """start (room tone then a line), room (room tone only), done (the line is read), cancel, clean, enhance."""
        what = request.match_info["what"]
        check = self.sound_check
        if what in ("start", "room"):
            if self.is_prompting:
                return web.json_response({"error": "Stop the read first"}, status=409)
            line = ""
            if what == "start":
                line = self._first_line()
            await check.begin(line, only_room=what == "room")
            self._keep_mic_open()
        elif what == "done":
            await check.next()
        elif what == "cancel":
            await check.cancel()
        elif what == "clean":
            if check.busy():
                return web.json_response({"error": "Wait for it to finish"}, status=409)
            asyncio.create_task(check.reclean())
        elif what == "enhance":
            asyncio.create_task(check.enhance())
        else:
            return web.json_response({"error": "No such step"}, status=404)
        return web.json_response(check.state())

    def _first_line(self) -> str:
        """The script's first line that is not a heading, for the sound check to read."""
        for line in (self.script_text or "").splitlines():
            text = line.strip().lstrip("-*>").strip()
            if text and not text.startswith("#"):
                return re.sub(r"[*_`]", "", text)[:200]
        return ""

    async def _handle_soundcheck_audio(self, request: web.Request) -> web.StreamResponse:
        kind = request.match_info["kind"]
        if kind not in ("raw", "clean", "enhanced", "room"):
            raise web.HTTPNotFound()
        path = self.sound_check.room_file if kind == "room" else self.sound_check.file(kind)
        if not path.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(path, headers={"Cache-Control": "no-store", "Content-Type": "audio/wav"})

    async def _handle_enhance_check(self, request: web.Request) -> web.Response:
        """Whether the enhanced clean can be made now: the key, the credit left, the internet."""
        problem = await self.enhancing.service.check()
        return web.json_response({"problem": problem, **self._cleaning_state()}, headers={"Cache-Control": "no-store"})

    async def _handle_enhance_key(self, request: web.Request) -> web.Response:
        """Save or remove the enhancing service's key. It is never sent back."""
        path = getattr(self.enhancing.service, "key_file", None)
        if path is None:
            return web.json_response({"error": "This service takes no key"}, status=400)
        try:
            if request.method == "DELETE":
                online_keys.delete_key(path)
            else:
                data = await request.json()
                online_keys.save_key(str(data.get("key", "")) if isinstance(data, dict) else "", path)
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=400)
        except OSError as e:
            return web.json_response({"error": f"Couldn't store the key: {e}"}, status=500)
        problem = "" if request.method == "DELETE" else await self.enhancing.service.check()
        await self.broadcast({"type": "cleaning", **self._cleaning_state()})
        return web.json_response({"problem": problem, **self._cleaning_state()})

    async def _handle_cleaning_save(self, request: web.Request) -> web.Response:
        """Change the cleaning settings: any of them, or a preset."""
        try:
            data = await request.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            return web.json_response({"error": "Bad request"}, status=400)
        config = load_config()
        self.cleaning.configure(config.get("cleaning"), data)
        config["cleaning"] = dict(self.cleaning.settings)
        self.profiles.follow(self.cleaning.settings)
        config["sound_profiles"] = self.profiles.dump()
        if not save_config(config):
            return web.json_response({"error": "Couldn't save the settings"}, status=500)
        self._enhance_wanted()
        await self.broadcast({"type": "cleaning", **self._cleaning_state()})
        return web.json_response(self._cleaning_state())

    def _sound_changed(self) -> None:
        """The run's recording of the mic has begun or ended: the screens are told (it is their REC in audio mode)."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        asyncio.ensure_future(self._recorder_changed())

    async def _handle_mode(self, request: web.Request | None) -> web.Response:
        return web.json_response({"mode": self.mode})

    async def _handle_mode_save(self, request: web.Request) -> web.Response:
        """Video or audio. The cameras set up are kept either way; audio mode brings none of them up."""
        data = await self._recorder_body(request)
        if data is None or data.get("mode") not in MODES:
            return web.json_response({"error": "The mode is video or audio"}, status=400)
        if self.is_prompting:
            return web.json_response({"error": "Stop the prompter first"}, status=409)
        config = load_config()
        config["mode"] = data["mode"]
        if data["mode"] == "audio":
            # The run's whole recording is what is being made
            takes = dict(config.get("line_check") or {})
            takes["keep_audio"] = True
            config["line_check"] = takes
            self.line_check.configure(takes)
        if not save_config(config):
            return web.json_response({"error": "Couldn't save the settings"}, status=500)
        self.mode = self.line_check.mode = data["mode"]
        self.line_check._save()         # the recording open is now this mode's
        await self._recorder_restart()
        return web.json_response({"mode": self.mode})

    async def _recorder_body(self, request: web.Request) -> dict[str, Any] | None:
        try:
            data = await request.json()
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    async def _handle_recorder_save(self, request: web.Request) -> web.Response:
        """Choose the backend, how record is pressed, or rename a camera."""
        data = await self._recorder_body(request)
        if data is None:
            return web.json_response({"error": "Bad request"}, status=400)
        settings = {**self.recorder_settings, "cameras": [dict(c) for c in self.recorder_settings.get("cameras") or []]}
        if data.get("backend") in recorders.BACKENDS:
            settings["backend"] = data["backend"]
        if data.get("press") in ("pair", "single"):
            settings["press"] = data["press"]
        if isinstance(data.get("name"), str) and data["name"].strip():
            for camera in settings["cameras"]:
                if camera.get("address") == data.get("address"):
                    camera["name"] = _safe_name(data["name"])[:12]
        return await self._recorder_save(settings)

    async def _handle_recorder_scan(self, request: web.Request) -> web.Response:
        """Sony cameras in range, for pairing."""
        if self.recorder_busy:
            return web.json_response({"error": "Busy"}, status=409)
        self.recorder_busy = True
        try:
            found = await recorders.scan()
        except ImportError:
            return web.json_response({"error": "The bleak package isn't installed on the Pi"}, status=500)
        except Exception as e:  # noqa: BLE001 - no adapter, Bluetooth off
            return web.json_response({"error": f"Couldn't scan: {e}"}, status=500)
        finally:
            self.recorder_busy = False
        known = {c.get("address") for c in self.recorder_settings.get("cameras") or []}
        return web.json_response({"cameras": [{**c, "paired": c["address"] in known} for c in found]})

    async def _handle_recorder_pair(self, request: web.Request) -> web.Response:
        """Pair a camera showing its pairing screen, and add it as the next of A to C."""
        data = await self._recorder_body(request)
        address = str((data or {}).get("address") or "").upper()
        cameras = [dict(c) for c in self.recorder_settings.get("cameras") or []]
        if not recorders.ADDRESS.match(address):
            return web.json_response({"error": "Bad request"}, status=400)
        if self.is_prompting or self.recorder_busy:
            return web.json_response({"error": "Stop the prompter first" if self.is_prompting else "Busy"}, status=409)
        if len(cameras) >= recorders.MAX_CAMERAS and address not in {c.get("address") for c in cameras}:
            return web.json_response({"error": "Three cameras at most: forget one first"}, status=400)
        self.recorder_busy = True
        try:
            ok, why = await self.recorder_pair(address)
        finally:
            self.recorder_busy = False
        if not ok:
            return web.json_response({"error": why}, status=502)
        if address not in {c.get("address") for c in cameras}:
            taken = {c.get("name") for c in cameras}
            cameras.append({"name": next(n for n in "ABC" if n not in taken) if set("ABC") - taken else "D",
                            "address": address})
        backend = "both" if self.recorder_settings.get("backend") in ("usb", "both") else "sony_ble"
        return await self._recorder_save({**self.recorder_settings, "backend": backend, "cameras": cameras})

    async def _handle_recorder_forget(self, request: web.Request) -> web.Response:
        data = await self._recorder_body(request)
        address = str((data or {}).get("address") or "").upper()
        cameras = [dict(c) for c in self.recorder_settings.get("cameras") or []]
        if not any(c.get("address") == address for c in cameras):
            return web.json_response({"error": "No such camera"}, status=404)
        if self.is_prompting:
            return web.json_response({"error": "Stop the prompter first"}, status=409)
        response = await self._recorder_save(
            {**self.recorder_settings, "cameras": [c for c in cameras if c.get("address") != address]})
        with contextlib.suppress(OSError):
            await self.recorder_forget(address)
        return response

    recorder_pair = staticmethod(recorders.pair)
    recorder_forget = staticmethod(recorders.forget)

    async def _roll(self, rolling: bool) -> None:
        """Start (or stop) the cameras, and say so by name if one does not confirm."""
        if self.recorder.name == "off":
            return
        async with self.battery.hold():     # the battery keeps off the radio meanwhile
            missed = await (self.recorder.roll() if rolling else self.recorder.cut())
        for name in missed:
            await self.broadcast({"type": "recorder_warning", "camera": name, "message":
                                  f"Camera {name} is not recording" if rolling else f"Camera {name} did not stop: check it"})
        self.line_check._save()

    def _roll_soon(self, rolling: bool) -> None:
        before = self._recorder_task

        async def run() -> None:
            if before is not None:
                await asyncio.wait([before])     # a stop waits for the start before it, never overtakes
            await self._roll(rolling)
        self._recorder_task = asyncio.ensure_future(run())

    # ----------------------------------------------------------------- online

    async def _handle_online(self, request: web.Request) -> web.Response:
        return web.json_response(self.online.state())

    async def _online_changed(self) -> web.Response:
        state = self.online.state()
        await self.broadcast({"type": "online_state", **state})
        return web.json_response(state)

    async def _handle_online_save(self, request: web.Request) -> web.Response:
        """Switch the online transcript on or off, or change where it is processed."""
        try:
            data = await request.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            return web.json_response({"error": "Bad request"}, status=400)
        config = load_config()
        current = dict(config.get("online") or {})
        if "enabled" in data:
            current["enabled"] = bool(data["enabled"])
        if data.get("region") in online_keys.HOSTS:
            current["region"] = data["region"]
        config["online"] = current
        if not save_config(config):
            return web.json_response({"error": "Couldn't save the settings"}, status=500)
        self.online.configure(current)
        return await self._online_changed()

    async def _handle_online_key(self, request: web.Request) -> web.Response:
        """Save or remove the speech service's API key. It is never sent back."""
        try:
            if request.method == "DELETE":
                online_keys.delete_key(self.online.key_file)
            else:
                data = await request.json()
                online_keys.save_key(str(data.get("key", "")) if isinstance(data, dict) else "",
                                     self.online.key_file)
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=400)
        except OSError as e:
            return web.json_response({"error": f"Couldn't store the key: {e}"}, status=500)
        self.online.key_changed()
        return await self._online_changed()

    async def _line_check_changed(self) -> web.Response:
        self.apply_requested.add("line_check")
        state = self.line_check.state()
        await self.broadcast({"type": "line_check_state",
                              **{k: v for k, v in state.items() if k != "results"}})
        return web.json_response(state)

    async def _handle_line_check_save(self, request: web.Request) -> web.Response:
        """Switch "note what was said" on or off (applied straight away)."""
        try:
            data = await request.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            return web.json_response({"error": "Bad request"}, status=400)
        config = load_config()
        current = dict(config.get("line_check") or {})
        for name in ("enabled", "keep_audio", "auto_tidy"):
            if name in data:
                current[name] = bool(data[name])
        if data.get("audio_bits") in (32, 24, 16) and not isinstance(data["audio_bits"], bool):
            current["audio_bits"] = int(data["audio_bits"])     # the next run is recorded at it
        if isinstance(data.get("gain_db"), (int, float)) and not isinstance(data["gain_db"], bool):
            current["gain_db"] = min(24.0, max(-24.0, round(float(data["gain_db"]), 1)))    # heard straight away
        if data.get("audio_rate") in (0, 44100, 48000, 88200, 96000) and not isinstance(data["audio_rate"], bool):
            current["audio_rate"] = int(data["audio_rate"])     # asked of the mic the next time it is opened
        if isinstance(data.get("trim_pauses"), (int, float)) and not isinstance(data["trim_pauses"], bool):
            current["trim_pauses"] = min(10.0, max(0.0, float(data["trim_pauses"])))
        config["line_check"] = current
        if not save_config(config):
            return web.json_response({"error": "Couldn't save the settings"}, status=500)
        self.line_check.configure(current)
        if self.parsed_script is not None:
            self.line_check.set_script(self.parsed_script, self.script_text)
        return await self._line_check_changed()

    async def _handle_line_check_key(self, request: web.Request) -> web.Response:
        """
        Save or remove the Claude API key. It is never sent back. It is
        used for tidying a read (cutting repeated starts from the takes).
        """
        try:
            if request.method == "DELETE":
                director_keys.delete_key(self.line_check.director.key_file)
            else:
                data = await request.json()
                director_keys.save_key(str(data.get("key", "")) if isinstance(data, dict) else "",
                                       self.line_check.director.key_file)
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=400)
        except OSError as e:
            return web.json_response({"error": f"Couldn't store the key: {e}"}, status=500)
        return await self._line_check_changed()

    async def _handle_tidy(self, request: web.Request) -> web.Response:
        """Have Claude cut the repeated starts and stumbles out of the takes in use."""
        check = self.line_check
        if not director_keys.key_saved(check.director.key_file) and check.director._client is None:
            return web.json_response({"error": "Save a Claude API key in Settings first"}, status=400)
        if self._tidying:
            return web.json_response({"error": "Already tidying"}, status=409)
        self._tidying = True
        try:
            done = await check.tidy()
        finally:
            self._tidying = False
        await self.broadcast({"type": "line_check_state", **check.state()})
        return web.json_response({"tidy": done})

    async def _handle_remote(self, request: web.Request) -> web.Response:
        """Serve the phone remote (controls, scripts, editing, settings)."""
        return self._page(request, "remote.html")

    async def _handle_editor(self, request: web.Request) -> web.Response:
        """Serve the live script editor (for a phone or laptop)."""
        html = (Path(__file__).parent / "static" / "edit.html").read_text(encoding="utf-8")
        return web.Response(text=html, content_type='text/html')

    async def _handle_websocket(self, request: web.Request) -> web.WebSocketResponse:
        """Handle WebSocket connections for real-time updates."""
        start_time = time.time()
        print(f"[WS] Connection attempt received at {start_time}")

        ws = Screen()
        prepare_start = time.time()
        await ws.prepare(request)
        print(f"[WS] prepare() took {time.time() - prepare_start:.3f}s")

        self.websockets.add(ws)
        print(
            f"[WS] WebSocket connected in {time.time() - start_time:.3f}s. Total: {len(self.websockets)}")

        try:
            # Send current state
            config = load_config()
            await ws.send_json({"type": "recorder_state", **self._recorder_state()})
            await ws.send_json({
                "type": "init",
                "version": __version__,
                "freestyle": self.free.state(),
                "script": self.script_text,
                "scriptHtml": self.script_html,
                "totalWords": self.total_words,
                "settings": self.settings,
                "samples": self._get_sample_scripts(),
                "audioDevice": config.get("audio_device"),
                "audioChannel": config.get("audio_channel"),
                "tracking": config.get("tracking", DEFAULT_CONFIG["tracking"]),
                "transcriptionConfig": config.get("transcription", DEFAULT_CONFIG["transcription"]),
                "takes": self.take_log.state(),
                # So a screen or phone joining mid-take shows the right thing
                "prompting": self.is_prompting,
                "listening": self.is_listening,
                "microphone": not self.audio_idle(),
                "paused": self.is_paused,
                "wordIndex": self.take_log.position,
                "loadedScript": self._loaded_script_info(),
                "retakes": self._retakes(),
                "review": self._review(),
                "mode": self.mode,
                "battery": self.battery.state(),
                "soundcheck": self.sound_check.state(),
                "profiles": self.profiles.state(),
                "clean_check": self.clean_check.state(),
                "ups": self.ups.state(),
                "net": self.net.last,
            })

            async for msg in ws:
                if msg.type == web.WSMsgType.TEXT:
                    # One bad message, or one handler that raises, must not cost the screen its connection
                    try:
                        data = json.loads(msg.data)
                    except ValueError as e:
                        print(f"[WS] Not a message ({e}): {str(msg.data)[:200]}")
                        continue
                    if not isinstance(data, dict):
                        print(f"[WS] Not a message: {str(msg.data)[:200]}")
                        continue
                    try:
                        await self._handle_ws_message(ws, data)
                    except asyncio.CancelledError:
                        raise
                    except Exception as e:  # noqa: BLE001 - logged, and the screen stays connected
                        print(f"[WS] '{data.get('type')}' failed: {type(e).__name__}: {e}")
                        traceback.print_exception(type(e), e, e.__traceback__)
                elif msg.type == web.WSMsgType.ERROR:
                    print(f"WebSocket error: {ws.exception()}")
        except (ConnectionError, RuntimeError) as e:
            print(f"[WS] Connection lost: {e or type(e).__name__}")
        finally:
            ws.done()
            self.websockets.discard(ws)
            print(f"WebSocket disconnected. Total: {len(self.websockets)}")

        return ws

    async def _handle_ws_message(self, ws: web.WebSocketResponse, data: dict[str, object]) -> None:
        """Handle incoming WebSocket messages using dispatch pattern."""
        msg_type: object | None = data.get("type")
        if not msg_type:
            return
        if msg_type != "frontend_highlight":  # the display's own chatter
            self.last_activity = time.monotonic()

        # Message type to handler dispatch
        handlers: dict[str, object] = {
            "script": self._on_script_message,
            "settings": self._on_settings_message,
            "reset": self._on_reset_message,
            "jump_to": self._on_jump_to_message,
            "save_config": self._on_save_config_message,
            "frontend_highlight": self._on_frontend_highlight_message,
            "load_sample": self._on_load_sample_message,
            "restore_script": self._on_restore_script_message,
            "copy_script": self._on_copy_script_message,
            "refresh_scripts": self._on_refresh_scripts_message,
            "reload_script": self._on_reload_script_message,
            "toggle_transcript": self._on_toggle_transcript_message,
            "set_audio_device": self._on_set_audio_device_message,
            "get_transcription_models": self._on_get_transcription_models,
            "here": self._on_here_message,
            "set_transcription_config": self._on_set_transcription_config,
            "check_model_downloaded": self._on_check_model_downloaded,
            "download_model": self._on_download_model,
            "start_prompting": self._on_start_prompting_message,
            "start_freestyle": self._on_start_freestyle_message,
            "stop_freestyle": self._on_stop_freestyle_message,
            "freestyle_mark": self._on_freestyle_mark_message,
            "keep_on": self._on_keep_on_message,
            "stop_cameras": self._on_stop_cameras_message,
            "stop_prompting": self._on_stop_prompting_message,
            "pause": self._on_pause_message,
            "update_tracking_settings": self._on_update_tracking_settings_message,
            "new_take": self._on_new_take_message,
            "redo": self._on_redo_message,
            "mark_take": self._on_mark_take_message,
            "trim_take": self._on_trim_take_message,
            "flag_take": self._on_flag_take_message,
            "use_take": self._on_use_take_message,
            "new_script": self._on_new_script_message,
            "new_folder": self._on_new_folder_message,
            "rename_folder": self._on_rename_folder_message,
            "delete_folder": self._on_delete_folder_message,
            "move_script": self._on_move_script_message,
            "start_redos": self._on_start_redos_message,
            "open_recording": self._on_open_recording_message,
            "delete_recording": self._on_delete_recording_message,
            "new_recording": self._on_new_recording_message,
            "save_script_as": self._on_save_script_as_message,
            "rename_script": self._on_rename_script_message,
            "delete_script": self._on_delete_script_message,
            "get_takes": self._on_get_takes_message,
            "review_play": self._on_review_play_message,
            "review_stop": self._on_review_stop_message,
            "delete_line": self._on_delete_line_message,
        }

        handler: object | None = handlers.get(
            msg_type)  # type: ignore[arg-type]
        if handler:
            await handler(ws, data)  # type: ignore[operator]
        else:
            logger.warning("Unhandled WebSocket message: %s", msg_type)

    async def _on_script_message(self, _ws: web.WebSocketResponse, data: dict[str, object]) -> None:
        """Handle script update message."""
        text = str(data.get("text", ""))
        if text == self.script_text and self.parsed_script is not None:
            return  # nothing changed (e.g. editor autosave echo)
        self.script_text = text
        if "saveTranscript" in data:
            self.start_transcript_on_script = bool(data.get("saveTranscript", False))
        # An edit is kept: in the script's own file if it is one saved here,
        # else as a new saved script (Drive scripts and samples stay as they are)
        listing = self._autosave(text)
        await self._render_and_broadcast_script()
        if listing:
            await self._scripts_changed()

    async def _on_settings_message(
        self,
        _ws: web.WebSocketResponse,
        data: dict[str, object]
    ) -> None:
        """Handle settings update message."""
        settings_update = data.get("settings", {})
        self.settings.update(settings_update)  # type: ignore
        await self.broadcast({
            "type": "settings_updated",
            "settings": self.settings
        })

    async def _on_reset_message(self, _ws: web.WebSocketResponse, _data: dict[str, object]) -> None:
        """Handle reset message."""
        await self.broadcast({"type": "reset"})
        self.reset_requested = True
        self.loop_wake.set()
        self.line_check.on_manual_jump()
        self.take_log.position = 0

    async def _on_jump_to_message(
        self,
        _ws: web.WebSocketResponse | None,
        data: dict[str, object]
    ) -> None:
        """Handle jump to position message."""
        word_index_raw: object = data.get("wordIndex", 0)
        word_index: int = int(word_index_raw) if isinstance(
            word_index_raw, (int, float, str)) else 0
        await self.broadcast({
            "type": "jump_to",
            "wordIndex": word_index
        })
        self.jump_requested = word_index
        self.loop_wake.set()
        self.line_check.on_manual_jump()
        # So a live edit straight after a jump keeps the reader here
        self.take_log.position = word_index
        # Moved by hand to the last word: the read is over, as if it had been said
        self._end_moved(word_index)

    async def _on_save_config_message(
        self,
        ws: web.WebSocketResponse,
        _data: dict[str, object]
    ) -> None:
        """Handle save config message."""
        try:
            config = load_config()
            config = update_config_display(config, self.settings)
            success = save_config(config)
            await ws.send_json({
                "type": "config_saved",
                "success": success
            })
        except Exception as e:
            await ws.send_json({
                "type": "config_saved",
                "success": False,
                "error": str(e)
            })

    async def _on_frontend_highlight_message(
        self,
        _ws: web.WebSocketResponse,
        data: dict[str, Any]
    ) -> None:
        """Handle frontend highlight debug message."""
        word_index: int = int(data.get(
            "wordIndex", -1)) if isinstance(data.get("wordIndex", -1), (int, float)) else -1
        word: str = str(data.get("word", ""))
        source_line: int = int(data.get(
            "sourceLine", -1)) if isinstance(data.get("sourceLine", -1), (int, float)) else -1
        source_offset: int = int(data.get(
            "sourceOffset", -1)) if isinstance(data.get("sourceOffset", -1), (int, float)) else -1
        server_word_index: int = int(data.get("serverWordIndex", -1)) if isinstance(
            data.get("serverWordIndex", -1), (int, float)) else -1
        debug_log.log_frontend_word(
            word_index, word, source_line, source_offset)
        debug_log.log_frontend_server_data(
            server_word_index, source_line, source_offset)

    async def _on_load_sample_message(
        self,
        _ws: web.WebSocketResponse,
        data: dict[str, object]
    ) -> None:
        """Handle load sample script message."""
        filename: str = str(data.get("filename", ""))
        source: str = str(data.get("source", "samples"))
        content: str | None = self._load_sample_script(filename, source)
        if content is not None:
            await self._open_script(content, filename, source)

    async def _on_reload_script_message(
        self,
        _ws: web.WebSocketResponse,
        _data: dict[str, object]
    ) -> None:
        """Handle reload script from disk message."""
        if not self.loaded_script_filename or not self.loaded_script_source:
            return
        content: str | None = self._load_sample_script(
            self.loaded_script_filename, self.loaded_script_source
        )
        if content is not None:
            self.script_text = content
            await self._render_and_broadcast_script()

    async def _on_refresh_scripts_message(
        self,
        ws: web.WebSocketResponse,
        _data: dict[str, object]
    ) -> None:
        """Handle refresh scripts list message: the list as it is, at once, while Google Drive is asked."""
        if self.drive is not None and self.drive_task is None:
            self.drive_task = asyncio.create_task(self._drive_check())
        # Reload the scripts list from disk
        scripts = self._get_sample_scripts()
        # Send updated list back to the requesting client
        await ws.send_json({
            "type": "scripts_refreshed",
            "samples": scripts
        })

    def drive_watch(self) -> set[str]:
        """Scripts the Drive sync should check often: the one on screen."""
        if self.loaded_script_source == "extras" and self.loaded_script_filename:
            return {self.loaded_script_filename}
        return set()

    def drive_busy(self) -> bool:
        """True while prompting or within 15 minutes of someone using a control."""
        return self.is_prompting or time.monotonic() - self.last_activity < 15 * 60

    async def on_scripts_changed(self, changed: set[str], listing_changed: bool) -> None:
        """
        React to scripts changing on disk (e.g. edited in Google Drive).

        If the script on screen is one of them it is reloaded straight away;
        while prompting the reader keeps their place, as with the live
        editor. If scripts were added or removed every client's list is
        refreshed.
        """
        if (self.loaded_script_source == "extras"
                and self.loaded_script_filename in changed):
            content = self._load_sample_script(self.loaded_script_filename, "extras")
            if content is not None and content != self.script_text:
                self.script_text = content
                logger.info("Script %s changed on disk: reloaded", self.loaded_script_filename)
                await self._render_and_broadcast_script()
        if listing_changed:
            await self.broadcast({
                "type": "scripts_refreshed",
                "samples": self._get_sample_scripts(),
            })

    async def _on_toggle_transcript_message(
        self,
        _ws: web.WebSocketResponse,
        data: dict[str, object]
    ) -> None:
        """Handle toggle transcript message."""
        self.transcript_toggle_requested = bool(data.get("enable", False))

    async def _on_set_audio_device_message(
        self,
        ws: web.WebSocketResponse,
        data: dict[str, object]
    ) -> None:
        """Handle set audio device message."""
        device_index: object | None = data.get("deviceIndex")
        try:
            config = load_config()
            config["audio_device"] = device_index  # type: ignore
            # Remembered by name too: the number changes when USB devices come and go
            config["audio_device_name"] = device_name(  # type: ignore[typeddict-unknown-key]
                self._int_or_none(device_index))
            if "channel" in data:
                config["audio_channel"] = self._int_or_none(data.get("channel"))
            if save_config(config):
                self.apply_requested.add("audio")
                update = {
                    "type": "audio_device_updated",
                    "success": True,
                    "deviceIndex": device_index,
                    "channel": config.get("audio_channel"),
                }
                await self.broadcast(update)
            else:
                await ws.send_json({
                    "type": "audio_device_updated",
                    "success": False,
                    "error": "Failed to save config"
                })
        except Exception as e:
            await ws.send_json({
                "type": "audio_device_updated",
                "success": False,
                "error": str(e)
            })

    async def _on_get_transcription_models(
        self,
        ws: web.WebSocketResponse,
        _data: dict[str, object]
    ) -> None:
        """Handle get transcription models message."""
        try:
            models = get_all_available_models()
            await ws.send_json({
                "type": "transcription_models",
                "models": [
                    {
                        "id": m.id,
                        "name": m.name,
                        "provider": m.provider,
                        "sizeMb": m.size_mb,
                        "description": m.description,
                    }
                    for m in models
                ]
            })
        except Exception as e:
            logger.error("Error getting transcription models: %s", e)
            await ws.send_json({
                "type": "transcription_models",
                "models": [],
                "error": str(e)
            })

    async def _on_set_transcription_config(
        self,
        ws: web.WebSocketResponse,
        data: dict[str, object]
    ) -> None:
        """Handle set transcription config message."""
        provider: str = str(data.get("provider", "vosk"))
        model_id: str = str(data.get("modelId", "vosk-en-us-small"))

        try:
            config = load_config()
            config["transcription"]["provider"] = provider
            config["transcription"]["model_id"] = model_id
            config["transcription"]["model_path"] = None

            if save_config(config):
                self.apply_requested.add("transcription")
                await self.broadcast({
                    "type": "transcription_config_updated",
                    "success": True,
                    "message": ("Loading new model…" if self.is_prompting
                                else "Saved. Used next time you start prompting.")
                })
            else:
                await ws.send_json({
                    "type": "transcription_config_updated",
                    "success": False,
                    "error": "Failed to save config"
                })
        except Exception as e:
            logger.error("Error setting transcription config: %s", e)
            await ws.send_json({
                "type": "transcription_config_updated",
                "success": False,
                "error": str(e)
            })

    async def _on_check_model_downloaded(
        self,
        ws: web.WebSocketResponse,
        data: dict[str, object]
    ) -> None:
        """Handle check model downloaded message."""
        provider: str = str(data.get("provider", "vosk"))
        model_id: str = str(data.get("modelId", ""))

        try:
            downloaded = is_model_downloaded(provider, model_id)
            await ws.send_json({
                "type": "model_download_status",
                "provider": provider,
                "modelId": model_id,
                "downloaded": downloaded
            })
        except Exception as e:
            logger.error("Error checking model download status: %s", e)
            await ws.send_json({
                "type": "model_download_status",
                "provider": provider,
                "modelId": model_id,
                "downloaded": False,
                "error": str(e)
            })

    async def _on_download_model(
        self,
        ws: web.WebSocketResponse,
        data: dict[str, object]
    ) -> None:
        """Handle download model message with progress updates."""
        provider: str = str(data.get("provider", "vosk"))
        model_id: str = str(data.get("modelId", ""))

        try:
            # Send initial starting message
            await ws.send_json({
                "type": "model_download_progress",
                "provider": provider,
                "modelId": model_id,
                "stage": "starting",
                "percent": 0
            })

            # Create progress callback that sends updates via WebSocket
            async def progress_callback(stage: str, percent: int) -> None:
                await ws.send_json({
                    "type": "model_download_progress",
                    "provider": provider,
                    "modelId": model_id,
                    "stage": stage,
                    "percent": percent
                })

            # Run download in executor to avoid blocking
            loop = asyncio.get_event_loop()

            def sync_progress_callback(stage: str, percent: int) -> None:
                # Schedule the async callback in the event loop
                asyncio.run_coroutine_threadsafe(
                    progress_callback(stage, percent), loop
                )

            model_path = await loop.run_in_executor(
                None,
                lambda: download_model_with_progress(
                    provider, model_id, sync_progress_callback
                )
            )

            # Send completion message
            await ws.send_json({
                "type": "model_download_complete",
                "provider": provider,
                "modelId": model_id,
                "success": True,
                "path": model_path,
                "message": "Model downloaded successfully. Start prompting to use it."
            })
            # Broadcast to all clients
            await self.broadcast({
                "type": "model_download_complete",
                "provider": provider,
                "modelId": model_id,
                "success": True,
                "message": "Model downloaded successfully. Start prompting to use it."
            })
        except Exception as e:
            logger.error("Error downloading model: %s", e)
            await ws.send_json({
                "type": "model_download_complete",
                "provider": provider,
                "modelId": model_id,
                "success": False,
                "error": str(e)
            })
            # Broadcast to all clients
            await self.broadcast({
                "type": "model_download_complete",
                "provider": provider,
                "modelId": model_id,
                "success": False,
                "error": str(e)
            })

    async def _on_start_prompting_message(
        self,
        ws: web.WebSocketResponse,
        data: dict[str, object]
    ) -> None:
        """Handle start prompting message."""
        if self.free.on:
            return      # a freestyle shoot is recording: it has its own Stop
        await self._review_stop_for_read()          # the mic and the sound out are the read's now
        self.start_prompting_requested = True
        self.loop_wake.set()
        self.is_prompting = True
        # Carry on from where the reader stopped (from the top once the end was reached)
        last = len(self.parsed_script.raw_tokens) - 1 if self.parsed_script else 0
        if self.take_log.position >= last - 1 and self.redos is None:
            self.take_log.position = 0
        self.line_check.start_session()
        self._roll_soon(True)
        print(f"[TAKE] Cut list: {self.line_check.cutlist}")
        # The screens clear the last session's lines
        await self.broadcast({"type": "line_check_state", **self.line_check.state()})
        # Include transcript preference
        self.start_transcript_on_script = bool(data.get("saveTranscript", False))
        self.is_paused = False
        # Every screen follows, so the phone can start the prompter display
        await self.broadcast({"type": "prompting_state", "prompting": True, "paused": False,
                              "wordIndex": self.take_log.position})
        logger.info("Start prompting requested")

    async def _on_stop_prompting_message(
        self,
        _ws: web.WebSocketResponse,
        _data: dict[str, object]
    ) -> None:
        """Handle stop prompting message."""
        if self.free.on:
            await self.free.stop()
            return
        self.stop_prompting_requested = True
        self.loop_wake.set()
        self.is_prompting = False
        self.is_listening = False
        self.is_paused = False
        self._roll_soon(False)
        if self.redos is not None:
            self.redos = None
            await self.broadcast({"type": "redos", "lines": [], "index": 0, "done": True})
        await self.broadcast({"type": "prompting_state", "prompting": False, "paused": False})
        logger.info("Stop prompting requested")

    async def _on_start_freestyle_message(self, _ws: web.WebSocketResponse | None, data: dict[str, object]) -> None:
        await self.free.start("prompter", str(data.get("mode") or "new"), str(data.get("target") or ""))

    async def _on_stop_freestyle_message(self, _ws: web.WebSocketResponse | None, _data: dict[str, object]) -> None:
        await self.free.stop()

    async def _on_keep_on_message(self, _ws: web.WebSocketResponse | None, _data: dict[str, object]) -> None:
        """Not now: the battery is low and the Pi has said it is about to turn itself off."""
        await self.ups.keep_on()

    async def _on_freestyle_mark_message(self, _ws: web.WebSocketResponse | None, data: dict[str, object]) -> None:
        ts = data.get("ts")
        if isinstance(ts, (int, float)) and not isinstance(ts, bool):
            await self.free.mark_wall(ts / 1000.0)      # multicam's Mark, inside the prompter's frame
        else:
            await self.free.mark(data.get("at"))

    async def _on_stop_cameras_message(self, _ws: web.WebSocketResponse | None, _data: dict[str, object]) -> None:
        """Menu in the camera view with cameras rolling and no freestyle shoot: stop them."""
        if self.free.on:
            await self.free.stop()
        elif not self.is_prompting:
            self._roll_soon(False)

    async def listening_started(self) -> None:
        """
        The speech model is loaded and the read can be heard: the screens
        show ON AIR and start their clocks now, not at the press of Start.
        """
        self.is_listening = True
        await self.broadcast({"type": "listening", "microphone": not self.audio_idle()})

    async def stop_prompting(self) -> None:
        """Stop as the Stop button does, for the app itself (the speech model would not load)."""
        await self._on_stop_prompting_message(None, {})  # type: ignore[arg-type]

    async def _on_pause_message(
        self,
        _ws: web.WebSocketResponse,
        data: dict[str, object]
    ) -> None:
        """Freeze or unfreeze the display on every screen (toggles if not given)."""
        paused = data.get("paused")
        self.is_paused = (not self.is_paused) if paused is None else bool(paused)
        await self.broadcast({"type": "paused", "paused": self.is_paused})

    def _loaded_script_info(self) -> dict[str, str] | None:
        """Which script file is on screen (None for a pasted or edited script)."""
        if not self.loaded_script_filename:
            return None
        return {"filename": self.loaded_script_filename,
                "source": self.loaded_script_source or "samples"}

    async def _on_update_tracking_settings_message(
        self,
        ws: web.WebSocketResponse,
        data: dict[str, object]
    ) -> None:
        """Handle update tracking settings message (requires tracker reload)."""
        try:
            # Update tracking configuration
            config = load_config()
            if "skipHeaders" in data:
                config["tracking"]["skip_headers"] = bool(data["skipHeaders"])
                # Also update display settings to keep UI in sync
                config["display"]["skipHeaders"] = bool(data["skipHeaders"])
                self.settings["skipHeaders"] = bool(data["skipHeaders"])
            if "restrictVocabulary" in data:
                config["tracking"]["restrict_vocabulary"] = bool(data["restrictVocabulary"])

            # Save configuration
            if save_config(config):
                self.apply_requested.add("tracking")
                await self.broadcast({
                    "type": "tracking_settings_updated",
                    "success": True,
                    "message": "Tracking settings applied.",
                    "tracking": config["tracking"],
                })
            else:
                await ws.send_json({
                    "type": "tracking_settings_updated",
                    "success": False,
                    "error": "Failed to save config"
                })
        except Exception as e:
            logger.error("Error updating tracking settings: %s", e)
            await ws.send_json({
                "type": "tracking_settings_updated",
                "success": False,
                "error": str(e)
            })

    async def _render_and_broadcast_script(self) -> None:
        """
        Render script to HTML and broadcast to all clients.

        While prompting, the reader's position is carried across the edit:
        the old and new scripts are compared word by word and the current
        word is mapped to its place in the new script.
        """
        old_script = self.parsed_script
        self.script_html, self.total_words, self.parsed_script = render_script_with_word_indices(
            self.script_text
        )
        word_index: int | None = None
        # The place in the script is carried across an edit: in a read, and
        # also when the script is only up to be looked through, part way down
        if (old_script is not None and self.parsed_script is not None
                and (self.is_prompting or self.take_log.position > 0)):
            word_index = remap_index(
                [t.text for t in old_script.raw_tokens],
                [t.text for t in self.parsed_script.raw_tokens],
                self.take_log.position,
            )
            self.take_log.position = word_index
            if self.is_prompting:
                self.script_position_hint = word_index
                self.take_log.note("script edited")
        self._update_take_script()
        takes_moved = self.line_check.set_script(self.parsed_script, self.script_text)
        await self.broadcast({
            "type": "script_updated",
            "script": self.script_text,
            "scriptHtml": self.script_html,
            "totalWords": self.total_words,
            "wordIndex": word_index,
            "loadedScript": self._loaded_script_info(),
        })
        if takes_moved or self.line_check.results:
            # The takes followed their lines through the edit, and a line
            # added among them wants reading
            await self.broadcast({"type": "line_check_state", **self.line_check.state()})

    async def _handle_script_upload(self, request: web.Request) -> web.Response:
        """Handle script upload via POST."""
        data: dict[str, object] = await request.json()
        self.script_text = str(data.get("text", ""))
        await self._render_and_broadcast_script()
        return web.json_response({"status": "ok"})

    async def _handle_settings(self, request: web.Request) -> web.Response:
        """Handle settings update via POST."""
        data = await request.json()
        self.settings.update(data)
        await self.broadcast({
            "type": "settings_updated",
            "settings": self.settings
        })
        return web.json_response({"status": "ok", "settings": self.settings})

    async def _handle_get_settings(self, request: web.Request) -> web.Response:
        """Get current settings."""
        return web.json_response(self.settings)

    async def _handle_save_config(self, request: web.Request) -> web.Response:
        """Save current settings to config file."""
        try:
            config = load_config()
            config = update_config_display(config, self.settings)
            if save_config(config):
                return web.json_response({"status": "ok", "message": "Settings saved"})
            else:
                return web.json_response(
                    {"status": "error", "message": "Failed to save config"},
                    status=500
                )
        except Exception as e:
            return web.json_response(
                {"status": "error", "message": str(e)},
                status=500
            )

    async def _handle_get_audio_devices(self, request: web.Request) -> web.Response:
        """
        Audio inputs, looked for afresh when no input is open (so a mic
        plugged in since start-up shows), with the chosen one found by name.
        """
        try:
            # On the event loop's thread, like every other PortAudio call,
            # so a rescan can never overlap a mic being opened
            paired = await self._paired_sound()
            if self.audio_idle():
                # Each paired Bluetooth headset or mic is an input (see monitor.py): written before looking
                await self._write_sound(paired)
                rescan_devices()
            device_list = input_devices()
            for device in device_list:
                device["label"] = input_label(device["name"], paired)
                if device["label"] != device["name"]:
                    device["channels"] = 1      # a Bluetooth mic is mono; its plug would offer a hundred
            config = load_config()
            name = config.get("audio_device_name")
            index = config.get("audio_device")
            if name:
                selected = find_input(name, device_list)
            else:
                selected = index if any(d["index"] == index for d in device_list) else None
            return web.json_response({
                "status": "ok",
                "devices": device_list,
                "selected": selected,
                "selectedName": name,
                # The chosen mic is unplugged
                "missing": bool(name) and selected is None,
            })
        except Exception as e:
            return web.json_response(
                {"status": "error", "message": str(e)},
                status=500
            )

    # ------------------------------------------------------------------ takes

    def _update_take_script(self) -> None:
        """Give the take log the script's display words for excerpts."""
        words = [t.text for t in self.parsed_script.raw_tokens] if self.parsed_script else []
        self.take_log.set_script(words, self.loaded_script_filename or "pasted script")

    async def broadcast_takes(self, event: dict[str, object] | None = None) -> None:
        """Send the take list (and optionally what just happened) to clients."""
        message: dict[str, object] = {"type": "takes", **self.take_log.state()}
        if event:
            message["event"] = event
        await self.broadcast(message)

    @staticmethod
    def _int_or_none(value: object) -> int | None:
        if isinstance(value, bool):
            return None
        if isinstance(value, (int, float)):
            return int(value)
        if isinstance(value, str) and value.strip().lstrip("-").isdigit():
            return int(value)
        return None

    async def _on_new_take_message(
        self, _ws: web.WebSocketResponse, _data: dict[str, object]
    ) -> None:
        """Takes are automatic now. Kept so an old page's button does no harm."""

    async def _on_redo_message(
        self, ws: web.WebSocketResponse, data: dict[str, object]
    ) -> None:
        """
        Go back to a word (the start of a sentence) to read it again. The
        read that follows is logged as the next take of that line.
        """
        word_index = self._int_or_none(data.get("wordIndex"))
        if word_index is None:
            return
        await self._on_jump_to_message(ws, {"wordIndex": word_index})

    async def _on_use_take_message(self, _ws: web.WebSocketResponse | None, data: dict[str, object]) -> None:
        """Pick which take of a line is used, from the script in the remote."""
        if await self.line_check.use(data.get("id")) is not None:
            await self.broadcast({"type": "line_check_state", **self.line_check.state()})

    async def _on_flag_take_message(self, _ws: web.WebSocketResponse | None, data: dict[str, object]) -> None:
        """Flag a take for redoing, from the script in the remote (or take the flag off)."""
        await self.line_check.flag(data.get("id"), bool(data.get("redo", True)))

    # ----------------------------------------------------------------- redos
    # The lines that want another go, read one after the other in one run:
    # the prompter goes to the first, and as each is finished to the next,
    # then stops. Each new take replaces the old one in its place.

    async def _on_start_redos_message(self, ws: web.WebSocketResponse | None, data: dict[str, object]) -> None:
        check = self.line_check
        lines = check.redo_lines()
        if not lines or self.is_prompting or check.stale:
            return
        self.redos, self.redo_at = lines, 0
        self._redo_since = time.monotonic()
        self.take_log.position = check.sentences[lines[0]].first_raw
        await self._on_start_prompting_message(ws, data)
        await self.broadcast({"type": "redos", "lines": lines, "index": 0, "done": False})

    def _end_moved(self, word_index: int) -> None:
        """The reader is on the last word of the script: that is the end of the read."""
        sentences = self.line_check.sentences
        if (not self.is_prompting or self.is_paused or self.redos is not None or self._end_task is not None
                or not sentences or word_index < sentences[-1].last_raw):
            return
        self._end_task = asyncio.ensure_future(self._end_reached(sentences[-1].last_raw))

    async def _end_reached(self, last: int) -> None:
        try:
            await asyncio.sleep(self.end_pause)     # the last word is still being said
            if not self.is_prompting or self.is_paused or self.take_log.position < last:
                return                              # they went back, or stopped it themselves
            await self._on_stop_prompting_message(None, {})
            # The remotes offer to play the whole read back
            await self.broadcast({"type": "finished"})
        finally:
            self._end_task = None

    def _redo_moved(self, word_index: int) -> None:
        """The reader reached the end of the line being redone: on to the next."""
        if self.redos is None or self._redo_task is not None:
            return
        sentences = self.line_check.sentences
        line = self.redos[self.redo_at]
        if line >= len(sentences) or word_index < sentences[line].last_raw:
            return
        if time.monotonic() - self._redo_since < self.redo_pause:
            return      # only just arrived (a one-word line is on its last word from the start)
        self._redo_task = asyncio.ensure_future(self._redo_next())

    async def _redo_next(self) -> None:
        try:
            await asyncio.sleep(self.redo_pause)    # the last word is still being said
            if self.redos is None:
                return
            check = self.line_check
            check.finish_line()
            self.redo_at += 1
            if self.redo_at >= len(self.redos) or self.redos[self.redo_at] >= len(check.sentences):
                await asyncio.sleep(self.redo_pause)
                await self._on_stop_prompting_message(None, {})
                return
            await self._on_jump_to_message(
                None, {"wordIndex": check.sentences[self.redos[self.redo_at]].first_raw})
            self._redo_since = time.monotonic()
            await self.broadcast({"type": "redos", "lines": self.redos, "index": self.redo_at, "done": False})
        finally:
            self._redo_task = None

    async def _on_trim_take_message(self, _ws: web.WebSocketResponse, data: dict[str, object]) -> None:
        """Words were deleted from a take's transcript in the remote: cut them from it."""
        take, cut = data.get("id"), data.get("cut")
        if isinstance(take, int) and isinstance(cut, list):
            await self.line_check.trim(take, cut)

    async def _on_mark_take_message(
        self, _ws: web.WebSocketResponse, data: dict[str, object]
    ) -> None:
        """
        Rate a take good or no good by hand, overruling its verdict: the
        take with the given id, else the line just read.
        """
        rating = str(data.get("rating", ""))
        if rating not in ("good", "ng"):
            return
        take_id = self._int_or_none(data.get("id"))
        record = await self.line_check.rate(rating, take_id)
        if record is None and take_id is None:
            # Nothing logged yet for the line just read: the rating waits for it
            await self.broadcast({"type": "line_rated", "line": None, "rating": rating})

    async def _on_get_takes_message(
        self, ws: web.WebSocketResponse, _data: dict[str, object]
    ) -> None:
        """Send the take list to one client."""
        await ws.send_json({"type": "takes", **self.take_log.state()})

    # What can change which lines want a retake: after any of these the screens are told afresh, if it did
    RETAKES_AFTER = frozenset({"line_check_state", "line_verdict", "line_updated", "line_rated", "redos",
                               "prompting_state", "script_updated"})

    def _retakes(self) -> dict[str, Any]:
        """
        For the reader, on the prompter screen: the lines that want a
        retake, as spans of words (first, last), shown in red. In a retake
        run they are the lines still to do, the first of them the one to
        read now, with how far through the run it is.
        """
        check = self.line_check
        sentences = check.sentences
        running = self.redos is not None
        if running:
            lines = list((self.redos or [])[self.redo_at:])
        else:
            lines = [] if check.stale else check.redo_lines()
        return {"type": "retakes", "running": running,
                "spans": [[sentences[n].first_raw, sentences[n].last_raw] for n in lines if 0 <= n < len(sentences)],
                "at": self.redo_at + 1 if running else 0,
                "of": len(self.redos or []) if running else len(lines)}

    # ------------------------------------------------ the read played back here

    def _review_started(self) -> None:
        """From the player's thread: the live mic gives way (one player at a time on Bluetooth)."""
        self._monitor_was_on = self.monitor.on
        if self.monitor.on:
            self.monitor.stop()

    def _review_finished(self) -> None:
        loop = self._review_loop
        if self._monitor_was_on and loop is not None and not loop.is_closed():
            self._monitor_was_on = False
            loop.call_soon_threadsafe(lambda: asyncio.ensure_future(self._monitor_back()))

    async def _monitor_back(self) -> None:
        if self.review_player.playing or self.monitor.on:
            return
        found = {o["id"]: o for o in await asyncio.to_thread(sound_outputs, await self._paired_sound())}
        now = playing_to(self.sound_out, list(found.values()))
        self.monitor.start(now["pcm"] if now else "")
        await self.broadcast({"type": "sound", **await self._sound_state()})

    async def _on_review_play_message(self, _ws: web.WebSocketResponse | None, data: dict[str, object]) -> None:
        """
        Play the read on the prompter: from `at` seconds into it, or from
        the start of line `line`. Not while prompting: the mic is in use.
        """
        if self.is_prompting:
            return
        self._review_loop = asyncio.get_running_loop()
        check = self.line_check
        pieces = await asyncio.to_thread(lambda: pieces_from(check.timeline(), check.audio_file))
        at: float = 0.0
        take_id = self._int_or_none(data.get("id"))
        if take_id is not None:
            # One take on its own, whichever it is: from just before its first word to its end
            pieces = await asyncio.to_thread(self._take_piece, take_id)
            if not pieces:
                await self.broadcast({"type": "review_player", **self.review_player.state(),
                                      "problem": "That take's sound was not kept"})
                return
        line = self._int_or_none(data.get("line")) if take_id is None else None
        if line is not None:
            first = next((p for p in pieces if p["sentence"] == line), None)
            if first is None:
                await self.broadcast({"type": "review_player", **self.review_player.state(),
                                      "problem": "That line has no take to hear"})
                return
            at = first["at"]
        else:
            with contextlib.suppress(TypeError, ValueError):
                at = float(data.get("at") or 0)     # type: ignore[arg-type]
        if not await asyncio.to_thread(self.review_player.play, pieces, at):
            await self.broadcast({"type": "review_player", **self.review_player.state(),
                                  "problem": "No sound was kept of this read"})
            return
        if self._review_task is None or self._review_task.done():
            self._review_task = asyncio.create_task(self._review_follow())

    async def _review_stop_for_read(self) -> None:
        if self.review_player.playing:
            await asyncio.to_thread(self.review_player.stop)

    def _take_piece(self, take_id: int) -> list[dict[str, Any]]:
        from .linecheck import public
        from .wavs import wav_info
        check = self.line_check
        record = next((r for r in check.results if r["id"] == take_id), None)
        path = check.audio_file(take_id) if record else None
        if record is None or path is None:
            return []
        try:
            seconds = wav_info(path)[1]
        except (OSError, ValueError):
            return []
        start = min(float(public(record).get("audioFrom") or 0), max(0.0, seconds - 0.1))
        wall = check.file_wall(record)
        return [{"path": path, "id": take_id, "sentence": record["sentence"], "from": start,
                 "length": round(seconds - start, 3), "at": 0.0, "take": True,
                 "wall": round(wall + start, 3) if wall is not None else None}]

    async def _on_review_stop_message(self, _ws: web.WebSocketResponse | None, _data: dict[str, object]) -> None:
        await asyncio.to_thread(self.review_player.stop)
        await self.broadcast({"type": "review_player", **self.review_player.state()})

    async def _review_follow(self) -> None:
        """Tell the screens how far in it is, five times a second, while it plays."""
        await asyncio.sleep(0.1)
        while self.review_player.playing:
            await self.broadcast({"type": "review_player", **self.review_player.state()})
            await asyncio.sleep(0.2)
        await self.broadcast({"type": "review_player", **self.review_player.state()})

    async def _on_delete_line_message(self, ws: web.WebSocketResponse | None, data: dict[str, object]) -> None:
        """
        Take a line out of the script, from the review. Its takes are kept,
        retired, as with any edit that drops a line (LineCheck.set_script).
        """
        from .script_diff import remove_line
        index = self._int_or_none(data.get("line"))
        sentences = self.line_check.sentences
        if index is None or not 0 <= index < len(sentences) or self.is_prompting:
            return
        near = index / max(1, len(sentences) - 1)
        text = remove_line(self.script_text, sentences[index].text, near)
        if text is None or not text.strip():
            await self.broadcast({"type": "error", "message": "Couldn't find that line in the script to take it out"})
            return
        await asyncio.to_thread(self.review_player.stop)
        await self._on_script_message(ws, {"text": text})       # type: ignore[arg-type]

    def _review(self) -> dict[str, Any]:
        """
        For the reader, on the prompter screen once the read has stopped:
        every line of the script and how it stands. A line whose accurate
        words are in comes with them as they were said (less anything cut
        from the take), shown in blue; a line that wants a retake is red.
        """
        check = self.line_check
        lines: list[dict[str, Any]] = []
        if not check.stale and check.results:
            redo = set(check.redo_lines())
            by_line = {line["sentence"]: line for line in check.lines() if not line["retired"]}
            read = {k: line["best"] for k, line in by_line.items()}
            for sentence in check.sentences:
                best = read.get(sentence.index)
                said = ""
                if best and best.get("online") == "done" and best.get("heard"):
                    words = str(best["heard"]).split()
                    cut = set(best.get("cut") or []) if len(words) == len(best.get("words") or []) else set()
                    said = " ".join(word for n, word in enumerate(words) if n not in cut)
                state = "retake" if sentence.index in redo else "read" if best else "unread"
                line = by_line.get(sentence.index)
                takes = [t for t in (line["takes"] if line else []) if not t.get("falseStart")]
                lines.append({"text": sentence.text, "said": said, "state": state, "line": sentence.index,
                              "id": best["id"] if best else None, "redo": bool(best and best.get("redo")),
                              "rating": (best or {}).get("rating") or "",
                              "take": takes.index(best) + 1 if best in takes else 0, "takes": len(takes),
                              "ids": [t["id"] for t in takes],
                              # Every take of it, for "All takes": heard one at a time, and one chosen
                              "takeList": [{"id": t["id"], "n": n, "rating": t.get("rating") or "",
                                            "seconds": round(float(t.get("duration") or 0), 1),
                                            "said": " ".join(str(t.get("heard") or "").split()[:24]),
                                            "audio": bool(t.get("audio"))}
                                           for n, t in enumerate(takes, start=1)]})
        return {"type": "review", "lines": lines}

    async def broadcast(self, message: dict[str, object]) -> None:
        """Send a message to all connected WebSocket clients."""
        if not self.websockets:
            return

        # A copy: screens join and leave while this runs. Sending only puts
        # the message in each screen's own line (see Screen), so no screen
        # can hold this up.
        dead: set[web.WebSocketResponse] = set()
        for ws in list(self.websockets):
            try:
                await ws.send_json(message)
            except (ConnectionError, ConnectionResetError, RuntimeError) as e:
                print(f"Error sending to WebSocket: {e}")
                dead.add(ws)

        self.websockets -= dead
        if message.get("type") in self.RETAKES_AFTER:
            retakes = self._retakes()
            if retakes != getattr(self, "_retakes_sent", None):
                self._retakes_sent = retakes
                await self.broadcast(retakes)
            review = self._review()
            if review != getattr(self, "_review_sent", None):
                self._review_sent = review
                await self.broadcast(review)

    async def send_transcript_status(self, recording: bool, file: str | None = None) -> None:
        """Send transcript recording status to all clients."""
        await self.broadcast({
            "type": "transcript_status",
            "recording": recording,
            "file": str(file) if file else None
        })

    async def send_model_loading_status(self, status: str, provider: str, model_id: str) -> None:
        """Send model loading status to all clients.

        Args:
            status: Either 'loading' or 'ready'
            provider: The transcription provider (e.g., 'vosk', 'sherpa')
            model_id: The model identifier
        """
        await self.broadcast({
            "type": "model_loading_status",
            "status": status,
            "provider": provider,
            "modelId": model_id
        })

    async def send_position(
        self,
        word_index: int,
        line_index: int,
        word_offset: int,
        confidence: float,
        is_backtrack: bool,
        transcript: str = "",
        latency_ms: int | None = None,
    ) -> None:
        """Send position update to all clients."""
        self.take_log.on_position(word_index)
        self.line_check.on_position(word_index, is_backtrack)
        self._redo_moved(word_index)
        self._end_moved(word_index)
        if is_backtrack:
            logger.warning(
                "[SERVER BROADCAST] Sending isBacktrack=True to %d client(s), "
                "wordIndex=%d, lineIndex=%d",
                len(self.websockets), word_index, line_index
            )
        await self.broadcast({
            "type": "position",
            "wordIndex": word_index,
            "lineIndex": line_index,
            "wordOffset": word_offset,
            "confidence": confidence,
            "isBacktrack": is_backtrack,
            "transcript": transcript,
            "latencyMs": latency_ms,
        })

    async def start(self) -> None:
        """Start the web server."""
        start_time = time.time()
        print(f"[SERVER] Starting web server setup at {start_time}")

        self.line_check.write_in_thread = True      # the log is pushed to the drive off the main loop
        self.pipeline.start()
        self.footage.start()
        self.runner = web.AppRunner(self.app)
        setup_start = time.time()
        await self.runner.setup()
        print(f"[SERVER] runner.setup() took {time.time() - setup_start:.3f}s")

        site_create_start = time.time()
        site: web.TCPSite = web.TCPSite(self.runner, self.host, self.port)
        print(
            f"[SERVER] TCPSite created in {time.time() - site_create_start:.3f}s")

        site_start_time = time.time()
        await site.start()
        print(
            f"[SERVER] site.start() took {time.time() - site_start_time:.3f}s")
        print(
            f"[SERVER] Total server start time: {time.time() - start_time:.3f}s")
        print(f"Web server running at http://{self.host}:{self.port}")
        if self.gate:
            # Local only: Tailscale Funnel carries it to the internet
            public = web.TCPSite(self.runner, "127.0.0.1", self.gate.port)
            await public.start()
            print(f"PIN entrance on http://127.0.0.1:{self.gate.port} (for Tailscale Funnel)")

        await self._recorder_restart()

        if self.ups_task is None and (self.power.available or Board.present()):
            self.ups_task = asyncio.create_task(self.ups.run())
        if self.updates_task is None and self.updates.launched:
            self.updates_task = asyncio.create_task(self.updates.run())
        if self.sound_task is None and shutil.which("bluealsa-cli"):
            self.sound_task = asyncio.create_task(self._sound_watch())
        self._battery_start()
        if self.net_task is None and self.net.available:
            self.net_task = asyncio.create_task(self.net.run())

        # Give event loop a moment to start accepting connections
        print("[SERVER] Yielding to event loop...")
        await asyncio.sleep(0.1)
        print(f"[SERVER] Server should be fully ready now at {time.time()}")

    async def stop(self) -> None:
        """Stop the web server."""
        # Close all WebSocket connections
        for ws in list(self.websockets):
            with contextlib.suppress(Exception):
                await ws.close()
        self.websockets.clear()
        self.monitor.stop()
        self.review_player.stop()
        self.line_check.settle()            # the last take's log is on the drive before it goes
        await self.footage.stop()
        await self.pipeline.stop()

        if self.updates_task:
            self.updates_task.cancel()
            self.updates_task = None
        if self.ups_task:
            self.ups_task.cancel()
            self.ups_task = None
        if self.sound_task:
            self.sound_task.cancel()
            self.sound_task = None
        if self.battery_task:
            self.battery_task.cancel()
            self.battery_task = None
        if self.net_task:
            self.net_task.cancel()
            self.net_task = None

        if self.runner:
            await self.runner.cleanup()

    def _get_html(self) -> str:
        """Load and return the HTML for the autocue interface from static/index.html."""
        static_dir: Path = Path(__file__).parent / "static"
        html_path: Path = static_dir / "index.html"
        return html_path.read_text(encoding="utf-8")
