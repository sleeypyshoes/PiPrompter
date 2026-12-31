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
import threading
import time
import traceback
from collections import deque
from collections.abc import Callable, Iterator
from html import escape as html_escape
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

import aiohttp
from aiohttp import web
from yarl import URL

from . import (
    __version__,
    copysetup,
    debug_log,
    handover,
    interview,
    multicam_link,
    ownwords,
    podmix,
    projectfolder,
    shoot,
    storage,
    suite,
    takelogs,
    winpad,
)
from . import battery as batteries
from . import director as director_keys
from . import online as online_keys
from . import recorder as recorders
from .assist import Assist, key_of
from .audio import base_name, device_name, find_input, input_devices, rescan_devices
from .bin import Bin
from .bin import Refused as BinRefused
from .camera_access import HERE, OPENS_MULTICAM, CameraAccess, for_a_phone
from .camera_marks import CameraMarks
from .camerapage import CamerasPage
from .carried import EVERY as CARRY_EVERY
from .carried import Carried
from .cleancheck import KINDS, CleanCheck, first_loud, run_sound
from .cleancheck import used as sound_used
from .cleaning import NOISE_LEVELS, NOISE_SAYS, Cleaner, is_clean, level_of, noise_level
from .clearingpage import ClearingPage
from .cloud import CloudError, CloudShoots, Drive, Orders, scripts_to_give, take_scripts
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
from .drive_imports import DriveImports, mark
from .drive_sync import MANIFEST_NAME, DriveSync, load_manifest
from .ending import CHOICES as END_QUIETS
from .ending import Ending
from .enhance import Enhancing, credit_needed, enhanced_path
from .fetching import Fetching
from .fetching import others as fetching_others
from .fetching import there as fetching_there
from .freestyle_run import TWICE, FreestyleRun
from .ftpin import Inbox, addresses, main_address
from .ingest import Footage, rolls
from .interview import Interview
from .linecheck import LineCheck
from .localwords import LocalWords
from .monitor import ADAPTER, Monitor, playing_to
from .monitor import inputs as bluetooth_mics
from .monitor import label as input_label
from .monitor import outputs as sound_outputs
from .monitor import write_default as sound_default
from .mover import STEADY, VOICE, Mover
from .netjobs import NetJobs
from .netwatch import NetWatch
from .online import Online
from .pauses import Pauses
from .pipeline import Pipeline
from .power import Power
from .practice import Practice
from .profiles import Profiles
from .projects import Projects
from .prompter_screens import PrompterScreens, for_a_screen
from .providers import download_model_with_progress, get_all_available_models, is_model_downloaded
from .qr import qr_svg
from .quietmic import QuietMic
from .remote_access import AT_HOME, AT_HOME_MESSAGES, PinGate, make_gate
from .review_player import ReviewPlayer, pieces_from
from .room import Refused as RoomRefused
from .room import Room
from .samples import KINDS as SAMPLE_KINDS
from .samples import SECONDS, STRENGTHS, Samples
from .script_diff import remap_index
from .script_parser import (
    ParsedScript,
    RawToken,
    light_mark,
    parse_script,
    render_markdown,
    strip_camera_marks,
    strip_frontmatter,
)
from .shootfolder import Shoots, called, footage_in, tidy
from .soundcheck import SoundCheck
from .soundpage import Ear, Refused, SoundPage
from .spoken import Spoken
from .syncing import Syncing
from .takes import TakeLog
from .ups import Board, Ups, clock_sure
from .wavs import wav_info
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


SPEAKERS = "prompter"               # what is playing is on this computer's own speakers, not on a page
LONGEST_SCRIPT = 200_000        # letters in a script another app may add: about four hours of reading


def _safe_name(name: str) -> str:
    """A name fit for a file: no path, no characters a disk refuses."""
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", name)
    return re.sub(r"\s+", " ", name).strip(" .")[:60].strip() or "Untitled"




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


def _line_with(text: str, words: list[str], longest: int = 90) -> str:
    """The first line of a script with every one of the words (lower case) in it, without its Markdown, cut to be near the first of them."""
    for raw in text.splitlines():
        line = " ".join(re.sub(r"[*_`#>]+", "", raw).split())
        low = line.casefold()
        if line and all(w in low for w in words):
            if len(line) <= longest:
                return line
            at = max(0, min(low.find(w) for w in words) - 20)
            at = line.rfind(" ", 0, at) + 1 if at else 0
            piece = line[at:at + longest]
            if at + longest < len(line):
                piece = piece.rsplit(" ", 1)[0] + "…"
            return ("…" if at else "") + piece
    return ""


def _script_title(text: str) -> str:
    """A name for a script that has none: its first heading."""
    found = re.search(r"^#{1,6}\s+(.+?)\s*#*\s*$", strip_camera_marks(text or ""), re.MULTILINE)
    return _safe_name(found.group(1)) if found else "Untitled"


NO_SEARCH = "Not while you read: looking for Bluetooth devices could disturb the recording"

CLIPS_WAIT = 10 * 60.0      # seconds after the last clip came that an edit nobody asked for waits for a camera's that hasn't: time to change cards
# What goes by itself once clips are in: (copying them, making the edit, uploading it)
AFTER = {"auto": (True, True, True), "manual": (False, False, False)}
LINES_WAIT = 10 * 60.0      # and that a freestyle's own lines are waited for, before the queue goes on without
OTHERS_WAIT = 60.0          # seconds that "recording" is still believed of another app that has stopped answering
READ_ME = """READ ME FIRST

This folder is one recording from the Autocue prompter, ready to edit.

0. The quick way, on Windows with Premiere Pro: double-click
   "Open in Premiere (Windows).bat". It points the timelines at the media
   wherever you have put this folder, opens the project, and shows you the
   one file to import ("... - Premiere.xml"), which brings in the footage,
   the sound and the timelines in their own bins. The rest of this page is
   for doing it by hand, or in another editor.

1. In Premiere Pro (or Resolve), import one of the two XML files:
     "... - Synced.xml"   every camera clip whole and in step with the prompter's
                          microphone, with a marker on each take.
     "... - Cutdown.xml"  the takes the reader chose, in script order. It is cut only
                          where something was taken out, and the picture also
                          where the live camera was changed.
   They are in the XML folder, if there is one. Each has its subtitles beside it or in Subtitles/.

   The file for Premiere holds every timeline, so it is the only one Premiere needs.
   Until the .bat above has been run, it looks for the media on the prompter and
   not in this folder.

2. The editor will ask once where the media is. Point it at the Footage folder
   (the camera's clips) and it finds the rest. The sound is in Audio/.

3. Which sound is which:
{sounds}
   The edits cut into these files, so either end of any cut can be pulled out
   for a breath or a fade. The camera clips' own sound is the camera's
   microphone: a guide only.

4. With more than one camera, the end of this file says how to choose between them.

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
        self.here = False       # asked for from this computer itself
        self.away = False       # came in by the internet entrance
        self.follows = False    # a phone camera's: it hears the script and the place, and is never listened to
        self.prompter = False   # a phone or tablet that is a prompter (prompter_screens.py)
        self.showing: dict[str, Any] | None = None      # what it says is on it (assist.py)
        self.agent = ""         # the browser it is, in its own words
        self.touch = False      # it is worked with a finger
        self.remote_seen = -99.0        # when a remote last said that it is in view
        self.mended = ""        # the script it was sent again, as it showed another

    async def prepare(self, request: web.BaseRequest) -> Any:
        writer = await super().prepare(request)
        self._line_transport = request.transport
        self._line_task = asyncio.create_task(self._send_all())
        return writer

    async def send_json(self, data: Any, *args: Any, **kwargs: Any) -> None:
        """Put a message in the line. It never waits on the screen."""
        if self.dropped or self.closed:
            raise ConnectionResetError(self.dropped or "the screen has gone")
        if self.follows:
            data = for_a_phone(data)
            if data is None:
                return
        elif self.prompter:
            data = for_a_screen(data)
            if data is None:
                return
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
        self.tell_studio: Callable[[], Any] | None = None      # main.py: where the recordings are kept
        self._redo_task: asyncio.Future[None] | None = None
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
        self.pipeline: Pipeline = Pipeline(self.media_dir, self._jobs_changed, self._recording_now)
        self.pipeline.also = lambda stamp, stage: stage == "clean" and self._cleans_itself(stamp)
        self.pipeline.held = self._not_ready
        self._others_task: asyncio.Task[None] | None = None
        self._lines_since: float | None = None      # since when the open freestyle's lines have been waited for
        self.others_heard = 0.0            # when one last said so itself
        self.others_recording = ""          # another of the suite's apps that is recording now, by its name
        # Each recording's shoot folder: its clips, edit and everything else of it in one place
        # A project template folder put beside the takes is what each shoot folder starts as
        self.shoots: Shoots = Shoots(self.pipeline.jobs, self.media_dir, Path(takes_dir).parent / "template")
        self.shoots.home = self._home_of
        self._keeping_scripts = threading.Lock()
        # Making room takes the sound of old sessions that were sent: never of one with work left, or in the bin or the Archive
        self.line_check.held = lambda: self.pipeline.unfinished() | {s for s in self.pipeline.jobs if self.bin.gone(s)}
        self.line_check.sent = self._sent_whole
        self.line_check.nearly_full = self._nearly_full
        self.line_check.clock_sure = clock_sure
        # Footage copied from a camera or card plugged into the prompter: the ingest stage
        self.footage: Footage = Footage(self.pipeline, self.media_dir, self._footage_changed,
                                        refresh=lambda: self.pipeline.sync(self._recordings_into()),
                                        inbox=Inbox(Path(self.media_dir) / "ftp_inbox"), home=self.shoots.clips)
        self.footage.filed = self._clips_filed
        self._clip_undo: dict[str, Any] | None = None       # the clip last deleted from the list, and what brings it back
        self.footage.own_camera = lambda: next((str(c["id"]) for c in getattr(self.recorder, "cameras", None) or []
                                                    if isinstance(c, dict) and c.get("driver") == "device"), "")
        self.footage.configure(load_config().get("footage"))
        self.footage.moved_on = self._footage_moved_on
        self.pipeline.register("conform", self._conform_work)
        # Every camera and recorder lined up by AnySync, where it is installed: the sync stage
        self.syncing: Syncing = Syncing(self.pipeline, self.shoots.root, self.shoots.clips, self._sound_for_sync)
        self.syncing.configure(load_config().get("syncing"))
        self.syncing.sound_only = self.sound_only
        # A finished recording sent on (Google Drive): the deliver stage
        self.delivery: Delivery = Delivery(self.pipeline, self.footage.target, self._delivery_changed)
        self.remote_seen = 0.0      # when a remote last said it was open and in view
        self.delivery.eased = lambda: time.monotonic() - self.remote_seen < 25
        self.delivery.configure(load_config().get("delivery"))
        self.cloud = Orders(Drive(), lambda: self.delivery.settings["folder"])    # the projects, among this person's devices
        self.cloud_shoots = CloudShoots(self.cloud.drive, lambda: self.delivery.settings["folder"])   # and the recordings not yet edited
        self._cloud_device: tuple[str, str, float] | None = None       # as Studio last named this device, and when
        self._cloud_up: asyncio.Task[None] | None = None
        self.line_check.configure(load_config().get("line_check"))
        # Video (the cameras roll with the read) or audio (sound only): each recording notes which
        self.mode: str = mode_of(load_config().get("mode"))
        self.line_check.mode = self.mode
        self.line_check.master_changed = self._sound_changed
        # Each run's recording made into a clean one beside it: the clean stage
        self.cleaning: Cleaner = Cleaner(self.pipeline, self._masters, self.line_check)
        self.cleaning.configure(load_config().get("cleaning"))
        # And an enhanced one made online, for a recording it is asked for
        self.enhancing: Enhancing = Enhancing(self.pipeline, self._masters, lambda: self.cleaning.settings)
        self._enhance_wanted()
        # Room tone and the sound check (not takes; in the takes folder, not on a drive)
        self.sound_check = SoundCheck(Path(takes_dir) / "soundcheck", Path(takes_dir) / "roomtone.wav", self._sound_check_changed)
        self.sound_check.clean_fn = self._clean_check
        self.sound_check.settings_fn = lambda: self.cleaning.settings
        self.sound_check.enhancer = self.enhancing.service
        self.sound_check.room_kept = self._room_kept
        # The check after each recording: a card on the remote with the run raw, clean and enhanced
        self.clean_check = CleanCheck()
        self.cleaning.on_cleaned = self._run_cleaned
        self.enhancing.on_enhanced = self._runs_enhanced
        # Comparing the strengths on a piece of a recording, before one is chosen
        last = load_config().get("sound_compare_last")
        self.samples_last: str = last if last in SAMPLE_KINDS else "standard"
        self.samples = Samples(Path(takes_dir) / "comparing", self.cleaning, self._masters, self._samples_wait, enhanced_path)
        # Sound profiles: every cleaning setting and a room tone, by place
        self.profiles = Profiles(Path(takes_dir) / "profiles", Path(takes_dir) / "roomtone.wav")
        self.profiles.load(load_config().get("sound_profiles"), self.cleaning.settings)
        self.line_check.profile = self.profiles.current
        self.line_check.master_kept = self._master_kept
        # Controllers, keyboards, clickers and headsets paired over Bluetooth
        self.bluetooth: Bluetooth = Bluetooth()
        self.headset_lost: str = ""             # the headset or speaker that dropped out, until it is back
        self.footage.sound_only = self.sound_only

        # Optional: an accurate transcript of each take from a speech service
        self.online: Online = Online(self.broadcast)
        self.online.configure(load_config().get("online"))
        self.line_check.online = self.online
        self.local_words = LocalWords(self._online_changed)
        # Cameras rolled with the prompter (off unless set up, or the camera of the device this is on)
        config = load_config()
        if recorders.for_our_own_camera(config):
            save_config(config)
            self.line_check.configure(config.get("line_check"))
        self.recorder_settings: dict[str, Any] = dict(config.get("recorder") or {})
        # The multicam engine, a program of its own (multicam_link.py): its page is shown full screen
        self._log_tasks: set[asyncio.Task[None]] = set()       # logs of multicam's takes being fetched
        self.multicam_url = multicam_link.url_of(load_config().get("multicam"))
        # Its pictures beside the sound in the review: off unless asked for, as it is a lot for a Pi
        self.review_pictures: bool = (load_config().get("multicam") or {}).get("review_pictures") is True
        self.recorder: recorders.Recorder = recorders.Off()
        self.recorder_link: Callable[[str], Any] = recorders.BleakLink
        self.free = FreestyleRun(self)              # an unscripted shoot (freestyle_run.py)
        # Which project each script and recording is in (projects.py): labels only, no file is touched
        self.projects_undo: dict[str, tuple[str, Any]] = {}
        self._undo_count = 0
        self._drive_listed: tuple[tuple[str, int, int], dict[str, str]] | None = None
        self.projects = Projects(takes_dir, self._script_roots, self._drive_ids)
        # Which of Google Drive's scripts are in the lists (drive_imports.py); the text the one on screen had when it was
        # put there; and that Drive has changed it since, in the middle of a read
        self.imports = DriveImports(takes_dir)
        self._drive_base = ""
        self.drive_waiting = False
        self._drive_marks: dict[tuple[str, int, int], str] = {}
        self._drive_was: dict[str, str] = dict(self._drive_ids() or {})
        self.line_check.project_of = self.projects.of_recording
        self.line_check.project_for = self._project_for
        self.line_check.film_now = self.projects.filmed_for
        self._opened_by_hand = False        # the recording in hand was picked from the list: it is carried on, whatever part is being filmed
        self.line_check.on_kept = self.projects.put_recording
        self.recorder_busy = False
        self.quit: Callable[[], None] | None = None      # closes the whole program (main.py says how)
        self.own_window = True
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
        self.sounding = ""              # what is playing: a page's id, SPEAKERS, or nothing
        self._sounds_on: web.WebSocketResponse | None = None
        self._review_loop: asyncio.AbstractEventLoop | None = None
        self.sound_out = ""                 # the output chosen: an id from monitor.outputs, "" for the Pi's own
        sound = load_config().get("sound") or {}
        if isinstance(sound, dict):
            self.sound_out = str(sound.get("out") or "")
            with contextlib.suppress(TypeError, ValueError):
                self.monitor.volume = max(10, min(400, int(sound.get("volume") or 100)))
        self.cameras_page = CamerasPage(self, Path(takes_dir) / "camera_tests")     # and the one for the cameras (camerapage.py)
        self.cameras_page.tests.runs = lambda: [run for p in Path(self.media_dir).glob("session_*.json") for run in rolls(p)]
        self.footage.tests = self.cameras_page.tests
        self.quiet_mic = QuietMic(self)     # the last read was quiet: said before the next
        self.sound_page = SoundPage(self)   # the page where all of it is set up (soundpage.py)
        self.pauses = Pauses()              # whether somebody is speaking, for multicam's Auto and the end of a read
        self.ending = Ending(self.pauses)   # and whether it is over
        self.room = Room()                  # a microphone for each of several people, for Studio's podcasts
        self.room_wants = False             # it is about to open them: the prompter lets go of its own
        self._room_task: asyncio.Task[None] | None = None
        self.room_mix: dict[str, Any] = {}  # how the sound-only version is getting on: {folder, state, file?, problem?}
        self._mix_task: asyncio.Task[None] | None = None
        self.ear = Ear()                    # what the mic sounds like, in words
        # The level meter in the remote: wanted while one has asked lately
        self.meter_until = 0.0
        self.interview: Interview | None = None         # the call by link that is on in Studio
        self.lent_until = 0.0           # Studio has the microphone until then (_handle_lend)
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
        self._pages: dict[tuple[str, bool], tuple[int, bytes, bytes]] = {}
        self.stop_prompting_requested: bool = False
        self.is_prompting: bool = False
        # Display frozen (shared by every screen and the phone remote)
        self.is_paused: bool = False
        self.camera_marks = CameraMarks(self)       # [camera: Wide] in the script
        self.mover = Mover(self)            # what moves the script: the voice, or a steady speed
        self.mover.configure(load_config().get("tracking"))     # type: ignore[arg-type]
        self.carried = Carried(self)
        self._carried_task: asyncio.Task[None] | None = None
        self.follower: Any = None           # set by the main loop while it follows the smooth way (follow.py)
        self._pressed_jump = (-9.0, -1)     # the last jump noted, and to where: a held trigger sends many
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
        # What each network device does, chosen on the Network page
        self.network: NetJobs = NetJobs(self.wifi, self.net.clients, Path(takes_dir) / "network.json", self._network_busy)
        self.network.pause = self._pause_uploads
        self.network.changed = self._network_changed
        self.pipeline.held = lambda job: self._not_ready(job) or (self.network.phase == "doing" and job["stages"].get("deliver", {}).get("asked", False))
        self.network_task: asyncio.Task[None] | None = None
        self.net_task: asyncio.Task[None] | None = None
        self.wifi_task: asyncio.Task[None] | None = None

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

        # The Google Drive folder kept in step with (main.py sets it), and scripts just deleted, for Undo
        self.drive: DriveSync | None = None
        self.drive_task: asyncio.Task[None] | None = None
        self.deleted_scripts: dict[str, dict[str, Any]] = {}
        self.copying_out: dict[str, int] = {}       # recordings a computer is taking a file of now

        # PIN-protected entrance for the internet (Tailscale Funnel)
        self.gate: PinGate | None = make_gate(
            remote_access, Path.home() / ".autocue-session-key")
        self.camera_access = CameraAccess(self)     # the phones and computers let in to the cameras without multicam's PIN
        self.prompters = PrompterScreens(self)      # the phones and tablets that are the prompter's screen
        self.app.middlewares.append(same_site_only)
        if self.gate:
            self.app.middlewares.append(self.gate.middleware)
        self.app.middlewares.append(self.camera_access.door)     # after the gate: every page, request and socket
        self.app.middlewares.append(self._log_first)
        self._storage_last: tuple[float, dict[str, Any] | None] = (0.0, None)    # good until, and what was found
        self._storage_look: asyncio.Future[dict[str, Any]] | None = None
        self._storage_count = 0

        self._setup_routes()
        self.bin = Bin(self)                        # what is archived or deleted
        self.clearing_page = ClearingPage(self)     # uploaded sessions cleared off the prompter, and projects backed up
        self.practice = Practice(self)              # "Show me how"
        self.assist = Assist(self)                  # what Studio's connector asks for an AI (assist.py)
        self.assist.mount(self.app.router)
        self.spoken = Spoken(self)                  # "Hey Studio, fresh take"

    def _script_roots(self) -> dict[str, Path | None]:
        return {"saved": self.saved_dir, "extras": self.scripts_folder}

    def _drive_ids(self) -> dict[str, str] | None:
        """Google Drive's own id for each script that came from it, with where it is here (None: not from Drive)."""
        if self.scripts_folder is None:
            return None
        try:
            st = (self.scripts_folder / MANIFEST_NAME).stat()
        except OSError:
            return None
        mark = (str(self.scripts_folder), st.st_mtime_ns, st.st_size)
        if self._drive_listed is None or self._drive_listed[0] != mark:
            listed = {fid: str(e["path"]) for fid, e in load_manifest(self.scripts_folder).items() if isinstance(e, dict) and e.get("path")}
            self._drive_listed = (mark, listed)
        return self._drive_listed[1]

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

        # Those of the configured folder: Google Drive's only once they are imported, the others in the import list
        extras, ids = self._extras(), {path: fid for fid, path in (self._drive_ids() or {}).items()}
        used = self._drive_used() if ids else set()
        projects = getattr(self, "projects", None)
        if projects is not None:
            projects.follow()
            for item in result["saved"] + extras:
                item["project"] = projects.of_script(item)
        importable: list[dict[str, Any]] = []
        gone = {f for f, e in load_manifest(self.scripts_folder).items() if e.get("gone")} if ids and self.scripts_folder else set()
        imports = getattr(self, "imports", None)
        for item in extras:
            fid = ids.get(item["filename"])
            if fid is None:
                result["extras"].append(item)
                continue
            mine = self._drive_mine(fid)
            if fid in used and not mine:
                result["extras"].append({**item, "drive": self._drive_about(fid)})
            if fid in used or fid not in gone:
                project = projects.of_script({"filename": mine, "source": "saved"} if mine else item) if projects is not None and fid in used else ""
                importable.append({"id": fid, "title": item["title"], "path": item["path"], "edited": item["edited"],
                                   "added": fid in used, "project": project})
        result["importable"] = importable
        for item in result["saved"] if imports is not None else []:
            made = imports.of_mine(item["filename"])
            if made:
                item["drive"] = self._drive_about(made)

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

    def _extras(self) -> list[dict[str, Any]]:
        """Every script in the configured folder (including subdirectories), Google Drive's that aren't imported too."""
        found: list[dict[str, Any]] = []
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
                found.append({
                    "name": dir_prefix + f.stem.replace("_", " ").title(),
                    "filename": str(rel_path.as_posix()),
                    "source": "extras", "edited": round(f.stat().st_mtime),
                    # Its folders as they are named (on Google Drive, say), for the ready screen to open one by one
                    "title": f.stem.replace("_", " ").title(), "path": list(rel_path.parent.parts),
                })
        return found

    # ------------------------------------------- Google Drive's scripts (drive_imports.py)

    def _drive_id_of(self, ref: object) -> str | None:
        """Drive's id for a script that came from it."""
        if not isinstance(ref, dict) or ref.get("source") != "extras":
            return None
        return next((fid for fid, path in (self._drive_ids() or {}).items() if path == ref.get("filename")), None)

    def _drive_used(self) -> set[str]:
        """The Drive scripts that are in the lists here."""
        imports = getattr(self, "imports", None)
        if imports is None:
            return set()
        return set(imports.scripts) if imports.settled else set(imports.scripts) | self._drive_found()

    def _drive_found(self) -> set[str]:
        """Those in use before there were imports: in a project, or with a recording."""
        ids = self._drive_ids() or {}
        recorded = {str(r["script"].get("filename")) for r in self.line_check.recordings()
                    if isinstance(r.get("script"), dict) and r["script"].get("source") == "extras"}
        return {fid for fid, path in ids.items() if path in recorded or self.projects.of_script({"filename": path, "source": "extras"})}

    def drive_in_use(self) -> set[str]:
        """The Drive scripts whose copy here stays when they are deleted in Drive: the imported ones, and the one on screen."""
        shown = self._drive_id_of(self._loaded_script_info())
        return self._drive_used() | ({shown} if shown else set())

    def _drive_gone(self, fid: str) -> bool:
        return self.scripts_folder is not None and bool(load_manifest(self.scripts_folder).get(fid, {}).get("gone"))

    def _drive_mine(self, fid: str) -> str:
        """The script of the user's own that stands for a Drive one they edited here ("" if none, or its file has gone)."""
        imports = getattr(self, "imports", None)
        mine = str(imports.scripts.get(fid, {}).get("mine") or "") if imports is not None else ""
        return mine if mine and self._saved_file(mine) else ""

    def _mark_of(self, path: Path | None) -> str:
        """A mark of a script file's text, worked out again only once the file has changed."""
        try:
            assert path is not None
            st = path.stat()
            key = (str(path), st.st_mtime_ns, st.st_size)
            if key not in self._drive_marks:
                if len(self._drive_marks) > 2000:
                    self._drive_marks.clear()
                self._drive_marks[key] = mark(path.read_text(encoding="utf-8"))
            return self._drive_marks[key]
        except (AssertionError, OSError, UnicodeDecodeError):
            return ""

    def _drive_file(self, fid: str) -> Path | None:
        path = (self._drive_ids() or {}).get(fid)
        return self.scripts_folder / path if path and self.scripts_folder is not None else None

    def _drive_about(self, fid: str) -> dict[str, Any]:
        """
        How an imported script stands: when Drive's text last changed here, whether it is gone from Drive, and "state":
        "" (as in Drive), "changed" (edited here) or "both" (edited here, and in Drive since: the user is to choose).
        """
        path, mine = self._drive_file(fid), self._drive_mine(fid)
        try:
            updated = round(path.stat().st_mtime) if path is not None else 0
        except OSError:
            updated = 0
        state = ""
        if mine:
            now, base = self._mark_of(path), self.imports.scripts[fid].get("base")
            state = "both" if now and now != base and now != self._mark_of(self._saved_file(mine)) else "changed"
        return {"id": fid, "filename": (self._drive_ids() or {}).get(fid, ""), "updated": updated, "gone": self._drive_gone(fid), "state": state}

    def _drive_followed(self) -> bool:
        """Scripts renamed or moved in Drive: their recordings, their import and the screen follow them. True if there were any."""
        now = self._drive_ids() or {}
        moved: dict[str, tuple[str, str]] = {}
        for fid, path in now.items():
            entry = self.imports.scripts.get(fid)
            was = str(entry["filename"]) if entry else self._drive_was.get(fid)
            if was and was != path:
                moved[was] = (path, Path(path).stem.replace("_", " ").title())
                if entry:
                    entry["filename"] = path
        self._drive_was = dict(now)
        if not moved:
            return False
        if self.imports.scripts:
            self.imports.save()
        self.line_check.rename_refs(moved)
        if self.loaded_script_source == "extras" and self.loaded_script_filename in moved:
            self._set_loaded(moved[self.loaded_script_filename][0], "extras")
        return True

    def _drive_do(self, do: str, data: dict[str, Any]) -> tuple[bool, tuple[str, Any] | None]:
        """
        What the lists ask about Drive's scripts: import (items: ids, into the project chosen), unimport (out of the lists: it
        stays in Drive), drive_keep (both were edited: go on with mine) or drive_own (it has gone from Drive: a script of the
        user's own from now on). (done, how to undo it).
        """
        ids, fid = self._drive_ids() or {}, str(data.get("id") or "")
        if do == "import":
            items = data.get("items")
            wanted = [str(i.get("id")) for i in items if isinstance(i, dict)][:2000] if isinstance(items, list) else []
            project = self.projects.current
            done = []
            for one in wanted:
                if one in ids and not self._drive_gone(one) and self.imports.add(one, ids[one]):
                    done.append(one)
                    self.projects.put_script({"filename": ids[one], "source": "extras"}, project)
            return bool(done), ("import", done)
        if fid not in ids or fid not in self._drive_used():
            return False, None
        ref = {"filename": ids[fid], "source": "extras"}
        if do == "unimport":
            if self._drive_mine(fid) or self._drive_gone(fid) or (self.is_prompting and self._loaded_script_info() == ref):
                return False, None
            project, held = self.projects.of_script(ref), self.imports.drop(fid)
            if held is None:
                return False, None
            self.projects.put_script(ref, "")
            return True, ("unimport", (fid, held, project))
        if do == "drive_keep":
            entry, was = self.imports.scripts[fid], self.imports.scripts[fid].get("base")
            entry["base"] = self._mark_of(self._drive_file(fid))
            return bool(self._drive_mine(fid)) and self.imports.save(), ("drive_keep", (fid, was))
        return False, None

    def _drive_undo(self, what: str, held: Any) -> bool:
        ids = self._drive_ids() or {}
        if what == "import":
            for fid in held:
                if not self._drive_mine(fid) and self.imports.drop(fid) is not None and fid in ids:     # edited here since: it stays
                    self.projects.put_script({"filename": ids[fid], "source": "extras"}, "")
            return True
        if what == "unimport":
            fid, entry, project = held
            if fid not in ids or not self.imports.restore(fid, entry):
                return False
            return self.projects.put_script({"filename": ids[fid], "source": "extras"}, project if self.projects.get(project) else "")
        fid, was = held
        if fid not in self.imports.scripts:
            return False
        self.imports.scripts[fid]["base"] = was
        return self.imports.save()

    async def _drive_use(self, fid: str) -> bool:
        """
        Back to Drive's text for a script that was edited here. The edited one is kept, as "... (my edit)", with the
        recordings made of it since; those from before the edit are the Drive one's again.
        """
        mine, entry, ids = self._drive_mine(fid), self.imports.scripts.get(fid), self._drive_ids() or {}
        old = self._saved_file(mine) if mine else None
        if old is None or entry is None or fid not in ids:
            return False
        was, ref = self._saved_ref(old), {"filename": ids[fid], "source": "extras"}
        loaded = self._loaded_script_info() == was
        if self.is_prompting and loaded:
            return False
        project = self.projects.of_script(was)
        text = self._load_sample_script(ref["filename"], "extras")
        if text is None:
            return False
        try:
            target = self._new_saved_file(f"{old.stem[:49].rstrip()} (my edit)", old.parent)
            old.rename(target)
        except OSError as e:
            logger.warning("Couldn't put the edited script aside: %s", e)
            return False
        self.line_check.close()
        self.line_check.give_to(entry.get("recordings") or [], was, ref)
        for key in ("mine", "base", "recordings"):
            entry.pop(key, None)
        self.imports.save()
        await self._saved_moved(was, target, parts=ref)
        self.projects.put_script(ref, project)
        if loaded:
            await self._open_script(text, ref["filename"], "extras")
        return True

    async def _drive_own(self, fid: str) -> bool:
        """A script that has gone from Drive becomes one of the user's own, with its project and its recordings."""
        ids = self._drive_ids() or {}
        if fid not in ids or not self._drive_gone(fid) or fid not in self._drive_used():
            return False
        ref = {"filename": ids[fid], "source": "extras"}
        text, loaded = self._load_sample_script(ref["filename"], "extras"), self._loaded_script_info() == ref
        if (self.is_prompting and loaded) or (text is None and not self._drive_mine(fid)):
            return False
        if not self._drive_mine(fid):
            try:
                self.saved_dir.mkdir(parents=True, exist_ok=True)
                target = self._new_saved_file(Path(ref["filename"]).stem)
                target.write_text(str(text), encoding="utf-8", newline="\n")
            except OSError as e:
                logger.warning("Couldn't keep the script: %s", e)
                return False
            new = self._saved_ref(target)
            self.projects.put_script(new, self.projects.of_script(ref))
            self._parts_follow(ref, new)
            self.line_check.rename_ref(ref, new, target.stem)
            if loaded:
                self._set_loaded(new["filename"], "saved")
        self.projects.put_script(ref, "")
        self.imports.drop(fid)
        return True

    async def drive_after_read(self) -> None:
        """What was edited in Drive during a read comes on screen now it is over (and a freestyle's words are in their place)."""
        if not self.drive_waiting or self.is_prompting or self.free.phase in ("transcribing", "tidying"):
            return
        self.drive_waiting = False
        await self._drive_reload()
        await self.on_drive_state()

    async def _drive_reload(self) -> None:
        if self.loaded_script_source != "extras" or not self.loaded_script_filename:
            return
        content = self._load_sample_script(self.loaded_script_filename, "extras")
        if content is not None and content != self.script_text:
            self.script_text, self._drive_base = content, mark(content)
            logger.info("Script %s changed on disk: reloaded", self.loaded_script_filename)
            await self._render_and_broadcast_script()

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

    # What reads the recordings from the drive, and so wants the last take's log to be there
    READS_LOG = ("/recordings", "/recording", "/jobs", "/scripts", "/projects", "/line-check", "/assist/", "/bin", "/clearing", "/footage")
    NO_LOG = ("/assist/sound", "/assist/look", "/assist/settings", "/assist/asks")

    @web.middleware
    async def _log_first(self, request: web.Request, handler: Any) -> web.StreamResponse:
        """
        A request that reads the recordings waits here for a take still being
        written. The reading waited for it on the main loop, up to half a
        minute on a slow card, and nothing was heard or shown meanwhile.
        """
        if request.path.startswith(self.READS_LOG) and not request.path.startswith(self.NO_LOG):
            await self.line_check.settled()
        return await handler(request)

    def _setup_routes(self) -> None:
        """Set up HTTP routes."""
        self.app.router.add_get('/', self._handle_index)
        self.app.router.add_get('/edit', self._handle_editor)
        self.app.router.add_get('/remote', self._handle_remote)
        self.app.router.add_get('/prompter', self._handle_prompter)
        self.app.router.add_get('/tv', self._handle_tv)
        self.app.router.add_get('/tv.js', self._handle_prompter_part)
        self.app.router.add_get('/keep-awake.mp4', self._handle_prompter_part)
        self.app.router.add_get('/prompter.js', self._handle_prompter_part)
        self.app.router.add_get('/prompter-screens.js', self._handle_prompter_part)
        self.app.router.add_get('/studio-home.js', self._handle_prompter_part)
        self.app.router.add_get('/script-folders.js', self._handle_prompter_part)
        self.app.router.add_get('/in-studio.js', self._handle_prompter_part)
        for part in ('/network.js', '/glass.js', '/glass.css', '/studio-pixels.png'):
            self.app.router.add_get(part, self._handle_prompter_part)
        self.app.router.add_get('/fonts/{name}', self._handle_font)
        self.app.router.add_get('/gg/{name}', self._handle_look)
        self.app.router.add_get('/wifi', self._handle_wifi_status)
        self.app.router.add_get('/net', self._handle_net)
        self.app.router.add_post('/wifi/scan', self._handle_wifi_scan)
        self.app.router.add_post('/wifi/connect', self._handle_wifi_connect)
        self.app.router.add_post('/wifi/forget', self._handle_wifi_forget)
        self.app.router.add_post('/wifi/hotspot', self._handle_wifi_hotspot)
        self.app.router.add_get('/network', self._handle_network)
        for do in ('plan', 'try', 'keep', 'back', 'after', 'join'):
            self.app.router.add_post('/network/' + do, self._handle_network_do)
        self.app.router.add_get('/system', self._handle_system_info)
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
        self.app.router.add_get('/api/ping', self._handle_ping)
        self.app.router.add_get('/api/suite', self._handle_suite)
        self.app.router.add_get('/recordings', self._handle_recordings)
        self.app.router.add_get('/jobs', self._handle_jobs)
        self.app.router.add_post('/jobs', self._handle_jobs_ask)
        self.app.router.add_get('/footage', self._handle_footage)
        self.app.router.add_post('/footage', self._handle_footage_save)
        self.app.router.add_post('/footage/eject', self._handle_footage_eject)
        self.app.router.add_post('/footage/clip', self._handle_footage_clip)
        self.app.router.add_post('/footage/wifi', self._handle_footage_wifi)
        self.app.router.add_get('/delivery', self._handle_delivery)
        self.app.router.add_post('/delivery', self._handle_delivery_save)
        self.app.router.add_post('/delivery/client', self._handle_delivery_client)
        self.app.router.add_post('/delivery/signin', self._handle_delivery_signin)
        self.app.router.add_post('/delivery/signout', self._handle_delivery_signout)
        self.app.router.add_get('/media', self._handle_media)
        self.app.router.add_get('/handover', self._handle_handover)
        self.app.router.add_get('/remote-address', self._handle_remote_address)
        self.app.router.add_get('/studio', self._handle_studio)
        self.app.router.add_post('/studio', self._handle_studio)
        self.app.router.add_get('/api/quit', self._handle_quit)
        self.app.router.add_post('/api/quit', self._handle_quit)
        self.app.router.add_post('/api/lend-microphone', self._handle_lend)
        self.app.router.add_post('/api/interview', self._handle_interview)
        self.app.router.add_get('/api/room', self._handle_room)
        self.app.router.add_post('/api/room/{what}', self._handle_room_do)
        self.app.router.add_get('/remote-qr.svg', self._handle_remote_qr)
        self.app.router.add_get(OPENS_MULTICAM, self._handle_open_multicam)
        self.app.router.add_get('/handover/settings', self._handle_handover_settings)
        self.app.router.add_post('/handover/settings', self._handle_handover_save)
        self.app.router.add_get('/handover/file', self._handle_handover_file)
        self.app.router.add_post('/handover/taken', self._handle_handover_taken)
        self.app.router.add_get('/fetch', self._handle_fetch)
        self.app.router.add_post('/fetch', self._handle_fetch)
        self.app.router.add_get('/fetch/others', self._handle_fetch_others)
        self.app.router.add_get('/cloud', self._handle_cloud)
        self.app.router.add_post('/cloud/orders', self._handle_cloud_orders)
        self.app.router.add_post('/copy-setup/give', self._handle_copy_setup)
        self.app.router.add_post('/copy-setup/take', self._handle_copy_setup)
        self.app.router.add_get('/cloud/handover', self._handle_cloud_handover)
        self.app.router.add_get('/cloud/handover/file', self._handle_cloud_file)
        self.app.router.add_post('/cloud/handover/taken', self._handle_cloud_taken)
        self.app.router.add_get('/fetch/there', self._handle_fetch_there)
        self.app.router.add_get('/storage', self._handle_storage)
        self.app.router.add_post('/storage/clear', self._handle_storage_clear)
        self.app.router.add_get('/storage/browse', self._handle_storage_browse)
        self.app.router.add_post('/storage/delete', self._handle_storage_delete)
        self.app.router.add_post('/media', self._handle_media_save)
        self.app.router.add_get('/scripts', self._handle_scripts)
        self.app.router.add_post('/scripts', self._handle_script_add)
        self.app.router.add_post('/scripts/open', self._handle_script_open)
        self.app.router.add_get('/scripts/find', self._handle_script_find)
        self.app.router.add_put('/projects/studio', self._handle_studio_projects)
        self.app.router.add_get('/scripts/download', self._handle_script_download)
        self.app.router.add_get('/recorder', self._handle_recorder)
        self.app.router.add_get('/multicam', self._handle_multicam)
        self.app.router.add_post('/multicam', self._handle_multicam_save)
        self.app.router.add_get('/multicam/lending', self._handle_lending)
        self.app.router.add_post('/multicam/lending', self._handle_lending_answer)
        self.app.router.add_get('/light-marks', self._handle_light_marks)
        self.app.router.add_post('/light-marks/try', self._handle_try_light_mark)
        self.app.router.add_get('/camera-access', self.camera_access.handle_get)
        self.app.router.add_post('/camera-access', self.camera_access.handle_post)
        self.app.router.add_post('/phone/join', self.camera_access.handle_join)
        self.app.router.add_get('/camera-access.js', self._handle_camera_access_script)
        self.app.router.add_get('/add-device.js', self._handle_add_device_script)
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
        self.app.router.add_get('/cameras-page', self._handle_cameras_page)
        self.app.router.add_post('/cameras-page', self._handle_cameras_page_do)
        self.app.router.add_get('/cameras-page.js', self._handle_cameras_page_script)
        self.app.router.add_get('/cameras-page/picture/{id}.jpg', self._handle_cameras_page_picture)
        self.app.router.add_get('/sound-page', self._handle_sound_page)
        self.app.router.add_post('/sound-page', self._handle_sound_page_do)
        self.app.router.add_get('/sound-page.js', self._handle_sound_page_script)
        for name in ('pace.js', 'glide.js', 'motion.js', 'listen.js', 'lent.js'):   # how the script moves, on every screen, and the page round it
            self.app.router.add_get(f'/{name}', self._handle_scroll_script)
        self.app.router.add_get('/profiles', self._handle_profiles)
        self.app.router.add_post('/clean-check', self._handle_clean_check)
        self.app.router.add_get('/recording-sound/{stamp}', self._handle_recording_sound)
        self.app.router.add_get('/recording-sound/{stamp}/credit', self._handle_sound_credit)
        self.app.router.add_get('/sound-samples', self._handle_samples)
        self.app.router.add_post('/sound-samples', self._handle_samples_do)
        self.app.router.add_get(r'/sound-samples/{id:\d{1,9}}/{kind}', self._handle_samples_audio)
        self.app.router.add_post('/recording-sound/{stamp}', self._handle_recording_sound_do)
        self.app.router.add_get(r'/recording-sound/{stamp}/{run:\d{1,3}}/{kind}', self._handle_recording_sound_audio)
        self.app.router.add_get('/sound-pick.js', self._handle_sound_pick_script)
        self.app.router.add_get('/one-sound.js', self._handle_sound_pick_script)
        self.app.router.add_post('/sound/stop', self._handle_stop_sound)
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
        self.app.router.add_post('/online/here', self._handle_accurate_here)
        self.app.router.add_delete('/online/key', self._handle_online_key)
        self.app.router.add_post('/line-check', self._handle_line_check_save)
        self.app.router.add_post('/line-check/key', self._handle_line_check_key)
        self.app.router.add_post('/line-check/tidy', self._handle_tidy)
        self.app.router.add_delete('/line-check/key', self._handle_line_check_key)
        self.app.router.add_get('/ws', self._handle_websocket)
        self.app.router.add_get('/pad', self._handle_pad)
        self.app.router.add_post('/script', self._handle_script_upload)
        self.app.router.add_post('/settings', self._handle_settings)
        self.app.router.add_get('/settings', self._handle_get_settings)
        self.app.router.add_post('/save-config', self._handle_save_config)
        self.app.router.add_get(
            '/audio-devices', self._handle_get_audio_devices)

    async def _handle_ping(self, request: web.Request) -> web.Response:
        """That a prompter is here, for the suite's other apps. Answered to a device that isn't in too, without the process id."""
        way_in = OPENS_MULTICAM if self.host not in HERE and self._multicam_here() else ""      # where nobody else can reach this, there is none
        return web.json_response(suite.ping(not self.camera_access.shut(request), self._busy_with(), way_in, self.own_window), headers={"Cache-Control": "no-store"})

    async def _handle_suite(self, _request: web.Request) -> web.Response:
        """What this app is and can do for the others (suite-app.json)."""
        return web.json_response(suite.manifest(), headers={"Cache-Control": "no-store"})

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
        One of the two big pages, told whether the prompter runs on a Windows
        PC or a Mac (what only a Pi can do is then not offered), and
        gzipped for a browser that takes it: about
        a quarter of the size, which a phone on the hotspot feels. Squeezed
        once and kept until the file changes.
        """
        path = Path(__file__).parent / "static" / name
        changed = path.stat().st_mtime_ns
        # On the prompter's own screen the ready screen is Studio's Home (static/glass.js)
        glass = request is not None and name == "index.html" and self._own_screen(request)
        kept = self._pages.get((name, glass))
        if kept is None or kept[0] != changed:
            raw = path.read_bytes()
            if suite.on_computer():
                raw = raw.replace(b"<html ", b'<html data-on="computer" ', 1)
            if glass:
                raw = raw.replace(b"<html ", b"<html data-glass ", 1)
            kept = (changed, raw, gzip.compress(raw, 6))
            self._pages[(name, glass)] = kept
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

    def wifi_quiet(self) -> bool:
        """Whether the Wi-Fi may blink: nothing read, recorded or arriving, and nobody at the controls just now."""
        inbox = self.footage.inbox
        return not (self.is_prompting or self.free.on or self.sound_check.busy() or self.cameras_page.test.busy() or time.monotonic() - self.last_activity < 120
                    or (inbox is not None and any(tray.arriving() for _i, _a, tray in inbox.trays())))

    async def _wifi_tidy(self) -> None:
        """Back to 5 GHz, and the standby back from a hotspot, by themselves (wifi.py)."""
        while True:
            await asyncio.sleep(60)
            try:
                if self.wifi_quiet() and not self.network.phase:
                    await self.wifi.tidy(self.net.clients)
            except Exception as e:      # never let a try stop the next
                logger.warning("Wi-Fi: couldn't put it right: %s", e)

    # ---------------------------------------------- what each device does

    def _copying(self) -> bool:
        """Whether clips are still being fetched: from a camera or card, or arriving by themselves."""
        inbox = self.footage.inbox
        return (inbox is not None and any(tray.arriving() for _i, _a, tray in inbox.trays())) \
            or any(job["stages"].get("ingest", {}).get("state") == "running" for job in self.pipeline.jobs.values())

    def _network_busy(self) -> str:
        """Why the network is to be left as it is now ("" if it needn't)."""
        if self._busy_with() or self.sound_check.busy() or self.cameras_page.test.busy() or self.others_recording:
            return "Not while you're recording. Stop first"
        return "Wait until the clips are copied" if self._copying() else ""

    def _filming_over(self) -> bool:
        """Ten minutes with nobody at the controls: between two set-ups the cameras are not to lose their hotspot."""
        return time.monotonic() - self.last_activity > 600

    def _sending(self) -> list[str]:
        """The recordings being uploaded, or next to be."""
        return [stamp for stamp, job in self.pipeline.jobs.items() if not self.pipeline.hidden(stamp) and (d := job["stages"].get("deliver"))
                and (d["state"] == "running" or (d["state"] == "waiting" and d["asked"]))]

    async def _pause_uploads(self) -> None:
        """An upload stops for the change, and goes on after it."""
        for stamp in self._sending():
            if self.pipeline.jobs[stamp]["stages"]["deliver"]["state"] == "running":
                await self.pipeline.pause(stamp)

    def _network_changed(self) -> None:
        self.pipeline.wake()

    async def _network_watch(self) -> None:
        """Every second: a change nobody kept goes back. Now and then: the adapter to the uploads, and the hotspot back on it."""
        beat = 0
        with contextlib.suppress(Exception):
            await self.network.start()
        while True:
            await asyncio.sleep(1)
            beat += 1
            try:
                await self.network.tick()
                quiet = beat % 10 == 0 and self.wifi_quiet() and not self._network_busy()
                if quiet and not await self.network.uploads(bool(self._sending()), self._copying() or not self._filming_over()) and beat % 30 == 0:
                    await self.network.mend()
            except Exception as e:      # never let a try stop the next
                logger.warning("Network: %s", e)

    async def _handle_network(self, request: web.Request) -> web.Response:
        """What each network device on the Pi does. For the Network page, here and on the remote."""
        public = self.gate is not None and self.gate.is_public(request)
        state = await self.network.state("" if public else request.remote or "")
        return web.json_response({**state, "away": public}, headers={"Cache-Control": "no-store"})

    async def _handle_network_do(self, request: web.Request) -> web.Response:
        """POST /network/plan, try, keep, back, after or join (netjobs.py)."""
        data, do = await self._wifi_body(request), request.path.rpartition("/")[2]
        ask, address, screen = {k: data[k] for k in ("device", "job", "band", "wifi") if k in data}, request.remote or "", self._own_screen(request)
        try:
            if do == "plan":
                return web.json_response(await self.network.plan(ask, address, screen))
            if do == "join":
                return web.json_response(await self.network.join_facts(), headers={"Cache-Control": "no-store"})
            if do == "try":
                await self.network.attempt(ask, address, screen)
            elif do == "keep":
                self.network.keep()
            elif do == "back":
                await self.network.back()
            else:
                self.network.lend(bool(data.get("on")))
        except WiFiError as e:
            return web.json_response({"error": str(e)}, status=400)
        return web.json_response({"ok": True})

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
        self.network.joining()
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
            if self.network.phase:
                raise WiFiError("Keep the last network change first, or go back")
            await self.wifi.hotspot(bool(data.get("on", False)))
            self.network.forget()
        except WiFiError as e:
            return web.json_response({"error": str(e)}, status=400)
        return web.json_response({"ok": True})

    # ----------------------------------------------------------------- system

    async def _handle_system_info(self, request: web.Request) -> web.Response:
        return web.json_response({"available": self.power.available, "last_off": self.power.last_off, "version": __version__})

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
            return web.Response(status=404, text="No words have been noted for these reads yet")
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
            return web.Response(status=404, text="No reads with sound to make an edit from yet")
        return web.FileResponse(target, headers={
            "Content-Type": "application/zip", "Cache-Control": "no-store",
            "Content-Disposition": f'attachment; filename="{target.name}"'})

    def _put_away(self, stamp: str) -> LineCheck | None:
        """
        A recording that is not the one open, read from the drive to make its edit by: as it was recorded, with the
        script it was read from. Nothing of it is written, and what is on screen is left alone. (Slow: not on the main loop.)
        """
        about = self.line_check.read_recording(stamp)
        if about is None:
            return None

        async def unheard(_message: dict[str, Any]) -> None:
            """Nobody is told anything of it."""
        apart = LineCheck(self.media_dir, unheard, fps=self.line_check.fps)
        apart.settings = {**self.line_check.settings}
        apart.script_name = str(about.get("name") or "")
        apart.mode = mode_of(about.get("mode"))
        apart._save = lambda *_args, **_more: None      # type: ignore[method-assign]
        text = str(about.get("text") or "")
        apart.set_script(render_script_with_word_indices(text)[2], text)
        return apart if apart.adopt(stamp) else None

    async def _check_of(self, stamp: str) -> LineCheck:
        """A recording's takes: those in hand if it is the one open, else from the drive. Raises RuntimeError if there are none to be had."""
        if stamp == self.line_check.stamp and self.line_check.results:
            return self.line_check
        apart = await asyncio.to_thread(self._put_away, stamp)
        if apart is None:
            raise RuntimeError("That session can't be read from the drive")
        return apart

    async def _edit_bundle(self, check: LineCheck | None = None) -> Path | None:
        """A recording's edit as a zip on the disk, the open one's unless told (None if it has no takes with sound)."""
        import asyncio
        import csv
        import io
        import zipfile
        check = check or self.line_check
        files = check.edit_files()
        if not files:
            return None
        # The sound is copied a few times over on its way into the edit: better to stop now than halfway
        needs = 4 * sum(p.stat().st_size for p in files) + 200e6
        if 0 < (free := storage.space(check.out_dir)[0]) < needs:
            raise RuntimeError(f"Not enough room to make the edit: it takes {needs / 1e9:.1f} GB and {free / 1e9:.1f} GB is free")
        name = check.cutlist.stem.replace("cutlist_", "autocue_") if check.cutlist else "autocue"
        table = io.StringIO()
        csv.writer(table).writerows(check.cutlist_rows())
        texts = {f"{name}.xml": check.edit_xml(), f"{name}.srt": check.edit_subtitles(),
                 f"{name}.csv": "\ufeff" + table.getvalue()}
        cut = check.edit_pieces()
        check._save()                               # the session file in the zip is as things stand now
        await check.settled()
        logs, apart = await self._take_logs(check)
        target = check.out_dir / f"{name}.zip"      # on disk: a long read is too big to hold in memory

        def build() -> None:
            with zipfile.ZipFile(target, "w", zipfile.ZIP_STORED) as bundle:
                for filename, text in texts.items():
                    bundle.writestr(filename, text)
                for path in files:
                    bundle.write(path, path.name)
                    # Each run's clean and enhanced versions beside it, as far as "Versions to send" takes them
                    for other in self._versions_of(path, check.stamp):
                        bundle.write(other, other.name)
                # The session itself (cameras, their start and stop times) and
                # every take: what a sync with the cameras' clips goes by
                bundle.writestr(f"edit_{check.stamp}.json", json.dumps({"fps": check.fps, "pieces": cut,
                                                                        "versions": self._versions_for(check.stamp),
                                                                        "sound": self._sound_kept(check.stamp),
                                                                        "clocks": apart}))
                for path in logs:
                    bundle.write(path, f"takes/{path.name}")
                for path in (check.out_dir / f"session_{check.stamp}.json", check.file):
                    if path is not None and path.is_file():
                        bundle.write(path, path.name)
                room = check.audio_dir / "roomtone.wav" if check.audio_dir is not None else None
                if room is not None and room.is_file():
                    bundle.write(room, room.name)
        await asyncio.to_thread(build)
        return target

    async def _take_logs(self, check: LineCheck) -> tuple[list[Path], dict[str, int]]:
        """Multicam's logs of a recording's takes, any not here yet asked for, and how far its clock was from ours."""
        folder, takes = check.out_dir / takelogs.FOLDER, takelogs.ids(check.events)
        await takelogs.keep(self.multicam_url, folder, takes, check.now)
        return takelogs.held(folder, takes), takelogs.clocks(folder, takes)

    def _keep_take_log(self, take: str) -> None:
        """A multicam take has ended: its log is fetched now, while multicam has it."""
        async def work() -> None:
            await asyncio.sleep(1.0)                # it says so a moment before the log is written
            await takelogs.keep(self.multicam_url, self.line_check.out_dir / takelogs.FOLDER, [take], self.line_check.now)
        with contextlib.suppress(RuntimeError):     # no loop running: it is asked for when the edit is made
            task = asyncio.get_running_loop().create_task(work())
            self._log_tasks.add(task)
            task.add_done_callback(self._log_tasks.discard)

    def _versions_of(self, run: Path, stamp: str | None) -> list[Path]:
        """A run's clean and enhanced files that go in the edit (none for a take's own file, or with Raw only)."""
        from .cleaning import clean_path
        if not run.name.startswith("run_") or self._versions_for(stamp) == "raw":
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
        from .pipeline import NotYet, Skip
        stamp = job["stamp"]
        if self.sound_only(stamp):
            return await self._voiceover_work(job, queue)
        footage = self.footage.target(stamp)
        filed = [f.path for f in await asyncio.to_thread(cameras.layout, footage) if not f.proxy]
        if not any(p.suffix.lower() in media.VIDEO for p in filed):
            raise Skip(cards.raw_said(filed) or "No footage to sync yet")
        if (about := self.line_check.read_recording(stamp)) is not None and about.get("unlined") and not about.get("masters"):
            raise Skip("Only the camera's clip: there is no prompter sound to make an edit by")
        check = await self._check_of(stamp)
        queue.report(job, "conform", 0.1, "Gathering the reads")
        bundle = await self._edit_bundle(check)
        if bundle is None:
            raise Skip("No reads with sound")
        job.setdefault("facts", {})["edit_sound"] = await self._sound_used(stamp)
        job["facts"]["edit_level"] = await asyncio.to_thread(self._clean_level, stamp)
        queue.report(job, "conform", 0.3, "Syncing the clips with the reads")
        said: list[str] = []
        which: dict[str, str] = {}
        facts = job.setdefault("facts", {})
        facts.pop("clips_held", None)       # said of the edit before this one: sending is asked about anew
        without = [str(c) for c in facts.pop("edit_missing", None) or []]      # told of last time, and asked again: go on without
        # Nobody pressed anything, so nobody is asked anything: a camera that doesn't line up is left out and said, and so
        # is one whose clips have not come ten minutes after the last that did. Should they come, the edit is made again
        alone, last = "", max((float(f.get("at") or 0) for f in (facts.get("footage") or {}).values()), default=0.0)
        if job["stages"]["conform"].get("by_itself"):
            alone = "all" if time.time() >= last + CLIPS_WAIT else "lost"
        try:
            shoot_root: Path | None = await asyncio.to_thread(self.shoots.ready, stamp)
        except OSError:                     # no such recording on the drive, or no room: the edit says so itself
            shoot_root = None

        try:
            # Each camera gets its own track
            specs, models = await asyncio.to_thread(cli.by_camera, footage)
            which.update(models)
            # In a process of its own: on a thread here it held the prompter up for seconds at a time
            root = await apart.make(bundle, edits=Path(self.media_dir) / "sessions", cameras=specs,
                                    template=self.shoots.template if self.shoots.template is not None and self.shoots.template.is_dir() else None,
                                    say=lambda line: said.append(str(line)), without=without, into=shoot_root, alone=alone, busy=queue.busy)
        except cli.Missing as e:
            if e.cameras:
                facts["edit_missing"] = e.cameras
            if e.coming:
                whose = " and ".join(f"the {name}'s" for name in e.cameras)
                raise NotYet(f"Waiting for {whose} {'clip' if len(e.cameras) == 1 else 'clips'}. The edit is made as soon as "
                             f"{'it is' if len(e.cameras) == 1 else 'they are'} in. Press Make edit to make it without", e.cameras,
                             until=last + CLIPS_WAIT if alone else None) from e
            # It is shown away from the recording too, and may be of another one than the person has in mind
            raise cli.Missing(str(e).replace("No edit made:", f"No edit made of “{job['name']}”:", 1), e.cameras) from e
        finally:
            bundle.unlink(missing_ok=True)
        cams = ("\nTHE CAMERAS\n\n" + "".join(f"Camera {letter} is the {model}.\n" for letter, model in sorted(which.items())) +
                "\nThe Premiere file has a folder with the take's name (in Sequences), and two timelines in it:\n"
                "  Auto cut            Start here. One picture track, each shot a multicam clip set to the camera that\n"
                "                      was live, with its own sound linked under it: move or stretch a shot and its\n"
                "                      sound comes along. To use another camera: right-click the shot, Multi-Camera,\n"
                "                      then the camera. The sound does not change. With more than four cameras the\n"
                "                      shots are ordinary clips. It says (live switches) when it follows yours.\n"
                "  Everything in sync  Every camera and every sound, whole, each on its own track. The sound of the\n"
                "                      Auto cut comes from here: switch a clip off or on (right-click, Enable) and\n"
                "                      it changes in every shot. The cameras' own sound is switched off.\n"
                "If a camera was not recording for part of the cut, Report.txt says where.\n") if which else ""
        (root / "READ ME FIRST.txt").write_text(READ_ME.replace("{sounds}", self._sounds_said(job, root)) + cams, encoding="utf-8")
        for line in said:
            if line.startswith("LEFT OUT: "):
                queue.note(job, "conform", "The edit was " + line.removeprefix("LEFT OUT: "))
            elif (left := re.match(r"\s*\S+: (.+?)  (?:its sound )?could not be read, so it was left out", line)) is not None:
                queue.note(job, "conform", f"{left.group(1)} could not be read and was left out of the edit")
        await asyncio.to_thread(self._edit_kept, job, root)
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
                (f", without the {' or '.join(without)}" if without else "") +
                (f". {raw}" if (raw := cards.raw_said(filed)) else ""))

    def _edit_kept(self, job: dict[str, Any], root: Path) -> None:
        """An edit has been made: what the last one left under another name goes, and the prompter's own copies of the sound."""
        facts, name = job.setdefault("facts", {}), called(job["stamp"], str(job.get("name") or ""))[1]
        was = facts.get("edit_name")
        if was and was != name:
            from .conform.cli import places
            where = places(root)
            for near in {where["xml"], where["audio"], where["subtitles"], root}:
                for path in list(near.iterdir()) if near.is_dir() else []:
                    if path.is_file() and path.name.startswith(f"{was} - ") and storage.MADE_AGAIN.fullmatch(path.name[len(was):]):
                        path.unlink(missing_ok=True)
        facts["edit_name"], facts["shoot"] = name, str(root)
        tidy(root, Path(self.media_dir), job["stamp"])

    def _clips_filed(self, stamp: str) -> None:
        """A recording's clips are in: its folder says so to the suite's other apps. (Called on a thread.)"""
        root = self.shoots.root(stamp)
        if root is not None:
            footage_in(root)

    def _sound_for_sync(self, job: dict[str, Any], root: Path) -> None:
        """For a sync with no edit made before it: the prompter's own sound is put in the shoot folder, to be one of the recorders."""
        from .conform.cli import SOUND_NAMES, copied, places
        audio, stamp = places(root)["audio"], job["stamp"]
        tidy(root, Path(self.media_dir), stamp)             # an edit that failed leaves its working copies
        runs = self._masters(stamp)
        if not runs or (audio.is_dir() and any(audio.glob("*.wav"))):
            return
        if storage.space(root)[0] < sum(p.stat().st_size for p in runs) + 1e9:
            raise RuntimeError("Not enough room for the prompter's sound in the shoot folder")
        name = called(stamp, str(job.get("name") or ""))[1]
        audio.mkdir(parents=True, exist_ok=True)
        for n, run in enumerate(runs, start=1):
            copied(run, audio / (f"{name} - Sound {SOUND_NAMES['raw']}" + (f", part {n}" if len(runs) > 1 else "") + ".wav"))

    def _recording_now(self) -> bool:
        """
        Whether anything is being read or recorded, here or by the cameras: nothing heavy is done then. The queue's own
        work is never among it: another app that waits for this one would wait for ever.
        """
        return bool(self._busy_with() or self.others_recording)

    def _busy_with(self) -> list[str]:
        """What must not be disturbed here just now, as the suite's apps ask it of each other (GET /api/ping)."""
        free, recorder = getattr(self, "free", None), getattr(self, "recorder", None)
        rolling = False
        with contextlib.suppress(Exception):            # a camera that can't be asked is not rolling as far as we know
            rolling = bool(recorder is not None and recorder.state().get("rolling"))
        room = getattr(self, "room", None)
        return (["prompting"] if self.is_prompting else []) + (
            ["recording"] if rolling or (free is not None and free.on) or (room is not None and room.recording) else [])

    def _not_ready(self, job: dict[str, Any]) -> bool:
        """A freestyle whose lines are still being made waits for them, ten minutes at most: then it goes on with what it has."""
        free = getattr(self, "free", None)
        if free is None or free.phase not in ("transcribing", "tidying"):
            self._lines_since = None
            return False
        self._lines_since = self._lines_since or time.monotonic()
        return job["stamp"] == self.line_check.stamp and time.monotonic() - self._lines_since < LINES_WAIT

    async def _who_records(self) -> str:
        """Another of the suite's apps here that is recording: as it says so itself, or as multicam's cameras do."""
        async def ask(before: str) -> str:
            said = await suite.recording_elsewhere(before)
            return said or ("multicam" if await multicam_link.recording(self.multicam_url, before == "multicam") else "")
        said = await ask("")
        if said:
            self.others_heard = time.monotonic()
        elif self.others_recording and time.monotonic() - self.others_heard < OTHERS_WAIT:
            said = await ask(self.others_recording)         # too slow to answer counts as it did, but not for ever
        return said

    async def _watch_others(self) -> None:
        """While there is work in the queue, ask the suite's other apps on this machine whether they are recording."""
        while True:
            await asyncio.sleep(4.0)
            try:
                working = any(st["state"] == "running" or (st["asked"] and st["state"] == "waiting")
                              for job in self.pipeline.jobs.values() for st in job["stages"].values())
                self.others_recording = await self._who_records() if working else ""
            except Exception as e:  # noqa: BLE001 - the watch itself must not die
                print(f"[SUITE] couldn't ask the other apps: {e}")

    async def _watch_carried(self) -> None:
        """Settings changed on the reader's other machine are taken here, and the ones changed here are listed for it (carried.py)."""
        while True:
            try:
                await self.carried.look()
            except Exception as e:  # noqa: BLE001 - the watch itself must not die
                print(f"[SETTINGS] couldn't look at the other machine's: {e}")
            await asyncio.sleep(CARRY_EVERY)

    async def cleaning_carried(self, config: Any) -> None:
        """The cleaning was chosen on the other machine. The profile in use takes it, as when it is changed here."""
        self.cleaning.configure(config.get("cleaning"))
        self.profiles.follow(self.cleaning.settings)
        self._save_profiles()
        await self.broadcast({"type": "profiles", **self.profiles.state()})
        await self.broadcast({"type": "cleaning", **self._cleaning_state()})

    def _sounds_said(self, job: dict[str, Any], root: Path) -> str:
        """For the READ ME: which sound files are in the edit, which one is switched on, and why one is not there."""
        from .conform import cli
        made = cli.sounds_made(cli.places(root)["session"])
        facts, stages = job.get("facts") or {}, job.get("stages") or {}
        what = {"raw": "the microphone exactly as it was recorded.",
                "clean": "the same, with the noise taken down and the loudness evened on the prompter.",
                "enhanced": f"the same, cleaned online by {self.enhancing.service.name}."}

        def why(kind: str, stage: str) -> str:
            now = stages.get(stage) or {}
            if now.get("state") == "failed" and now.get("message"):
                return str(now["message"]).rstrip(".") + "."
            if self._versions_for(job["stamp"]) == ("processed" if kind == "raw" else "raw"):
                return "the prompter is set to leave it out (Versions to send)."
            return "press Clean on the prompter to have it." if kind == "clean" else "it is only made when you press Enhance."
        out = []
        for kind, name in cli.SOUND_NAMES.items():
            files = [f[kind] for f in made.values() if kind in f]
            if files:
                on = " THIS ONE IS SWITCHED ON." if facts.get("edit_sound") == kind else ""
                out.append(f"     Sound {name}: {what[kind]}{on}\n" + "".join(f"        {f}\n" for f in files))
                if len(files) < len(made):
                    out.append("        Not every part has it: the next best stands in, and the clip's name says which.\n")
            else:
                out.append(f"     Sound {name}: NOT HERE. " + why(kind, {"raw": "", "clean": "clean", "enhanced": "enhance"}[kind]) + "\n")
        return "".join(out) + ("   Each is on its own track, in that order, all cut at the same places. To hear another,\n"
                               "   mute the one that is on and switch on the one you want: it stays in step.\n" if made else "")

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
        stamp = job["stamp"]
        check = await self._check_of(stamp)
        queue.report(job, "conform", 0.1, "Gathering the reads")
        cuts, runs, missing = check.voiceover_plan()
        if not cuts:
            raise Skip("No reads with sound")
        name = title({"name": job.get("name") or check.script_name or ""}, Path(".")) or "Voiceover"
        try:
            root = await asyncio.to_thread(self.shoots.ready, stamp)
        except FileNotFoundError:           # its session file isn't on the drive: it is put there with the edit
            root = storage.own_folder(Path(self.media_dir) / "sessions", called(stamp, name)[0], stamp)
        table = io.StringIO()
        csv.writer(table).writerows(check.cutlist_rows())
        texts = {f"{name}.srt": check.edit_subtitles(), f"{name} - cut list.csv": "\ufeff" + table.getvalue()}
        check._save()
        await check.settled()
        session_files = [p for p in (check.out_dir / f"session_{stamp}.json", check.file) if p is not None]
        logs, apart = await self._take_logs(check)
        job.setdefault("facts", {})["edit_sound"] = await self._sound_used(stamp)
        job["facts"]["edit_level"] = await asyncio.to_thread(self._clean_level, stamp)
        queue.report(job, "conform", 0.3, "Cutting the voiceover")
        room = check.audio_dir / "roomtone.wav" if check.audio_dir is not None else None
        made = await asyncio.to_thread(voiceover.make, root, name, check.fps, cuts, runs, texts, session_files,
                                       lambda line: None, self._versions_for(stamp),
                                       room if room is not None and room.is_file() else None, self._sound_kept(stamp), logs)
        said = await asyncio.to_thread(shoot.index, root, name, check.read_recording(stamp) or {}, list(check.results), [], apart)
        if said:
            print(f"[EDIT] {said}")
        job.setdefault("facts", {})["session"] = str(root)
        await asyncio.to_thread(self._edit_kept, job, root)
        told = f"{made['pieces']} lines, {made['seconds'] / 60:.1f} min"
        if made.get("enhanced"):
            told += f", {made['enhanced']} enhanced"
        if made["unclean"] and "clean" in made.get("versions", ["clean"]):
            told += f", {made['unclean']} run{'' if made['unclean'] == 1 else 's'} not cleaned"
        if missing:
            told += f", {missing} piece{'' if missing == 1 else 's'} with no session left out"
        return told

    def _remote_url(self, request: web.Request) -> str:
        """Where a phone on the same network finds the remote: this machine's own address there."""
        address = main_address()
        if not address:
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
        st, phones = await asyncio.gather(multicam_link.status(self.multicam_url), multicam_link.phones_on(self.multicam_url))
        return web.json_response({**st, "phones": phones}, headers={"Cache-Control": "no-store"})

    async def _handle_lending(self, _request: web.Request) -> web.Response:
        """The cameras of this machine that another one uses, and who asks to (lent.js); with the port its picture is on."""
        _status, said = await multicam_link.lending(self.multicam_url)
        return web.json_response({**said, "url": self.multicam_url, "port": multicam_link.port_of(self.multicam_url)}, headers={"Cache-Control": "no-store"})

    async def _handle_lending_answer(self, request: web.Request) -> web.Response:
        """{do: allow or decline, id}: the person's answer to a machine that asks to use the cameras here."""
        data = await self._recorder_body(request)
        if data is None or data.get("do") not in ("allow", "decline") or not isinstance(data.get("id"), str):
            return web.json_response({"error": "Bad request"}, status=400)
        status, said = await multicam_link.lending(self.multicam_url, {"do": data["do"], "id": data["id"]})
        return web.json_response(said, status=status)

    async def _handle_light_marks(self, _request: web.Request) -> web.Response:
        """What "[lights: ...]" can say, and which in this script can't be done (light_names); {looks: null} when multicam doesn't answer."""
        marks = self.parsed_script.light_marks if self.parsed_script else []
        names = list(dict.fromkeys(m.look for m in marks if m.look))[:300]
        return web.json_response(await multicam_link.light_names(self.multicam_url, names) or {"looks": None}, headers={"Cache-Control": "no-store"})

    async def _handle_try_light_mark(self, request: web.Request) -> web.Response:
        """Do what a mark does, before recording: {lights: what it says} or {flash: true}."""
        data = await self._recorder_body(request)
        said = (data or {}).get("lights")
        if data is None or not (data.get("flash") is True or (isinstance(said, str) and said.strip())):
            return web.json_response({"error": "Bad request"}, status=400)
        if self.is_prompting and not self.is_paused:
            return web.json_response({"error": "Not during a read: the script does it by itself"}, status=409)
        mark = light_mark(0, "" if data.get("flash") is True else str(said).strip())
        problem = await multicam_link.light_cue(self.multicam_url, mark.look, mark.seconds, flash=not mark.look)
        return web.json_response({"error": problem} if problem else {"ok": True}, status=502 if problem else 200)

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
        url, door = await asyncio.gather(asyncio.to_thread(self._remote_url, request), self._front_door(request))
        return web.json_response({"url": url, "door": door or url, "network": network}, headers={"Cache-Control": "no-store"})

    async def _front_door(self, request: web.Request) -> str:
        """
        Where a phone starts: GORILLAGEAR Studio, which opens the remote and the cameras. "" where Studio isn't running
        here, isn't open to other devices, or can't be reached the way this was asked: then it starts at the remote.
        """
        remote = await asyncio.to_thread(self._remote_url, request)
        if not remote or self.gate is not None and self.gate.is_public(request):
            return ""
        found = await suite.studio()
        return f"http://{urlparse(remote).hostname}:{found['port']}/" if found.get("open") else ""

    def _own_screen(self, request: web.Request) -> bool:
        """Whether this is the prompter's own screen asking, on a machine with no desktop to go back to (suite.only_screen)."""
        return (request.remote in ("127.0.0.1", "::1") and request.url.host in HERE and suite.only_screen()
                and not (self.gate is not None and self.gate.is_public(request)))

    async def _handle_studio(self, request: web.Request) -> web.Response:
        """
        The Home button. GET: {port} of the Studio this device can go back to, 0 if there is none. POST: go there. On the
        computer itself Studio brings its own window forward (`shown`); anywhere else the page goes to Studio's address.
        Never from the prompter's own screen: Studio's pages have no controller and no mirroring, and nothing there leads back.
        """
        public = self.gate is not None and self.gate.is_public(request)
        here = not public and request.remote in ("127.0.0.1", "::1") and request.url.host in HERE
        found = {} if public or self._own_screen(request) else await suite.studio(show=here and request.method == "POST")
        port = found.get("port", 0) if here or found.get("open") else 0
        return web.json_response({"port": port, "shown": found.get("shown") is True}, headers={"Cache-Control": "no-store"})

    def _under_way(self) -> str:
        """What closing the prompter would break off, in a word Studio can show ("" if nothing)."""
        if self.is_prompting:
            return "prompting"
        if self._busy_with() or self.sound_check.busy() or self.cameras_page.test.busy():
            return "recording"
        inbox = self.footage.inbox
        if inbox is not None and any(tray.arriving() for _i, _a, tray in inbox.trays()):
            return "copying"
        if any(time.time() - c.get("busy", 0.0) < 6 for c in self.__dict__.get("computers", {}).values()):
            return "copying"
        running = {name for job in self.pipeline.jobs.values() for name, stage in job["stages"].items() if stage["state"] == "running"}
        return "" if not running else "uploading" if "deliver" in running else "working"

    async def _handle_quit(self, request: web.Request) -> web.Response:
        """
        For Studio on this same computer, before an update or when its window is closed. GET: {busy}, what is under way.
        POST: close, but never while something is, nor, asked gently, while a page of it is open on any device (Studio's window
        was closed: a phone may still be the remote). A web page can't ask: its browser says where it is from.
        """
        if not self._from_studio(request):
            return web.json_response({"error": "Only Studio on this computer can do that"}, status=403)
        busy = self._under_way()
        if request.method == "POST":
            if not busy and self.websockets and (await self._recorder_body(request) or {}).get("gently"):
                busy = "in use"
            if busy or self.quit is None:
                return web.json_response({"error": "The prompter is busy", "busy": busy}, status=409)
            asyncio.get_running_loop().call_later(0.3, self.quit)
        return web.json_response({"busy": busy}, headers={"Cache-Control": "no-store"})

    def _from_studio(self, request: web.Request) -> bool:
        """Whether a program on this same computer asks. A web page's browser says where the page is from."""
        return request.remote in ("127.0.0.1", "::1") and request.url.host in HERE and "Origin" not in request.headers and not (
            self.gate is not None and self.gate.is_public(request))

    async def _handle_lend(self, request: web.Request) -> web.Response:
        """
        {seconds}: let go of the microphone for that long, as Studio's interview is on this machine's screen and one microphone
        opens for one program only. Asked again and again while it lasts, so it comes back by itself if Studio stops. 0 gives
        it back. Never during a read or a recording. Answers once it is free.
        """
        if not self._from_studio(request):
            return web.json_response({"error": "Only Studio on this computer can do that"}, status=403)
        seconds = (await self._recorder_body(request) or {}).get("seconds")
        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not 0 <= seconds <= 60:
            return web.json_response({"error": "seconds has to be from 0 to 60"}, status=400)
        if seconds and (self.reading() or self.practice.hearing):
            return web.json_response({"error": "The prompter is using the microphone"}, status=409)
        self.lent_until = time.monotonic() + seconds if seconds else 0.0
        self.loop_wake.set()
        for _ in range(60 if seconds else 0):
            if self.audio_idle():
                break
            await asyncio.sleep(0.05)
        return web.json_response({"free": self.audio_idle()})

    async def _handle_interview(self, request: web.Request) -> web.Response:
        """{folder, name}: the interview by link that Multicam's cameras are about to record with (interview.py). An empty folder: it is over."""
        if not self._from_studio(request):
            return web.json_response({"error": "Only Studio on this computer can do that"}, status=403)
        asked = await self._recorder_body(request) or {}
        try:
            self.interview = interview.told(self.interview, asked.get("folder"), self.clean_name(asked.get("name")))
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=400)
        return web.json_response({"interview": self.interview is not None})

    async def _handle_room(self, request: web.Request) -> web.Response:
        """For Studio's podcast page: the devices with microphones, how loud each person is and who is talking. Asking keeps them on."""
        if not self._from_studio(request):
            return web.json_response({"error": "Only Studio on this computer can do that"}, status=403)
        listing = "devices" in request.query
        if listing and self.audio_idle():
            rescan_devices()        # does nothing while the room's are open
        devices = [{"name": d["name"], "label": base_name(input_label(d["name"], [])), "inputs": d["channels"]} for d in input_devices()] if listing else None
        return web.json_response({**self.room.state(renew=True), "mix": self.room_mix, **({} if devices is None else {"devices": devices})}, headers={"Cache-Control": "no-store"})

    async def _handle_room_do(self, request: web.Request) -> web.Response:
        """
        open {device, people: [{name, channel, camera?}], wide?}, record {folder, take}, stop and close, from Studio on this
        computer. Never during a read. What each does is in room.py.
        """
        if not self._from_studio(request):
            return web.json_response({"error": "Only Studio on this computer can do that"}, status=403)
        what, data = request.match_info["what"], await self._recorder_body(request) or {}
        try:
            if what == "open":
                await self._room_open(data)
            elif what == "record":
                take = data.get("take")
                self.room.record(str(data.get("folder") or ""), take if isinstance(take, int) and not isinstance(take, bool) else 1)
            elif what == "stop":
                return web.json_response({"files": self.room.stop(), **self.room.state()})
            elif what == "close":
                self.room.close()
                self.loop_wake.set()
            elif what == "mix":
                self._mix(data)
            else:
                return web.json_response({"error": "That wasn't understood"}, status=404)
        except RoomRefused as e:
            return web.json_response({"error": str(e)}, status=409)
        return web.json_response(self.room.state())

    def _mix(self, data: dict[str, Any]) -> None:
        """Begins the sound-only version of a podcast (podmix.py), in the background: GET /api/room says how it goes."""
        root = Path(str(data.get("folder") or ""))
        if self._mix_task is not None and not self._mix_task.done():
            raise RoomRefused("The last one is still being made")
        if not root.is_absolute() or not root.is_dir():
            raise RoomRefused("The podcast's folder isn't there")
        now = self.room_mix = {"folder": str(root), "state": "listening"}

        async def work() -> None:
            try:
                now.update(await podmix.make(root, data, lambda state: now.update(state=state)), state="done")
            except (podmix.MixProblem, OSError, ValueError) as e:
                logger.warning("The podcast's sound: %s", e)
                now.update(state="failed", problem=str(e) if isinstance(e, podmix.MixProblem) else "The sound couldn't be put together")
        self._mix_task = asyncio.create_task(work())

    async def _room_open(self, data: dict[str, Any]) -> None:
        if not self.room.on:
            if self.reading() or self.practice.hearing or self.sound_check.busy() or self.cameras_page.test.busy():
                raise RoomRefused("The prompter is using the microphone. Stop it first")
            self.room_wants = True
            try:
                self.loop_wake.set()
                for _ in range(60):
                    if self.audio_idle():
                        break
                    await asyncio.sleep(0.05)
                else:
                    raise RoomRefused("The prompter is still using the microphone. Try again in a moment")
                rescan_devices()
                self.room.open(str(data.get("device") or ""), data.get("people"), str(data.get("wide") or ""))
            finally:
                self.room_wants = False
        else:
            self.room.open(str(data.get("device") or ""), data.get("people"), str(data.get("wide") or ""))
        if self._room_task is None or self._room_task.done():
            self._room_task = asyncio.create_task(self._room_watch())

    async def _room_watch(self) -> None:
        teller = asyncio.create_task(self._room_tell())
        while self.room.on:
            try:
                self.room.step()
            except Exception:  # noqa: BLE001 - one bad moment must not end a recording's watch
                logger.exception("The room's microphones")
            await asyncio.sleep(0.1)
        teller.cancel()
        self.loop_wake.set()

    async def _room_tell(self) -> None:
        """Multicam's Auto hears whose camera to be on: at each change, and again every few seconds as it forgets it after ten."""
        told, at = None, 0.0
        while True:
            await asyncio.sleep(0.1)
            cameras, now = self.room.cameras(), time.monotonic()
            said = (self.room.talker.speaking, cameras)
            if cameras and (said != told or now - at > 4.0):
                told, at = said, now
                if not await multicam_link.speech(self.multicam_url, said[0], 0.0 if said[0] else max(0.0, now - self.room.talker.quiet_since), **cameras):
                    told = None
                    await asyncio.sleep(2.0)

    def _heard(self) -> tuple[bool, float] | None:
        """Whether somebody is speaking at the prompter's own microphone, for multicam's Auto. A room says so itself (_room_tell)."""
        return None if self.room.on else self.pauses.says()

    def _multicam_here(self) -> bool:
        """Whether the multicam it uses is on this same computer: only that one shares its sign-in."""
        return urlparse(self.multicam_url).hostname in HERE

    async def _handle_open_multicam(self, request: web.Request) -> web.Response:
        """
        On to multicam's own page, at the address this device used. One that isn't in yet was shown the asking page here
        instead (camera_access.py), so there is one way in to both. The address holds no secret, so a photo of the code
        on the ready screen lets nobody in.
        """
        public = self.gate is not None and self.gate.is_public(request)         # only the prompter is reached that way
        where = "/remote" if public or not self._multicam_here() else str(
            URL.build(scheme="http", host=request.url.host or "127.0.0.1", port=multicam_link.port_of(self.multicam_url), path="/"))
        return web.Response(status=302, headers={"Location": where, "Cache-Control": "no-store"})

    async def _handle_remote_qr(self, request: web.Request) -> web.Response:
        """The remote's address as a code to scan, for the prompter's ready screen.

        Drawn by qrencode where there is one (the Pi), otherwise by our own qr.py (Windows, Mac).
        """
        url, tool = self._remote_url(request), shutil.which("qrencode")
        if not url:
            return web.Response(status=404)
        to = request.query.get("to", "")
        if not to:
            url = await self._front_door(request) or url
        if to:      # a setting to open at, by its name in the remote
            if not re.fullmatch(r"[a-z0-9-]{1,40}", to):
                return web.Response(status=400)
            url += "#set=" + to
        if not tool:
            return web.Response(text=qr_svg(url, border=2), content_type="image/svg+xml",
                                headers={"Cache-Control": "no-store"})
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
        ws.remote_seen, ws.touch = self.remote_seen, data.get("touch") is True

    async def _handle_recordings(self, request: web.Request) -> web.Response:
        """Every recording kept on the prompter, the latest first."""
        return web.json_response({"recordings": self._recordings()},
                                 headers={"Cache-Control": "no-store"})

    def _recordings(self) -> list[dict[str, Any]]:
        """Each recording, with where else it is by now: uploaded to the Drive, fetched by a computer."""
        found = self.line_check.recordings()
        for r in found:
            job = self.pipeline.jobs.get(r["stamp"]) or {}
            r["drive"] = (job.get("stages") or {}).get("deliver", {}).get("state") == "done" or r.get("cleared") or \
                ((job.get("facts") or {}).get("backed_up") or 0) > (r.get("updated") or 0)
            r["link"] = job.get("link") or ""
            # On a computer once it has fetched every file of it; until then, partly
            taken = (job.get("facts") or {}).get("computers") or {}
            whole = {n: t for n, t in taken.items() if t.get("of") and t.get("files", 0) >= t["of"]}
            part = {n: t for n, t in taken.items() if n not in whole}
            r["computer"] = max(whole, key=lambda name: whole[name].get("at", 0)) if whole else ""
            r["fetching"] = max(part, key=lambda name: part[name].get("at", 0)) if part and not whole else ""
        return found

    # ------------------------------------------- jobs, and where things are kept

    def _recordings_into(self) -> list[dict[str, Any]]:
        """Every recording, with the folder its project has on Drive and on a computer (none for Unsorted)."""
        return [{**r, "into": self.projects.folder_of(r.get("project")), "part": self._part_folder(r["stamp"])} for r in self.line_check.recordings(every=True)]

    def _part_folder(self, stamp: str) -> str:
        """What a recording's part's folder is called, if it was made in one: it has the same folder in the Drive."""
        root = self.shoots.root(stamp)
        return projectfolder.under(Path(self.media_dir), root)[1] if root is not None else ""

    def _jobs_state(self) -> dict[str, Any]:
        self.pipeline.sync(self._recordings_into())
        return self.pipeline.state()

    async def _jobs_changed(self, _state: dict[str, Any] | None = None) -> None:
        await self.broadcast({"type": "jobs", **self._jobs_state()})

    async def _handle_jobs(self, request: web.Request) -> web.Response:
        """What has been done with each recording since it was shot."""
        return web.json_response(self._jobs_state(), headers={"Cache-Control": "no-store"})

    async def _handle_jobs_ask(self, request: web.Request) -> web.Response:
        """Queue a stage of a recording's job, or "all" of them: {stamp, stage}."""
        try:
            data = await request.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            return web.json_response({"error": "Bad request"}, status=400)
        self.pipeline.sync(self._recordings_into())
        job = self.pipeline.jobs.get(str(data.get("stamp") or ""))
        if job is not None and job["facts"].pop("no_camera", None) and job["stages"]["ingest"]["state"] != "running":
            job["stages"]["ingest"].update(state="waiting", asked=False)        # its card may be in this time
        if data.get("stage") == "ingest":
            self.footage.try_again(str(data.get("stamp") or ""))        # what could not be read is tried once more
        problem = self.pipeline.ask(str(data.get("stamp") or ""), str(data.get("stage") or ""))
        if problem:
            return web.json_response({"error": problem}, status=409)
        await self._jobs_changed()
        return web.json_response(self.pipeline.state())

    def _footage_state(self) -> dict[str, Any]:
        """What comes in from the cameras, and what is done with it by itself."""
        state, choices = self.footage.state(), self._footage_for()
        return {**state, "anysync": self.syncing.state(), **self._after(), "for": choices, "ask": self._footage_ask(state, choices),
                "undo": self._clip_undo if self._clip_undo and time.time() - self._clip_undo["at"] < 300 else None}

    @staticmethod
    def _footage_ask(state: dict[str, Any], choices: list[dict[str, str]]) -> dict[str, str] | None:
        """
        The question the screens put by themselves when a card holds clips that are in no recording and there is a part
        they could be for: {"key", "say"}. `key` changes only when what is waiting changes, so it is asked once.
        """
        single = [r for r in (state.get("list") or {}).get("rows") or [] if r.get("state") == "unmatched"]
        older = state.get("older") or []
        if not choices or not (single or older):
            return None
        key = "|".join(sorted([f"{r.get('dev')}:{r.get('id')}" for r in single] + [str(o.get("key")) for o in older]))
        what = "A clip that is" if len(single) == 1 and not older else "Clips that are"
        return {"key": key, "say": f"{what} in no session: what is it for?" if what.startswith("A ") else f"{what} in no session: what are they for?"}

    def _footage_for(self) -> list[dict[str, str]]:
        """
        What clips filmed without the prompter can be said to be for, the likeliest first: [{"to", "name"}]. The parts of
        the project in use (of every project of Studio's, if that one isn't one of them), then the project with no part
        chosen. Likeliest is the part being filmed, then a part with nothing filmed yet.
        """
        projects, film = self.projects, self.projects.filming
        mine = projects.get(projects.current) or {}
        listed = [mine] if mine.get("studio") else [p for p in projects.listed() if p.get("studio") and not p.get("archived")]
        found: list[tuple[int, dict[str, str]]] = []
        for project in listed[:12]:
            for n, part in enumerate(project.get("parts") or [], 1):
                rank = 0 if film and film["project"] == project["studio"] and film["part"] == part["id"] else 1 if not part.get("recordings") else 2
                found.append((rank, {"to": f"part:{project['id']}:{part['id']}", "name": f"{project['name']}: {n}. {part['name']}"}))
            found.append((3, {"to": f"project:{project['id']}", "name": f"{project['name']}: decide the part later"}))
        return [row for _rank, row in sorted(found, key=lambda f: f[0])][:60]

    def _footage_place(self, to: str) -> dict[str, Any] | None:
        """Where the person said clips are for (ingest._shoot_for), from one of _footage_for's `to`. None: it isn't there any more."""
        kind, _, rest = to.partition(":")
        pid, _, part_id = rest.partition(":")
        project = self.projects.get(pid)
        if project is None or not project.get("studio"):
            return None
        part = self.projects.part(pid, part_id) if kind == "part" else None
        if kind == "part" and part is None:
            return None
        said = {"project": project["studio"], "part": part["id"], "project_name": project["name"], "part_name": part["name"]} if part else None
        return {"key": to, "name": part["name"] if part else "", "part": said, "label": lambda stamp: self.projects.put_recording(stamp, pid)}

    def _after(self) -> dict[str, str]:
        """
        What goes by itself after filming (AFTER). Where the saved switches match neither choice it is "mix": nothing is
        changed until the person chooses, and "after_now" says what happens meanwhile.
        """
        now = (self.footage.settings["auto"], self.footage.settings["edit"], bool(self.delivery.settings["auto"]))
        name = next((name for name, those in AFTER.items() if those == now), "mix")
        parts = [f"{what} {'by itself' if on else 'when you press it'}" for what, on in zip(("copying", "the edit", "the upload"), now, strict=True)]
        return {"after": name, "after_now": f"Now: {parts[0]}, {parts[1]}, {parts[2]}. Older shoots wait for you." if name == "mix" else ""}

    def _now_by_itself(self, config: dict[str, Any], *was_and_is: tuple[Any, Any]) -> None:
        """Note in the settings that something has just been set to go by itself: it is for the shoots begun from now on."""
        on = any(is_on and not was for was, is_on in was_and_is)
        config["footage"] = {**(config.get("footage") or {}), "since": time.time() if on else self.footage.since}

    def _first_of_this_kind(self) -> None:
        """The first start of a version that knows of this: whatever goes by itself does so for the shoots from now on."""
        if not self.footage.since:
            config = load_config()
            self._now_by_itself(config, (False, True))
            self.footage.since = config["footage"]["since"]
            if not save_config(config):
                print("[FOOTAGE] couldn't save since when work goes by itself")

    async def _footage_changed(self) -> None:
        await self.broadcast({"type": "footage", **self._footage_state()})
        await self._jobs_changed()
        self.cameras_page.test.listen()         # a test's clip may have come

    async def _footage_moved_on(self) -> None:
        """How far the copying is, about once a second: only the list, not all the settings with it."""
        await self.broadcast({"type": "footage_list", "list": self.footage.coming()})

    async def _handle_footage(self, request: web.Request) -> web.Response:
        return web.json_response(self._footage_state(), headers={"Cache-Control": "no-store"})

    async def _handle_footage_save(self, request: web.Request) -> web.Response:
        try:
            data = await request.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            return web.json_response({"error": "Bad request"}, status=400)
        config = load_config()
        current = {**(config.get("footage") or {}),
                   **{k: bool(v) for k, v in data.items() if k in ("card", "auto", "proxies", "edit", "ftp", "loose")}}
        after = AFTER.get(str(data.get("after")))
        if after is not None:               # one choice for what were three switches: copying, the edit and the upload
            current.update(auto=after[0], edit=after[1])
            config["delivery"] = {**self.delivery.settings, "auto": after[2]}
        config["footage"] = current
        self._now_by_itself(config, *((self.footage.settings[k], current.get(k, self.footage.settings[k])) for k in ("auto", "edit", "loose")),
                            (self.delivery.settings["auto"], after is not None and after[2]))
        current = config["footage"]
        if isinstance(data.get("anysync"), dict):
            config["syncing"] = {**self.syncing.settings, **{k: bool(v) for k, v in data["anysync"].items() if k in self.syncing.settings}}
        if not save_config(config):
            return web.json_response({"error": "Couldn't save the settings"}, status=500)
        self.footage.configure(current)
        self.syncing.configure(config.get("syncing"))
        if after is not None:
            self.delivery.configure(config["delivery"])
            self.pipeline.save()            # each shoot's own list says now what waits for the person
            await self._delivery_changed()
        await self._footage_changed()
        return web.json_response(self._footage_state())

    async def _handle_footage_clip(self, request: web.Request) -> web.Response:
        """
        A clip put with a recording by hand: {"do": "pick", "dev", "id", "to"} for one not matched yet,
        {"do": "move", "stamp", "key", "to"} for one that went to the wrong recording (moved, not copied again),
        {"do": "bring", "key"} for all that was filmed in one go and is in no recording, as a shoot of its own,
        {"do": "delete", ...} for one that isn't wanted (its row says what to send: footlist.off), {"do": "undo", "at"} to
        have the last of those back, and {"do": "take", "id"} for one that was left out before.
        """
        try:
            data = await request.json()
        except ValueError:
            data = None
        if not isinstance(data, dict) or data.get("do") not in ("pick", "move", "bring", "delete", "undo", "take"):
            return web.json_response({"error": "Bad request"}, status=400)
        if data["do"] in ("delete", "undo", "take"):
            return await self._footage_clip_off(data)
        to = str(data.get("to") or "")
        # "It is for this part": to is "part:<project here>:<Studio's part>", or "project:<project here>" with no part chosen
        place = self._footage_place(to) if to.startswith(("part:", "project:")) and data["do"] in ("pick", "bring") else None
        if place is None and to.startswith(("part:", "project:")):
            return web.json_response({"error": "That part isn't there any more"}, status=409)
        problem = (self.footage.bring(str(data.get("key") or ""), place) if data["do"] == "bring"
                   else self.footage.pick(str(data.get("dev") or ""), str(data.get("id") or ""), to, place) if data["do"] == "pick"
                   else self.footage.move(str(data.get("stamp") or ""), str(data.get("key") or ""), to))
        if problem:
            return web.json_response({"error": problem}, status=409)
        await self._footage_changed()
        await self._jobs_changed()
        return web.json_response(self._footage_state())

    async def _footage_clip_off(self, data: dict[str, Any]) -> web.Response:
        try:
            if data["do"] == "delete":
                said, back = await self.bin.delete_clip(data)
                self._clip_undo = {"say": said, "at": round(time.time(), 3), "back": back}
            elif data["do"] == "take":
                self.footage.let_in(str(data.get("id") or ""))
                self._clip_undo = None         # what it said of the clip is no longer so
                await self.footage.scan()
            else:
                last = self._clip_undo
                if not last or not last["back"] or last["at"] != data.get("at"):
                    raise BinRefused("That can't be undone any more")
                await self.bin.undo_clip(last["back"])
                self._clip_undo = None
        except (BinRefused, OSError) as e:
            return web.json_response({"error": str(e) if isinstance(e, BinRefused) else f"The disk couldn't be written to: {e.strerror or e}"}, status=409)
        await self.broadcast({"type": "line_check_state", **self.line_check.state()})
        await self._footage_changed()
        return web.json_response(self._footage_state())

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
            if self.gate is not None and self.gate.is_public(request):
                return web.json_response({"error": AT_HOME}, status=403)
            if self.is_prompting or any(c["state"] == "copying" for c in self.footage.cards.values()):
                return web.json_response({"error": "Not while clips are being filed or the prompter is running"}, status=409)
            await asyncio.get_event_loop().run_in_executor(None, inbox.clear_all)
        else:
            return web.json_response({"error": "Bad request"}, status=400)
        await self.footage.scan()
        await self._footage_changed()
        return web.json_response(self._footage_state())

    async def _handle_footage_eject(self, request: web.Request) -> web.Response:
        try:
            data = await request.json()
        except ValueError:
            data = {}
        problem = await self.footage.eject(str((data or {}).get("dev") or ""))
        if problem:
            return web.json_response({"error": problem}, status=409)
        return web.json_response(self._footage_state())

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
        config, was = load_config(), self.delivery.settings["auto"]
        current = {**(config.get("delivery") or {}),
                   **{k: v for k, v in data.items() if k in ("destination", "folder", "by_script", "auto", "clips",
                                                               "proxies", "limit", "emails", "role", "versions")}}
        self.delivery.configure(current)
        config["delivery"] = dict(self.delivery.settings)
        self._now_by_itself(config, (was, self.delivery.settings["auto"]))
        self.footage.since = config["footage"]["since"]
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
        places = [{"path": card, "name": storage.own_card(), "kind": "card", "folder": card,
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
                r["bin"] = self.bin.state_of(r["stamp"]) if place["active"] else ""
                r["open"] = bool(place["active"] and self.line_check.results and r["stamp"] == self.line_check.stamp)
            place["recordings"] = recordings
            place["kept"] = sum(r["total"] for r in recordings)
        return {"places": places, "prompting": bool(self.is_prompting)}

    async def _handle_storage(self, request: web.Request) -> web.Response:
        """Every place recordings are kept, what is in each and the room it takes."""
        return web.json_response({**await self._storage_looked(), "prompting": bool(self.is_prompting)}, headers={"Cache-Control": "no-store"})

    async def _storage_looked(self) -> dict[str, Any]:
        """
        What is kept, looked at once however many ask. The page asks every few seconds and a look reads every recording:
        one that took long is good for five times as long as it took (30 s at most), so a Pi with a lot kept gets a rest.
        """
        made, state = self._storage_last
        if state is not None and time.monotonic() < made:
            return state
        if self._storage_look is None or self._storage_look.done():
            async def look() -> dict[str, Any]:
                count, began = self._storage_count, time.monotonic()
                found = await asyncio.to_thread(self._storage_state)
                now = time.monotonic()
                if count == self._storage_count:            # nothing was cleared meanwhile
                    self._storage_last = (now + min(30.0, 5 * (now - began)), found)
                return found
            self._storage_look = asyncio.ensure_future(look())
        return await asyncio.shield(self._storage_look)

    def _storage_changed(self) -> None:
        """Something kept was cleared, binned or brought back: the next to ask gets a new look."""
        self._storage_count += 1
        self._storage_last, self._storage_look = (0.0, None), None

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
            return web.json_response({"error": "That session still has work queued: wait for it, then clear"}, status=409)
        try:
            if place["active"] and part == "all":
                self.line_check.delete_recording(stamp)        # closes it if it is open, and its clips go too
                self.bin.forget_recording(stamp)
            freed = await asyncio.get_event_loop().run_in_executor(None, storage.clear, place["folder"], stamp, part)
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=404)
        self._storage_changed()
        if place["active"]:
            self._cleared(stamp, part)
            await self.broadcast({"type": "line_check_state", **self.line_check.state()})
            await self._jobs_changed()
        state = await asyncio.get_event_loop().run_in_executor(None, self._storage_state)
        return web.json_response({**state, "freed": freed})

    def _cleared(self, stamp: str, part: str) -> None:
        """A part of a recording was cleared away: its shoot folder is still there, so what is no longer in it is said."""
        job = self.pipeline.jobs.get(stamp)
        if job is None or part not in ("edit", "footage") or job["facts"].get("cleared"):
            return
        root = self.shoots.root(stamp)
        if part == "edit":
            job["facts"].pop("session", None)
            for name in ("conform", "sync"):
                if job["stages"][name]["state"] in ("done", "failed"):
                    job["stages"][name].update(state="waiting", asked=False, progress=None, message="The edit was cleared: it can be made again")
        elif root is not None:
            self._clips_filed(stamp)
        self.pipeline.save()

    def _browse_roots(self) -> list[str]:
        return [p["path"] for p in self._places()]

    def _handover_folders(self, stamp: str) -> tuple[Path, Path] | None:
        """A recording's session folder and footage, once its edit is made (and not being made again)."""
        job = self.pipeline.jobs.get(stamp)
        if job is None or job["stages"]["conform"]["state"] != "done" or job["stages"]["ingest"]["state"] == "running" or job["facts"].get("cleared"):
            return None
        session = Path(str(job.get("facts", {}).get("session") or ""))
        if not job.get("facts", {}).get("session") or not session.is_dir():
            return None
        return session, self.shoots.clips(stamp)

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
        # On a Windows PC or a Mac a session is already on the computer it is edited on: sending it to one is offered
        # once another computer has asked, or was chosen before
        asked = any(c.get("address") not in ("", "127.0.0.1", "::1") for c in computers)
        return {**self.handover_settings, "offer": not suite.on_computer() or asked or bool(self.handover_settings["to"]),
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
                folders = None if self.bin.gone(stamp) else self._handover_folders(stamp)
                if folders is None:
                    continue
                listed = [{"path": inside, "size": path.stat().st_size}
                          for inside, path in handover.files(*folders, what["clips"], what["proxies"])]
                counts[stamp] = len(listed)         # how many files make the whole of it
                found.append({"stamp": stamp, "name": self.pipeline.jobs[stamp].get("name") or "", "folder": folders[0].name,
                              "project": self.projects.folder_of(self.projects.of_recording(stamp)), "bytes": sum(f["size"] for f in listed), "files": listed,
                              # its place in its project's own folder, kept on the computer that fetches it
                              **({"home": home} if (home := projectfolder.said(folders[0])) else {})})
            return found
        def beside() -> list[dict[str, Any]]:
            # Each project's scripts and edit, for a computer that fetches the whole project (fetching.py)
            return [{**e, "files": [{"path": inside, "size": path.stat().st_size} for inside, path in e["files"]]}
                    for e in handover.extras(Path(self.media_dir))]
        await self.line_check.settled()         # an unfinished one is listed as its files are on the drive now
        sessions = await asyncio.get_event_loop().run_in_executor(None, look)
        projects = await asyncio.get_event_loop().run_in_executor(None, beside)
        raw = await asyncio.get_event_loop().run_in_executor(None, self._handover_raw)
        return web.json_response({"sessions": sessions, "projects": projects, "raw": raw}, headers={"Cache-Control": "no-store"})

    def _raw_folders(self, stamp: str) -> tuple[Path, Path | None] | None:
        """
        The prompter's folder and a recording's clips, for one whose edit isn't made: a computer may take it over as it
        is and do the rest (handover.raw). Not one that is being read or copied into now, nor one that was cleared.
        """
        job = self.pipeline.jobs.get(stamp)
        if job is None or self._handover_folders(stamp) is not None or job["facts"].get("cleared"):
            return None
        if any(job["stages"][stage]["state"] == "running" for stage in ("ingest", "conform")):
            return None
        if stamp == self.line_check.stamp and self.is_prompting and self.line_check.in_session:
            return None
        clips = self.shoots.clips(stamp)
        return Path(self.line_check.out_dir), clips if clips.is_dir() else None

    def _handover_raw(self) -> list[dict[str, Any]]:
        """The recordings whose edit isn't made, newest first, each with its files and what it was filmed for."""
        found = []
        for stamp in sorted(self.pipeline.jobs, reverse=True):
            folders = None if self.bin.gone(stamp) else self._raw_folders(stamp)
            listed = [{"path": inside, "size": path.stat().st_size} for inside, path in handover.raw(folders[0], stamp, folders[1])] if folders else []
            if not listed:
                continue
            about = handover.raw_about(folders[0], stamp)
            film = about.get("for") or {}
            part = film.get("part")
            order = [x["id"] for x in (self.projects.by_studio(film.get("project")) or {}).get("parts") or []]
            taken = self.pipeline.jobs[stamp]["facts"].get("taken_by")
            found.append({"stamp": stamp, **about, "project": self.projects.folder_of(self.projects.of_recording(stamp)),
                          "bytes": sum(f["size"] for f in listed), "files": listed,
                          **({"number": order.index(part) + 1} if part in order else {}), **({"taken_by": taken} if taken else {})})
        return found

    async def _handle_handover_taken(self, request: web.Request) -> web.Response:
        """
        A computer says it has the whole of an unfinished recording and carries on with it: POST {"stamp"}. It is
        noted with the recording here, so that nobody does the same work twice. Nothing here is removed.
        """
        try:
            data = await request.json()
        except ValueError:
            data = None
        stamp = str(data.get("stamp") or "") if isinstance(data, dict) else ""
        name = str(request.query.get("name") or "").strip()[:80] or "another computer"
        job = self.pipeline.jobs.get(stamp)
        if job is None or self._handover_refused(request) is not None or self._raw_folders(stamp) is None:
            return web.json_response({"error": "That recording isn't one to take over"}, status=404)
        job["facts"]["taken_by"] = {"name": name, "at": round(time.time())}
        self.pipeline.note(job, "ingest", f"Taken over by {name}, which does the rest")
        self.pipeline.save()
        await self._jobs_changed()
        return web.json_response({"ok": True})

    async def _handle_handover_file(self, request: web.Request) -> web.StreamResponse:
        """One file of a finished session: ?stamp=&path= (a path the list gave, and nothing else). Or of a project's scripts and edit: ?project=&path="""
        if request.query.get("project"):
            extra = await asyncio.get_event_loop().run_in_executor(
                None, lambda: handover.find_extra(Path(self.media_dir), request.query["project"], request.query.get("path", ""))
            ) if self._handover_refused(request) is None else None
            if extra is None:
                return web.json_response({"error": "That file is not part of a project here"}, status=404)
            self._computer(request)
            return web.FileResponse(extra, chunk_size=1 << 20)
        if request.query.get("raw"):
            stamp, wanted = request.query["raw"], request.query.get("path", "")
            folders = self._raw_folders(stamp) if self._handover_refused(request) is None else None
            path = await asyncio.get_event_loop().run_in_executor(
                None, lambda: handover.find_raw(folders[0], stamp, folders[1], wanted)) if folders else None
            if path is None:
                return web.json_response({"error": "That file is not part of a recording to take over"}, status=404)
            computer = self._computer(request)
            if computer is not None:
                computer["busy"] = time.time()
            return _Sending(path, stamp, self.copying_out)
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

    async def _handle_fetch(self, request: web.Request) -> web.Response:
        """
        A whole project fetched from the prompter on another machine (fetching.py). POST {"from": its address,
        "project": Studio's id for it, or its name} begins; GET says how far it has got.
        """
        if getattr(self, "fetching", None) is None:
            self.fetching = Fetching(self)
        if request.method == "POST":
            try:
                data = await request.json()
            except ValueError:
                data = None
            if not isinstance(data, dict):
                return web.json_response({"error": "Bad request"}, status=400)
            refused = self.fetching.start(data.get("from"), data.get("project"), data.get("all") is True, asyncio.get_running_loop(),
                                          self._cloud_gateway(request))
            if refused:
                return web.json_response({"error": refused}, status=409)
        state = self.fetching.state()
        if self.fetching.new_scripts():         # the scripts that came with it are shown on every screen, once
            await self._scripts_changed()
        return web.json_response(state, headers={"Cache-Control": "no-store"})

    async def _handle_fetch_others(self, _request: web.Request) -> web.Response:
        """The prompters on this network that a shoot could be fetched from (fetching.others)."""
        found = await asyncio.get_event_loop().run_in_executor(None, fetching_others)
        if self._cloud_on():        # the person's own cloud, where their other devices put what they filmed
            found = [{"address": "cloud", "name": "Your Google Drive", "kind": "cloud"}, *found]
        return web.json_response({"others": found}, headers={"Cache-Control": "no-store"})

    async def _handle_fetch_there(self, request: web.Request) -> web.Response:
        """What the prompter at ?from= has to fetch, before anything is copied (fetching.there)."""
        said = await asyncio.get_event_loop().run_in_executor(None, fetching_there, request.query.get("from", ""), self._cloud_gateway(request))
        return web.json_response(said, status=409 if said.get("error") and "from" not in said else 200, headers={"Cache-Control": "no-store"})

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
        self._storage_changed()
        return web.json_response({"freed": freed})

    # For the suite's other apps, such as the connector in GORILLAGEAR Studio: the screens use /ws

    async def _handle_scripts(self, _request: web.Request) -> web.Response:
        """The scripts there are, by project, and the one on screen."""
        found, projects = self._get_sample_scripts(), self.projects.state()
        listed = [s for group in ("saved", "extras", "samples") for s in found[group]]
        words = await asyncio.to_thread(self._count_words, listed)
        return web.json_response({
            "projects": [{"id": p["id"], "name": p["name"], "studio": p.get("studio") or "", "archived": bool(p.get("archived"))} for p in projects["projects"]],
            "current": projects["current"],
            "scripts": [{"title": s["title"], "filename": s["filename"], "source": s["source"], "path": s["path"],
                         "project": s.get("project", ""), "edited": s["edited"], "read": s["read"], "words": n}
                        for s, n in zip(listed, words, strict=True)],
            "loaded": self._loaded_script_info(), "prompting": self.is_prompting or self.free.on,
        }, headers={"Cache-Control": "no-store"})

    def _count_words(self, listed: list[dict[str, Any]]) -> list[int]:
        """How many words each script has. One is only read again once it was edited."""
        was, self._words = getattr(self, "_words", {}), {}
        for s in listed:
            key = (s["source"], s["filename"], s["edited"])
            if key not in was:
                try:
                    text = self._load_sample_script(s["filename"], s["source"]) or ""
                except (OSError, UnicodeDecodeError):       # gone since, or no text
                    text = ""
                was[key] = sum(any(c.isalnum() for c in w) for w in text.split())       # not a heading's # or a list's dash
            self._words[key] = was[key]
        return [self._words[s["source"], s["filename"], s["edited"]] for s in listed]

    async def _handle_script_add(self, request: web.Request) -> web.Response:
        """Save a new script: {name, text, project?, folder?, part?, edited?}. With a part, it is that part's script. Never over one that is there, and what is on screen stays there.

        `edited` (seconds) is when its words were last changed, for a copy from another machine, so it keeps its date."""
        data = await self._recorder_body(request)
        name, text, project = (str((data or {}).get(k) or "") for k in ("name", "text", "project"))
        if not name.strip() or not text.strip():
            return web.json_response({"error": "A script needs a name and some words"}, status=400)
        if len(text) > LONGEST_SCRIPT:
            return web.json_response({"error": "That script is too long"}, status=413)
        if project and self.projects.get(project) is None:
            return web.json_response({"error": "No such project"}, status=404)
        folder = self._saved_folder((data or {}).get("folder") or "")
        if folder is None:
            return web.json_response({"error": "No such folder"}, status=404)
        try:
            folder.mkdir(parents=True, exist_ok=True)
            target = self._new_saved_file(name, folder)
            with target.open("x", encoding="utf-8", newline="\n") as f:
                f.write(text)
            self.date_script(target, (data or {}).get("edited"))
        except OSError as e:
            logger.warning("Couldn't save the script: %s", e)
            return web.json_response({"error": "The script couldn't be saved"}, status=500)
        ref = {**self._saved_ref(target), "title": target.stem}
        self.projects.put_script(ref, project)
        await self._scripts_changed()
        part = (data or {}).get("part")
        why = await self._give_part(project, str(part), ref) if part else ""
        return web.json_response({**ref, **({"part_problem": why} if why else {})})

    @staticmethod
    def date_script(target: Path, edited: Any) -> None:
        """Give a script that was copied from another machine the date its words were last changed there. Anything but a real, past time is left."""
        if isinstance(edited, bool) or not isinstance(edited, (int, float)) or not 0 < edited <= time.time():
            return
        try:
            os.utime(target, (edited, edited))
        except OSError as e:
            logger.warning("Couldn't date the script: %s", e)

    async def _handle_script_open(self, request: web.Request) -> web.Response:
        """Put a script on screen: {filename, source}. Not while somebody reads."""
        data = await self._recorder_body(request) or {}
        filename, source = str(data.get("filename") or ""), str(data.get("source") or "")
        text = self._load_sample_script(filename, source) if source in ("saved", "extras", "samples") else None
        if text is None:
            return web.json_response({"error": "No such script"}, status=404)
        if self.is_prompting or self.free.on:
            return web.json_response({"error": "Somebody is reading. Stop first"}, status=409)
        await self._open_script(text, filename, source)
        await asyncio.sleep(0.4)            # for the screens to say what is on them now
        return web.json_response({"ok": True, "now": self.assist.now()})

    async def _handle_script_find(self, request: web.Request) -> web.Response:
        """The scripts in the lists with a line that has every one of the words in ?q=, and that line."""
        words = request.query.get("q", "")[:200].casefold().split()
        if len("".join(words)) < 2:
            return web.json_response({"found": []})
        listed = self._get_sample_scripts()
        refs = [(s["filename"], s["source"]) for group in ("saved", "extras", "samples") for s in listed[group]]

        def look() -> list[dict[str, str]]:
            found = []
            for filename, source in refs:
                try:
                    line = _line_with(self._load_sample_script(filename, source) or "", words)
                except (OSError, UnicodeDecodeError):       # gone since, or no text: the others are still looked in
                    continue
                if line:
                    found.append({"filename": filename, "source": source, "line": line})
            return found
        return web.json_response({"found": await asyncio.to_thread(look)}, headers={"Cache-Control": "no-store"})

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
        for item in self._extras() if source == "extras" else self._get_sample_scripts().get(source or "samples", []):
            if item["filename"] == filename:
                return item["name"]
        return Path(filename).stem

    def _drive_state(self) -> dict[str, Any]:
        """How the Google Drive folder stands, for the remote to say in words."""
        drive = getattr(self, "drive", None)
        if drive is None:
            return {"on": False, "checking": False, "problem": "", "ago": None, "waiting": self.drive_waiting}
        return {"on": True, "waiting": self.drive_waiting, "checking": self.drive_task is not None and not self.drive_task.done(),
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

    async def _saved_moved(self, old: dict[str, str], target: Path, parts: dict[str, str] | None = None) -> None:
        """A saved script has a new path: its recordings, the screen and the parts it is for follow (`parts`: those go to another)."""
        new = self._saved_ref(target)
        self.line_check.rename_ref(old, new, target.stem)
        self._parts_follow(old, parts or new)
        self.projects.moved(old, new)
        self.imports.moved(old["filename"], new["filename"])
        self.free.moved(old, new, target.stem)
        if self.loaded_script_source == "saved" and self.loaded_script_filename == old["filename"]:
            self._set_loaded(new["filename"], "saved")

    # ---------------------------------------- Studio's projects and their parts

    def _project_for(self, ref: dict[str, str] | None) -> str:
        """The project a recording begun now goes into: that of the part being filmed, else its script's, else the one in use."""
        film = self.projects.filming
        project = self.projects.by_studio(film["project"]) if film else None
        return str(project["id"]) if project else self.projects.of_script(ref) or self.projects.current

    def _filmed_for(self, stamp: str, about: dict[str, Any]) -> dict[str, Any] | None:
        """
        What a recording was filmed for, by Studio's ids: its part and project, as its session says, or else only the
        project it is in here, if that is one of Studio's. None: it is no project of Studio's.
        """
        said = about.get("for")
        if isinstance(said, dict) and said.get("project") and said.get("part"):
            return said
        project = self.projects.get(self.projects.of_recording(stamp)) or {}
        return {"project": project["studio"], "project_name": project.get("name", "")} if project.get("studio") else None

    def _home_of(self, stamp: str, about: dict[str, Any]) -> Path | None:
        """Where a new recording's folder is made: in its part's folder in its project's (projectfolder.py), else with the sessions."""
        filmed = self._filmed_for(stamp, about)
        if filmed is None:
            return None
        project = self.projects.by_studio(filmed["project"]) or {}
        order = [x["id"] for x in project.get("parts") or []]
        number = order.index(filmed["part"]) + 1 if filmed.get("part") in order else 0
        try:
            return projectfolder.home(Path(self.media_dir), filmed, number)
        except OSError as e:
            print(f"[SHOOT] {stamp} goes with the sessions: its project's folder couldn't be made ({e.strerror or e})")
            return None

    def _for_this_part(self, said: object) -> bool:
        """Whether a recording is of the part being filmed, since Record was last pressed (or no part is)."""
        film = self.projects.filming
        return film is None or (isinstance(said, dict) and (said.get("part"), said.get("from")) == (film["part"], film["from"]))

    def _fresh_for_part(self) -> bool:
        """The recording in hand is of something else than the part being filmed: it is put away, and the next one is new."""
        if self.is_prompting and self.line_check.in_session:
            return False
        if self.line_check.file is None or self._for_this_part(self.line_check.film):
            return False
        self.line_check.close()
        return True

    async def _handle_studio_projects(self, request: web.Request) -> web.Response:
        """
        Studio, on this same computer, says which projects there are, with their parts, and which part is being filmed: see
        Projects.from_studio. It is told which projects are only here. A web page can't ask: its browser says where it is from.
        """
        if request.remote not in ("127.0.0.1", "::1") or request.url.host not in HERE or "Origin" in request.headers or (
                self.gate is not None and self.gate.is_public(request)):
            return web.json_response({"error": "Only Studio on this computer can do that"}, status=403)
        data = await self._recorder_body(request)
        if data is None or not isinstance(data.get("projects"), list):
            return web.json_response({"error": "Bad request"}, status=400)
        await self._studio_said(data)
        return web.json_response({"only_here": [{"id": p["id"], "name": p["name"]} for p in self.projects.listed() if not p.get("studio")]})

    def _only_studio_here(self, request: web.Request) -> bool:
        """Whether this is Studio on this same computer asking, and no web page."""
        return request.remote in ("127.0.0.1", "::1") and request.url.host in HERE and "Origin" not in request.headers and not (
            self.gate is not None and self.gate.is_public(request))

    async def _handle_cloud(self, request: web.Request) -> web.Response:
        """Whether the projects are kept in the cloud from here, and how the last look went."""
        return web.json_response({**self.cloud.state(), "shoots": self.cloud_shoots.state()}, headers={"Cache-Control": "no-store"})

    async def _handle_copy_setup(self, request: web.Request) -> web.Response:
        """
        Copy my setup, for Studio on this same computer only (see copysetup.py). POST /copy-setup/give {"accounts": true}
        answers with what is copied, the keys in it. POST /copy-setup/take puts the same in here.
        """
        if not self._only_studio_here(request):
            return web.json_response({"error": "Only Studio on this computer can do that"}, status=403)
        data = await self._recorder_body(request)
        if data is None:
            return web.json_response({"error": "Bad request"}, status=400)
        if request.path.endswith("/give"):
            return web.json_response(copysetup.give(self, data.get("accounts") is True), headers={"Cache-Control": "no-store"})
        if self.is_prompting:
            return web.json_response({"error": "Not while somebody is reading. Stop first"}, status=409)
        try:
            await copysetup.take(self, data)
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=400)
        except OSError:
            return web.json_response({"error": "Couldn't save it. Is the disk full?"}, status=500)
        return web.json_response({"ok": True})

    async def _handle_cloud_orders(self, request: web.Request) -> web.Response:
        """
        Studio, on this same computer, gives what it knows of the projects (as it shares them with a linked machine) to
        be kept in the cloud under this device's name: POST {"device", "name", "shared"}. It is answered with what each
        other device of this person last put there, which Studio joins with its own. See cloud.py.
        """
        if not self._only_studio_here(request):
            return web.json_response({"error": "Only Studio on this computer can do that"}, status=403)
        data = await self._recorder_body(request)
        if data is None or not isinstance(data.get("shared"), dict) or not isinstance(data.get("device"), str):
            return web.json_response({"error": "Bad request"}, status=400)
        try:
            mine = await asyncio.to_thread(self._cloud_scripts)
            others = await self.cloud.exchange(data["device"], str(data.get("name") or ""), data["shared"], mine)
        except CloudError as e:
            return web.json_response({"error": str(e), **self.cloud.state()}, status=409)
        self._cloud_device = (data["device"], str(data.get("name") or ""), time.time())
        if self._cloud_up is None or self._cloud_up.done():         # the recordings follow, without holding Studio up
            self._cloud_up = asyncio.get_running_loop().create_task(self._cloud_shoots_up())
        took = await self._take_cloud_scripts(others)
        return web.json_response({"others": [{k: v for k, v in o.items() if k != "scripts"} for o in others], "scripts": took,
                                  **self.cloud.state(), "shoots": self.cloud_shoots.state()})

    def _cloud_on(self) -> bool:
        """Whether Studio here keeps the projects in the cloud: it asked within the last few minutes."""
        return self._cloud_device is not None and time.time() - self._cloud_device[2] < 300

    def _cloud_raw(self) -> list[tuple[dict[str, Any], dict[str, Path]]]:
        """
        The recordings whose edit isn't made, as another device is told of them (_handover_raw), each with where its
        files are here. Without the cameras' clips, which are too big to go by themselves, and not one that another
        device has taken over.
        """
        found = []
        for stamp in sorted(self.pipeline.jobs):
            folders = self._raw_folders(stamp)
            if folders is None or self.bin.gone(stamp) or self.pipeline.jobs[stamp]["facts"].get("taken_by"):
                continue
            paths = dict(handover.raw(folders[0], stamp, None))
            if not paths:
                continue
            about = handover.raw_about(folders[0], stamp)
            film = about.get("for") or {}
            part = film.get("part")
            order = [x["id"] for x in (self.projects.by_studio(film.get("project")) or {}).get("parts") or []]
            listed = [{"path": inside, "size": path.stat().st_size} for inside, path in paths.items()]
            found.append(({"stamp": stamp, **about, "project": self.projects.folder_of(self.projects.of_recording(stamp)),
                           "files": listed, **({"number": order.index(part) + 1} if part in order else {})}, paths))
        return found

    async def _cloud_shoots_up(self) -> None:
        """Put the recordings that aren't edited yet in the cloud, and note the ones another device has taken over."""
        if self._cloud_device is None:
            return
        try:
            await self.line_check.settled()
            self.pipeline.sync(self._recordings_into())         # one read just now is a recording like the others
            raw = await asyncio.to_thread(self._cloud_raw)
            taken = await self.cloud_shoots.up(self._cloud_device[0], self._cloud_device[1], raw)
        except CloudError as e:
            logger.info("The recordings couldn't be put in the cloud: %s", e)
            return
        except Exception:
            logger.exception("The recordings couldn't be put in the cloud")
            return
        changed = False
        for stamp, by in taken.items():
            job = self.pipeline.jobs.get(stamp)
            if job is not None and not job["facts"].get("taken_by"):
                job["facts"]["taken_by"] = {"name": by, "at": round(time.time())}
                self.pipeline.note(job, "ingest", f"Taken over by {by}, which does the rest")
                changed = True
        if changed:
            self.pipeline.save()
            await self._jobs_changed()

    def _cloud_gateway(self, request: web.Request) -> str:
        """This prompter's own address for the cloud, which it answers for as another machine's prompter answers for itself."""
        at = request.transport.get_extra_info("sockname") if request.transport is not None else None     # the port it is really on
        return f"http://127.0.0.1:{at[1] if at else self.port}/cloud"

    async def _handle_cloud_handover(self, request: web.Request) -> web.Response:
        """
        The recordings the person's other devices put in the cloud, as /handover lists a machine's own, for the fetch
        that runs here (fetching.py). Only this computer may ask.
        """
        if not self._only_studio_here(request):
            return web.json_response({"error": "Only this computer can ask that"}, status=403)
        try:
            raw = await self.cloud_shoots.there(self._cloud_device[0] if self._cloud_device else "")
        except CloudError as e:
            return web.json_response({"sessions": [], "projects": [], "raw": [], "why": str(e)}, headers={"Cache-Control": "no-store"})
        return web.json_response({"sessions": [], "projects": [], "raw": raw}, headers={"Cache-Control": "no-store"})

    async def _handle_cloud_file(self, request: web.Request) -> web.StreamResponse:
        """One file of a recording in the cloud: ?raw=<stamp>&path= (a path the list gave, and nothing else)."""
        if not self._only_studio_here(request):
            return web.json_response({"error": "Only this computer can ask that"}, status=403)
        file = self.cloud_shoots.file(request.query.get("raw", ""), request.query.get("path", ""))
        if file is None:
            return web.json_response({"error": "No such file"}, status=404)
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None, sock_connect=30, sock_read=120)) as http, \
                    self.cloud.drive.stream(http, file, request.headers.get("Range")) as r:
                out = web.StreamResponse(status=r.status, headers={k: r.headers[k] for k in ("Content-Length", "Content-Range") if k in r.headers})
                await out.prepare(request)
                async for block in r.content.iter_chunked(1 << 16):
                    await out.write(block)
                await out.write_eof()
                return out
        except (CloudError, aiohttp.ClientError, asyncio.TimeoutError) as e:
            return web.json_response({"error": str(e) or "Google Drive couldn't be reached"}, status=502)

    async def _handle_cloud_taken(self, request: web.Request) -> web.Response:
        """This computer has the whole of a recording from the cloud: POST {"stamp"}. Word of it is left there."""
        if not self._only_studio_here(request):
            return web.json_response({"error": "Only this computer can ask that"}, status=403)
        try:
            data = await request.json()
        except ValueError:
            data = None
        stamp = str(data.get("stamp") or "") if isinstance(data, dict) else ""
        by = (self._cloud_device[1] if self._cloud_device else "") or str(request.query.get("name") or "") or "another device"
        try:
            done = await self.cloud_shoots.taken(stamp, by)
        except CloudError as e:
            return web.json_response({"error": str(e)}, status=502)
        return web.json_response({"ok": True}) if done else web.json_response({"error": "That recording isn't one to take over"}, status=404)

    def _cloud_scripts(self) -> list[dict[str, Any]]:
        """The saved scripts of the projects Studio knows, as this device's file in the cloud carries them."""
        saved, listed = self.saved_dir.resolve(), []
        for project in self.projects.data["projects"]:
            for _key, path in self.projects.scripts_in(project["id"]) if project.get("studio") else []:
                with contextlib.suppress(ValueError):         # one that isn't a saved script stays on its own device
                    listed.append((str(project["studio"]), path.resolve().relative_to(saved).as_posix(), path))
        return scripts_to_give(listed, self._cloud_marks())

    def _cloud_marks(self) -> dict[str, str]:
        """Each script's words as this device and the cloud last agreed on them (cloud.take_scripts)."""
        try:
            marks = json.loads((Path(self.takes_dir) / "cloud-scripts.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return {k: v for k, v in marks.items() if isinstance(v, str)} if isinstance(marks, dict) else {}

    async def _take_cloud_scripts(self, others: list[dict[str, Any]]) -> int:
        """The other devices' scripts become scripts of this prompter, in their projects (cloud.take_scripts). How many."""
        file, marks = Path(self.takes_dir) / "cloud-scripts.json", self._cloud_marks()
        was = dict(marks)
        written = take_scripts(others, self.saved_dir, marks, lambda sid: self.projects.by_studio(sid) is not None)
        for sid, path, new in written:
            project = self.projects.by_studio(sid)
            if new and project is not None:
                self.projects.put_script(self._saved_ref(path), project["id"], by="cloud")
            else:
                self.projects.edited(self._saved_ref(path))
        if marks != was:
            with contextlib.suppress(OSError):
                file.write_text(json.dumps(marks), encoding="utf-8")
        if written:
            await self._projects_changed()
        return len(written)

    async def _studio_said(self, data: dict[str, Any]) -> None:
        was = json.dumps(self.projects.state())
        binned = await self.bin.said(data.get("projects"), data.get("bin"))
        if self.projects.from_studio(data.get("projects"), data.get("filming")):
            self._opened_by_hand = False
        self.projects.put_away()
        # The clock is on the ready screen's side here: while somebody reads, theirs is carried on until they stop
        if not self.is_prompting and not self.free.on and not self._opened_by_hand and self._fresh_for_part():
            await self.broadcast({"type": "line_check_state", **self.line_check.state()})
        if binned or json.dumps(self.projects.state()) != was:
            await self._projects_changed()
        if binned:
            await self.broadcast({"type": "line_check_state", **self.line_check.state()})
            await self._jobs_changed()

    async def _ask_studio_projects(self) -> None:
        """At start-up: what changed in Studio while this was closed. If Studio isn't open, it says so itself when it is."""
        said, why = await suite.ask_studio("prompter/projects")
        if not why:
            await self._studio_said(said)
            if "bin" in said:
                await self.bin.hand_over()

    async def _give_part(self, pid: object, part: str, ref: dict[str, Any] | None) -> str:
        """A part's script, or none, as chosen here. Why not, in words ("" if it was done)."""
        project = self.projects.get(pid)
        if project is None or not project.get("studio") or self.projects.part(pid, part) is None:
            return "That part isn't there any more"
        script = {k: str(ref.get(k) or "") for k in ("title", "filename", "source")} if ref else {"title": "", "filename": "", "source": ""}
        if ref and not script["title"]:
            script["title"] = self._script_display(script["filename"], script["source"])
        return (await suite.ask_studio(f"projects/{project['studio']}/parts/{part}", {"script": script}))[1]

    def _parts_follow(self, old: dict[str, str] | None, new: dict[str, str]) -> None:
        """A script has another name, place or copy: the parts that have it are told, in their own time."""
        parts = self.projects.parts_with(old)
        if not parts:
            return
        script = {**new, "title": self._script_display(new["filename"], new["source"])}

        async def tell() -> None:
            for project, part in parts:
                await suite.ask_studio(f"projects/{project}/parts/{part}", {"script": script})
        task = asyncio.get_running_loop().create_task(tell())
        self._log_tasks.add(task)
        task.add_done_callback(self._log_tasks.discard)

    async def _part_do(self, do: str, pid: str, data: dict[str, Any]) -> tuple[str | None, str]:
        """What is asked of a project's parts: part_make or part_rename (name), part_film, part_finish, part_remove or part_script (script, or none). (the part, why not)."""
        project, part = self.projects.get(pid) or {}, str(data.get("part") or "")
        if do == "part_finish":
            return None, (await suite.ask_studio("filming", {}))[1]
        if not project.get("studio"):
            return None, "That project isn't in Studio"
        if do == "part_make":
            said, why = await suite.ask_studio(f"projects/{project['studio']}/parts", {"name": str(data.get("name") or "")})
            return str(said.get("id") or ""), why
        if do == "part_rename":
            return part, (await suite.ask_studio(f"projects/{project['studio']}/parts/{quote(part, safe='')}", {"name": str(data.get("name") or "")}))[1]
        if do == "part_remove":         # into Studio's recycle bin, with what is in it
            return part, (await suite.ask_studio(f"projects/{project['studio']}/parts/{quote(part, safe='')}/remove", {}))[1]
        if do == "part_film":
            if self.is_prompting or self.free.on:
                return part, "Somebody is reading. Stop first"
            said, why = await suite.ask_studio("filming", {"project": project["studio"], "part": part, "from": suite.APP})
            if said.get("script") == "not":
                await self.broadcast({"type": "recorder_warning", "message": f"Its script isn't up: {str(said.get('why') or '').rstrip('.')}"})
            return part, why
        script = data.get("script")
        ref = script if isinstance(script, dict) and script.get("filename") else None
        why = await self._give_part(pid, part, ref)
        if not why and ref and not self.projects.of_script(ref) and ref.get("source") != "samples":
            self.projects.put_script(ref, pid)
        return part, why

    # ------------------------------------------------- projects (projects.py)

    async def _projects_changed(self, scripts: bool = True) -> None:
        await self.broadcast({"type": "projects", **self.projects.state()})
        if scripts:
            await self._scripts_changed()

    async def _on_project_message(self, ws: web.WebSocketResponse | None, data: dict[str, object]) -> None:
        """
        What the library asks of the projects: {"do": choose, make, rename, remove, put, undo, let_go, group, group_make,
        group_rename or group_remove, or part_make, part_rename, part_film, part_finish, part_remove or part_script (_part_do)}. No file is touched by any of them. What can be undone is answered with a number.
        """
        projects, do = self.projects, str(data.get("do") or "")
        pid, name = str(data.get("id") or ""), data.get("name")
        undo: tuple[str, Any] | None = None
        made: str | None = None
        ok, why = True, ""
        if do.startswith("part_"):
            made, why = await self._part_do(do, pid, data)
            ok = not why
        elif do == "choose":
            ok = projects.choose(pid)
        elif do == "make":
            made = projects.make(name)
            if made is not None:
                await self._make_in_studio(made)
            ok = made is not None and (not data.get("group") or projects.put_in_group(made, str(data["group"])))
        elif do == "rename":
            ok = projects.rename(pid, name)
            sid = (projects.get(pid) or {}).get("studio")
            if ok and sid:
                why = (await suite.ask_studio(f"projects/{sid}", {"name": (projects.get(pid) or {}).get("name")}))[1]
        elif do == "remove":
            sid = (projects.get(pid) or {}).get("studio")
            try:
                if sid:                 # one of the suite's: Studio puts it in the bin, and says so here
                    why = (await suite.ask_studio(f"projects/{sid}/remove", {}))[1]
                    ok, undo = not why, ("studio", sid)
                else:
                    await self.bin.delete_project(pid)
                    undo = ("bin", pid)
            except (BinRefused, OSError) as e:
                ok, why = False, str(e) if isinstance(e, BinRefused) else "The disk couldn't be written to"
        elif do == "group":
            was = bool((projects.get(pid) or {}).get("archived"))
            ok = projects.put_in_group(pid, str(data.get("group") or ""))
            now, sid = bool((projects.get(pid) or {}).get("archived")), (projects.get(pid) or {}).get("studio")
            if ok and sid and now != was:
                # Put away or brought back: in Studio too. If Studio is closed or older, it holds here all the same
                await suite.ask_studio(f"projects/{sid}", {"archived": now})
        elif do == "group_make":
            made = projects.make_group(name)
            ok = made is not None and (not pid or projects.put_in_group(pid, made))
        elif do == "group_rename":
            ok = projects.rename_group(pid, name)
        elif do == "group_remove":
            ok = projects.remove_group(pid)
        elif do == "let_go":
            projects.let_go(str(data.get("key") or ""))
        elif do in ("import", "unimport", "drive_keep"):
            ok, undo = self._drive_do(do, data)
            if do == "import" and ok and data.get("part") and undo:      # for one part: the script chosen is that part's
                ref = {"filename": (self._drive_ids() or {}).get(undo[1][0], ""), "source": "extras"}
                why = await self._give_part(projects.current, str(data["part"]), ref)
        elif do in ("drive_use", "drive_own"):
            ok = await (self._drive_use(pid) if do == "drive_use" else self._drive_own(pid))
        elif do == "undo":
            what, held = self.projects_undo.pop(str(data.get("undo") or ""), ("", None))
            back = [self._drive_undo(what, held)] if what in ("import", "unimport", "drive_keep") else [await self._unbin(what, held)] if what in ("studio", "bin") else [self._put(item, was) for item, was in held or []]
            ok = bool(what) and all(back)
        if do in ("put", "make") and ok:
            items = data.get("items")
            items = [i for i in items if isinstance(i, dict)][:2000] if isinstance(items, list) else []
            before = [(i, projects.of_recording(i["stamp"]) if i.get("stamp") else projects.of_script(i)) for i in items]
            done = [self._put(i, made or pid) for i in items]
            ok = all(done)
            if items:
                undo = ("put", [b for b, went in zip(before, done, strict=True) if went])
        token = ""
        if ok and undo is not None:
            self._undo_count += 1
            token = str(self._undo_count)
            self.projects_undo[token] = undo
            for old in list(self.projects_undo)[:-20]:
                del self.projects_undo[old]
        if ws is not None:
            await ws.send_json({"type": "project_done", "do": do, "ok": ok, "id": made or pid, "undo": token, **({"why": why} if why else {})})
        await self._projects_changed(do not in ("choose", "rename", "group", "group_make", "group_rename", "group_remove"))

    async def _unbin(self, what: str, pid: str) -> bool:
        """A project deleted a moment ago is back, with what went with it."""
        if what == "studio":
            return not (await suite.ask_studio(f"projects/{pid}/bin", {"do": "restore"}))[1]
        try:
            await self.bin.restore_project(pid)
        except (BinRefused, OSError):
            return False
        return True

    async def _make_in_studio(self, pid: str) -> None:
        """A project made here is one of the suite's: Studio keeps it too, if it is open. Without Studio it is only here, as ever."""
        project = self.projects.get(pid)
        if project is None or project.get("studio"):
            return
        if (await suite.ask_studio("prompter/projects"))[1]:
            return                          # not open, or from before it told us of its projects (0.16.0)
        self.projects.going.add(pid)
        try:
            said, _why = await suite.ask_studio("projects", {"name": project["name"]})
        finally:
            self.projects.going.discard(pid)
        if said.get("id") and self.projects.by_studio(said["id"]) is None:      # Studio may have said so already
            self.projects.link(pid, str(said["id"]))

    def _put(self, item: dict[str, Any], pid: str) -> bool:
        stamp = item.get("stamp")
        if stamp:
            return self.line_check.read_recording(stamp) is not None and self.projects.put_recording(str(stamp), pid)
        return self.projects.put_script(item, pid if self.projects.get(pid) else "")

    async def _on_new_script_message(self, _ws: web.WebSocketResponse | None, data: dict[str, object]) -> None:
        """Make an empty saved script (just its heading) and put it on screen. With a `part`, it is the script of that part of the project in use."""
        folder = self._saved_folder(data.get("folder") or "")
        if folder is None or self.is_prompting:
            return
        name = _safe_name(str(data.get("name") or "")) if str(data.get("name") or "").strip() else "New script"
        try:
            folder.mkdir(parents=True, exist_ok=True)
            target = self._new_saved_file(name, folder)
            text = f"# {target.stem}\n\n"
            target.write_text(text, encoding="utf-8", newline="\n")
            self.projects.put_script(self._saved_ref(target), self.projects.current)
        except OSError as e:
            logger.warning("Couldn't make the script: %s", e)
            return
        await self._open_script(text, self._saved_ref(target)["filename"], "saved")
        if data.get("part"):
            why = await self._give_part(self.projects.current, str(data["part"]), self._saved_ref(target))
            if why:
                await self.broadcast({"type": "recorder_warning", "message": why})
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
        if fresh:       # its own copy of a Drive script or a sample goes where that one is
            self._edited_drive(target) or self._label_like(target, self._loaded_script_info())
        else:
            self.projects.edited(self._saved_ref(target))
        self._set_loaded(self._saved_ref(target)["filename"], "saved")
        return fresh

    def _edited_drive(self, target: Path) -> bool:
        """An imported script was edited: the copy just saved stands for it, in its project and with its recordings."""
        ref = self._loaded_script_info()
        fid = self._drive_id_of(ref)
        if ref is None or fid is None or fid not in self._drive_used() or self._drive_mine(fid):
            return False
        self.imports.add(fid, ref["filename"])      # in use from before there were imports, and not noted yet
        new = self._saved_ref(target)
        self.projects.put_script(new, self.projects.of_script(ref))
        self._parts_follow(ref, new)
        stamps = [r["stamp"] for r in self.line_check.recordings() if r.get("script") == ref]
        self.imports.edited(fid, new["filename"], self._drive_base, self.line_check.give_to(stamps, ref, new))
        return True

    def _label_like(self, target: Path, ref: object) -> None:
        """A saved script made from another saved one is in that one's project; brought in from elsewhere, in the one chosen."""
        mine = isinstance(ref, dict) and ref.get("source") == "saved"
        self.projects.put_script(self._saved_ref(target), self.projects.of_script(ref) or ("" if mine else self.projects.current))

    def _keep_scripts(self) -> None:
        """A copy of each script of Studio's projects is kept in the project's own folder (projectfolder.py). On a thread."""
        with self._keeping_scripts:
            for project in self.projects.listed():
                if not project.get("studio"):
                    continue
                try:
                    projectfolder.keep_scripts(Path(self.media_dir), project["studio"], project["name"], self.projects.scripts_in(project["id"]))
                except OSError as e:
                    print(f"[PROJECT] {project['name']}: its scripts couldn't be copied into its folder ({e.strerror or e})")

    async def _scripts_changed(self) -> None:
        await self.broadcast({"type": "scripts_refreshed", "samples": self._get_sample_scripts(),
                              "loadedScript": self._loaded_script_info()})
        # Off the loop: it reads each script's file, and a slow drive must not hold the screens up
        task = asyncio.get_running_loop().create_task(asyncio.to_thread(self._keep_scripts))
        self._log_tasks.add(task)
        task.add_done_callback(self._log_tasks.discard)

    async def _open_script(self, text: str, filename: str | None, source: str | None,
                           stamp: str | None = None, carry_on: bool = False) -> None:
        """
        Put a script on screen, and with it its recording: the one asked
        for, else the latest made of that script file (while a part of
        Studio's running order is being filmed, only one of that part,
        unless told to `carry_on`). The recording in hand is put away
        first (it is all on disk).
        """
        check = self.line_check
        check.close()
        if stamp is not None and self.clearing_page.cleared(stamp):
            stamp = None                    # its files are only on Google Drive now: its script opens, for a new session
        self._opened_by_hand = stamp is not None or carry_on
        self.script_text = text
        self._drive_base, self.drive_waiting = mark(text) if source == "extras" else "", False
        self._set_loaded(filename, source)
        stamp = stamp or check.find_recording(check.script_ref)
        about = check.read_recording(stamp)
        if about is not None and not self._opened_by_hand and not self._for_this_part(about.get("for")):
            about = None                    # each Record makes a recording of its own, also of a script read before
        if about is not None:
            # The takes sit on the lines of the script as it was; from there
            # they follow it to how it reads now
            was = str(about.get("text") or "")
            check.set_script(render_script_with_word_indices(was)[2], was)
            check.adopt(stamp or "")
        if not self.is_prompting:
            self.take_log.position = 0
        await self._render_and_broadcast_script()
        if self.is_prompting:
            check.start_session()
        await self.broadcast({"type": "line_check_state", **check.state()})

    async def close_script(self) -> None:
        """Take the script off every screen, with nothing in its place. Its file and its recordings stay."""
        await self._open_script("", None, None)

    async def _on_close_script_message(self, _ws: web.WebSocketResponse | None, _data: dict[str, object]) -> None:
        if self.is_prompting or self.free.on:
            await self.broadcast({"type": "recorder_warning", "message": "Stop first, then close the script"})
            return
        await self.close_script()

    async def restore_last(self) -> None:
        """At start-up: back to the script and recording last worked on."""
        latest = None if self.script_text else next(iter(self.line_check.recordings()), None)
        if latest is not None:
            await self._on_open_recording_message(None, {"stamp": latest["stamp"]})
            self._opened_by_hand = False
            self._fresh_for_part()
        await self._ask_studio_projects()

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
        why = ("That session is being made: stop first, then delete it" if (self.is_prompting or self.free.on) and stamp == self.line_check.stamp
               else "A computer is copying that session: wait for it, then delete" if self.copying_out.get(stamp) else "")
        if why:
            await self.broadcast({"type": "recorder_warning", "message": why})
            return
        # Discarded straight after the read: what was queued for it, and its cleaning if that has begun, is called off first
        if data.get("force") is True and not self.is_prompting:
            await self.pipeline.drop(str(data.get("stamp")))
        if self.line_check.read_recording(stamp) is None or self.bin.gone(stamp):
            return
        await self.bin.put_recording(stamp)                 # nothing of it is removed: it can be restored (bin.py)
        await self.pipeline.pause(stamp)                    # and what was being done for it stops until it is
        if self.line_check.stamp == stamp:
            self.line_check.close()
        await self.broadcast({"type": "line_check_state", **self.line_check.state()})
        await self._jobs_changed()

    async def _on_restore_recording_message(self, _ws: web.WebSocketResponse | None, data: dict[str, object]) -> None:
        """Undo: a session just deleted is back in the lists."""
        try:
            await self.bin.restore_recording(str(data.get("stamp")))
        except (BinRefused, OSError) as e:
            await self.broadcast({"type": "recorder_warning", "message": str(e) if isinstance(e, BinRefused) else "The session couldn't be put back"})
            return
        await self.broadcast({"type": "line_check_state", **self.line_check.state()})
        await self._jobs_changed()

    async def _on_new_recording_message(self, _ws: web.WebSocketResponse | None,
                                        _data: dict[str, object]) -> None:
        """Put the recording in hand away and begin another of the same script."""
        self.line_check.close()
        self._opened_by_hand = False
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
        self._label_like(target, self._loaded_script_info())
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

    @staticmethod
    def clean_name(name: object) -> str:
        """A name typed by hand, fit for a file, or "" for none."""
        return _safe_name(name) if isinstance(name, str) and name.strip(" .") else ""

    async def rename_recording(self, stamp: object, name: object) -> bool:
        """
        Another name for a recording. A freestyle's script is of that recording only, so it gets the name too; any
        other script keeps its own. Its files on the prompter, and its folder where it was sent, stay as they are.
        """
        name, about = self.clean_name(name), self.line_check.read_recording(stamp)
        if not name or about is None:
            return False
        ref = about.get("script") if isinstance(about.get("script"), dict) else {}
        if ref.get("source") == "saved" and str(ref.get("filename")).startswith("Freestyle/") and self._saved_file(ref.get("filename")):
            await self._on_rename_script_message(None, {"filename": ref["filename"], "name": name})
        elif self.line_check.name_recording(str(stamp), name):
            await self._scripts_changed()
        else:
            return False
        return True

    async def _on_rename_recording_message(self, _ws: web.WebSocketResponse | None, data: dict[str, object]) -> None:
        if not await self.rename_recording(data.get("stamp"), data.get("name")):
            await self.broadcast({"type": "recorder_warning", "message": "That session couldn't be renamed"})
        await self.broadcast(self.free.state())

    async def _on_freestyle_name_message(self, _ws: web.WebSocketResponse | None, data: dict[str, object]) -> None:
        await self.free.call(data.get("name"), str(data.get("which") or ""))

    async def _on_delete_script_message(self, _ws: web.WebSocketResponse | None,
                                        data: dict[str, object]) -> None:
        """Delete a saved script. Its recordings stay: each holds the script as it was read."""
        try:
            await self.put_script_away(data.get("filename"))
        except (BinRefused, OSError) as e:
            logger.warning("Couldn't delete the script: %s", e)
            await self.broadcast({"type": "recorder_warning", "message": str(e) if isinstance(e, BinRefused) else "The script couldn't be deleted"})
            return
        await self._scripts_changed()

    async def put_script_away(self, filename: object, state: str = "deleted", by: str = "") -> str:
        """A saved script into the bin or the Archive (bin.py). `by`: the project or part it goes with. What to restore it by."""
        target = self._saved_file(filename)
        if target is None:
            raise BinRefused("That script isn't there any more")
        was = self._saved_ref(target)["filename"]
        loaded = self.loaded_script_source == "saved" and self.loaded_script_filename == was
        if loaded and self.is_prompting:
            raise BinRefused("That script is being read: stop first, then delete it")
        held, st = target.read_bytes(), target.stat()
        fid = self.imports.of_mine(was)             # made from a Drive one: that is out of the lists too, and still in Drive
        bid = self.bin.keep_script(was, held, (st.st_atime_ns, st.st_mtime_ns), self.projects.of_script({"filename": was, "source": "saved"}),
                                   state, by, (fid, self.imports.scripts.get(fid)) if fid else None)
        try:
            target.unlink()
        except OSError:
            self.bin.forget_script(bid)
            raise
        self.projects.deleted({"filename": was, "source": "saved"})
        if fid:
            self.imports.drop(fid)
        self.deleted_scripts[was] = {"id": bid, "held": held, "loaded": loaded}
        if loaded:
            self._set_loaded(None, None)
        return bid

    async def _on_restore_script_message(self, _ws: web.WebSocketResponse | None, data: dict[str, object]) -> None:
        """Undo: a script deleted here is put back where it was, and its recordings are its again."""
        was = str(data.get("filename") or "")
        kept = self.deleted_scripts.get(was)
        try:
            if kept is None:
                raise BinRefused("That script isn't in the bin any more")
            ref = await self.bin.restore_script(kept["id"])
        except (BinRefused, OSError) as e:
            logger.warning("Couldn't put the script back: %s", e)
            await self.broadcast({"type": "recorder_warning", "message": str(e) if isinstance(e, BinRefused) else "The script couldn't be put back"})
            return
        del self.deleted_scripts[was]
        # It was on screen, and nothing else has been put there since
        if kept["loaded"] and self.loaded_script_filename is None and self.script_text.strip() == kept["held"].decode("utf-8", "replace").replace("\r\n", "\n").strip():
            self._set_loaded(ref["filename"], "saved")
        await self._scripts_changed()

    async def _on_copy_script_message(self, ws: web.WebSocketResponse | None, data: dict[str, object]) -> None:
        ref = await self.copy_script(str(data.get("filename") or ""), str(data.get("source") or ""))
        if ref and ws is not None:
            await ws.send_json({"type": "script_copied", **ref})

    async def copy_script(self, filename: str, source: str, project: str | None = None) -> dict[str, str] | None:
        """A saved copy of any script in the list, in the same project or in the one given. What is on screen stays as it is."""
        text = self._load_sample_script(filename, source)
        if text is None:
            return None
        mine = self._saved_file(filename) if source == "saved" else None
        try:
            self.saved_dir.mkdir(parents=True, exist_ok=True)
            target = self._new_saved_file(Path(filename).stem + (" copy" if mine else ""), mine.parent if mine else None)
            target.write_text(text, encoding="utf-8", newline="\n")
        except OSError as e:
            logger.warning("Couldn't copy the script: %s", e)
            return None
        ref = self._saved_ref(target)
        if project is None:
            self._label_like(target, {"filename": filename, "source": source})
        else:
            self.projects.put_script(ref, project)
        await self._scripts_changed()
        return ref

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
            return web.Response(status=404, text="No sound was kept for that read")
        # Take numbers start again each session: never serve a stale copy
        return web.FileResponse(path, headers={"Cache-Control": "no-cache"})

    # --------------------------------------------------------------- recorder

    def _recorder_log(self, camera: str, event: str, t: float | None = None, **more: Any) -> None:
        """What a camera did and when, kept with the recording for syncing its clips."""
        events = self.line_check.events
        check = self.line_check
        moved, ts = check.now() - check.wall(), more.get("ts")
        if abs(moved) > 0.02 and isinstance(ts, (int, float)) and abs(ts / 1000 - check.wall()) <= 1:
            more["ts"] = round(ts + moved * 1000)       # multicam's own time of it, put on the recording's clock
        events.append({"t": round(check.now(), 3) if t is None else t, "camera": camera, "event": event, **more})
        del events[:-2000]
        if event == "take_ended" and takelogs.named(more.get("id")):
            self._keep_take_log(more["id"])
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
        now = time.monotonic()
        if self.room.on or self.room_wants:
            return False
        return now >= self.lent_until and (now < self.meter_until or self.spoken.wants_mic())

    def note_speech(self, chunk: bytes) -> None:
        """A chunk of the mic's sound (16-bit mono), while it matters whether somebody speaks: in a read, and to multicam's Auto."""
        if self.is_prompting or isinstance(self.recorder, recorders.Multicam) and self.recorder.auto():
            self.pauses.note(chunk)

    def note_level(self, chunk: bytes) -> None:
        """A chunk of the mic's sound (16-bit mono), measured for the meter."""
        import numpy as np
        samples = np.frombuffer(chunk[:len(chunk) - len(chunk) % 2], dtype="<i2").astype(np.float32) / 32768.0
        if not len(samples):
            return
        now = time.monotonic()
        self._levels.append((now, float(np.abs(samples).max()), float(np.mean(samples * samples))))
        self._levels = [entry for entry in self._levels if now - entry[0] <= 2.0]
        self.ear.note(now, self._levels[-1][1], float(self.line_check.settings.get("gain_db") or 0.0))

    def level(self) -> dict[str, Any]:
        """What the meter shows: the level now, the highest of the last two seconds, in dB below full scale."""
        import math

        def db(value: float) -> float:
            return round(20 * math.log10(value), 1) if value > 1e-5 else -100.0
        now = time.monotonic()
        if self.room.on:            # its microphones are the room's: the loudest of them
            return {"prompting": bool(self.is_prompting), "rate": 0, "asked": 0, **self.room.loudest()}
        lately = [entry for entry in self._levels if now - entry[0] <= 2.0]
        lent = now < self.lent_until        # Studio has it for a moment: not missing
        fresh = [entry for entry in lately if now - entry[0] <= 0.3]
        is_open = not self.audio_idle() if callable(getattr(self, "audio_idle", None)) else bool(lately)
        return {"open": bool(is_open and lately), "prompting": bool(self.is_prompting),
                "now": db(max((e[1] for e in fresh), default=0.0)),
                "average": db(math.sqrt(sum(e[2] for e in fresh) / len(fresh))) if fresh else -100.0,
                "peak": db(max((e[1] for e in lately), default=0.0)),
                "clipping": any(e[1] >= 0.999 for e in lately),
                "rate": self.mic_opened.get("rate", 0), "asked": self.mic_opened.get("asked", 0),
                # Asked for a while now and still nothing: the mic is not there
                "missing": not lately and not lent and now - self.meter_since > 4.0, "lent": lent,
                **self.ear.says(now)}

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
        self.sound_page.look_again()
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
                        gone = sorted(seen - now)
                        self.headset_lost = gone[0] if gone else "" if self.headset_lost in now else self.headset_lost
                        await self._write_sound()
                        state = await self._sound_state()
                        playing = state.get("playing")
                        if playing and playing != self.sound_out and playing.startswith("bt:"):
                            name = next((o["name"] for o in state["outputs"] if o["id"] == playing), "the headset")
                            print(f"[SOUND] Playing through {name}")
                        if self.monitor.on and self.sound_page.hearing():
                            self.monitor.stop()     # what is left may be a loudspeaker, by the microphone
                            state = await self._sound_state()
                        elif self.monitor.on:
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
            was_kept = config.get("sound")          # the names and levels set on the Sound page stay
            config["sound"] = {**(was_kept if isinstance(was_kept, dict) else {}), "out": self.sound_out, "volume": self.monitor.volume}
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

    async def _handle_cameras_page(self, request: web.Request) -> web.Response:
        """Everything the Cameras page shows but the pictures."""
        return web.json_response(self.cameras_page.state(), headers={"Cache-Control": "no-store"})

    async def _handle_cameras_page_do(self, request: web.Request) -> web.Response:
        """A button on the Cameras page: {do}. See camerapage.py."""
        try:
            data = await request.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            return web.json_response({"error": "Bad request"}, status=400)
        try:
            state = await self.cameras_page.do(data)
        except Refused as e:
            return web.json_response({"error": str(e)}, status=409)
        await self.broadcast({"type": "cameras_page", **state})
        return web.json_response(state)

    async def _handle_cameras_page_script(self, request: web.Request) -> web.StreamResponse:
        """The page itself, which the prompter and the remote both draw."""
        return web.FileResponse(Path(__file__).parent / "static" / "cameras-page.js",
                                headers={"Content-Type": "text/javascript; charset=utf-8", "Cache-Control": "no-cache"})

    async def _handle_camera_access_script(self, _request: web.Request) -> web.StreamResponse:
        """The card that lets a device in to the cameras: the prompter's own screen and the remote have the same."""
        return web.FileResponse(Path(__file__).parent / "static" / "camera-access.js",
                                headers={"Content-Type": "text/javascript; charset=utf-8", "Cache-Control": "no-cache"})

    async def _handle_add_device_script(self, _request: web.Request) -> web.StreamResponse:
        """What "Add a device" shows. Multicam has the same file. The PIN isn't in it: the page asks for that (camera_access.py)."""
        return web.FileResponse(Path(__file__).parent / "static" / "add-device.js",
                                headers={"Content-Type": "text/javascript; charset=utf-8", "Cache-Control": "no-cache"})

    async def _handle_cameras_page_picture(self, request: web.Request) -> web.Response:
        """A camera's newest still, through the prompter: multicam lets no other page read how old it is."""
        # A picture is what multicam's own PIN keeps from others on the same Wi-Fi: only for those let in to the cameras
        if not self.camera_access.may_look(request):
            return web.json_response({"error": "This device isn't allowed to see the cameras yet"}, status=403, headers={"Cache-Control": "no-store"})
        found = await self.cameras_page.still(request.match_info["id"])
        if found is None:
            return web.Response(status=204, headers={"Cache-Control": "no-store"})
        data, age, live = found
        headers = {"Cache-Control": "no-store", "X-Frame-Live": "1" if live else "0"}
        if age is not None:
            headers["X-Frame-Age-Ms"] = str(round(age * 1000))
        return web.Response(body=data, content_type="image/jpeg", headers=headers)

    async def _handle_sound_page(self, request: web.Request) -> web.Response:
        """Everything the Sound page shows but the live level."""
        return web.json_response(await self.sound_page.state(), headers={"Cache-Control": "no-store"})

    async def _handle_sound_page_do(self, request: web.Request) -> web.Response:
        """A button on the Sound page: {do, to}. See soundpage.py."""
        try:
            data = await request.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            return web.json_response({"error": "Bad request"}, status=400)
        try:
            state = await self.sound_page.do(data)
        except Refused as e:
            return web.json_response({"error": str(e)}, status=409)
        if data.get("do") != "stay":
            await self.broadcast({"type": "sound_page", **state})
        return web.json_response(state)

    async def _handle_sound_page_script(self, request: web.Request) -> web.StreamResponse:
        """The page itself, which the prompter and the remote both draw."""
        return web.FileResponse(Path(__file__).parent / "static" / "sound-page.js",
                                headers={"Content-Type": "text/javascript; charset=utf-8", "Cache-Control": "no-cache"})

    async def _handle_scroll_script(self, request: web.Request) -> web.StreamResponse:
        name = request.path.lstrip("/")            # one of those it is asked for by, and nothing else gets here
        return web.FileResponse(Path(__file__).parent / "static" / name,
                                headers={"Content-Type": "text/javascript; charset=utf-8", "Cache-Control": "no-cache"})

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
        await self.cameras_page.cameras_changed()

    async def _recorder_restart(self) -> None:
        """Bring up the recorder the settings ask for, in place of the one running."""
        await self.recorder.close()
        # In audio mode nothing is brought up: the cameras set up are kept for video mode
        wanted = self.recorder_settings if self.mode == "video" else {**self.recorder_settings, "backend": "off"}
        self.recorder = recorders.make(wanted, self._recorder_log, self._recorder_changed,
                                       self.line_check.clips_dir, link=self.recorder_link,
                                       **{"preview": self.preview, **self.recorder_usb})
        for part in getattr(self.recorder, "parts", [self.recorder]):
            if hasattr(part, "now"):
                part.now = self.line_check.now      # the clips the Pi records go by the recording's own clock
        if hasattr(self.recorder, "on_record"):
            self.recorder.on_record = self.free.cameras_recording     # REC ALL in multicam starts a freestyle shoot
        if hasattr(self.recorder, "on_mark"):
            self.recorder.speech = self._heard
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
        """Whether a recording was made in audio mode (no cameras), or its edit is made as if it was: nobody has its clips (ingest.py)."""
        about = self.line_check.read_recording(stamp)
        job = self.pipeline.jobs.get(stamp) or {}
        return bool(about) and (mode_of(about.get("mode")) == "audio" or bool((job.get("facts") or {}).get("no_camera")))

    def mode_now(self) -> str:
        """
        Video or audio, for what is recorded next: a voiceover part of Studio's running order is sound only, whatever the
        mode. While a freestyle records it is that one's own.
        """
        if self.free.on:
            return "audio" if self.free.sound_only else "video"
        film = self.projects.filming
        part = self.projects.part((self.projects.by_studio(film["project"]) or {}).get("id"), film["part"]) if film else None
        return "audio" if part is not None and part["kind"] == "voiceover" else self.mode

    # ------------------------------------------- controllers and other devices

    def reading(self) -> bool:
        """Whether a read or a freestyle recording is on: nothing may look for Bluetooth devices meanwhile."""
        return bool(self.is_prompting or self.free.on)

    async def device_do(self, what: str, address: str) -> str:
        """Pair with, connect to or forget a Bluetooth device. "" or what went wrong. The microphone in use is never changed."""
        problem = await {"pair": self.bluetooth.pair, "connect": self.bluetooth.connect,
                         "forget": self.bluetooth.forget}[what](address)
        if not problem and what in ("pair", "forget"):
            await self._write_sound()       # a headset or mic paired is an input; forgotten, it goes
            if what == "forget" and address == self.headset_lost:
                self.headset_lost = ""
        return problem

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
        if self.reading():
            return web.json_response({"error": NO_SEARCH}, status=409)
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
        if self.reading():
            return web.json_response({"error": NO_SEARCH}, status=409)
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
        problem = await self.device_do(what, address)
        if problem:
            return web.json_response({"error": problem}, status=409)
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

    def _cleans_itself(self, stamp: str | None) -> bool:
        """
        Is a recording's sound cleaned without being asked? When that is chosen, and always for a voiceover, whose sound is all
        there is of it: unless cleaning is switched off altogether.
        """
        how = self.cleaning.settings
        return bool(how["auto"]) or (how.get("processing") != "off" and self.sound_only(stamp or ""))

    def _master_kept(self) -> None:
        """
        A run has finished and its recording is kept: it is cleaned by
        itself, if that is on, and an edit already made of the recording is
        out of date (see _edit_out_of_date).
        """
        stamp = self.line_check.stamp
        self.quiet_mic.ended()
        self.pipeline.sync(self._recordings_into())
        self._shoot_folder_soon(stamp)
        changed = self._cleans_itself(stamp) and not self.pipeline.ask(stamp, "clean")
        changed = self._edit_out_of_date(stamp) or changed
        if not changed:
            return
        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop()
            asyncio.ensure_future(self._jobs_changed())

    def _shoot_folder_soon(self, stamp: str | None) -> None:
        """A session has ended: its shoot folder is made, or brought up to date, off the main loop. Without it nothing stops."""
        if stamp is None or stamp not in self.pipeline.jobs:
            return

        async def work() -> None:
            try:
                await self.line_check.settled()             # the session file is on the drive before it is copied
                await asyncio.to_thread(self.shoots.ready, stamp)
                self.pipeline.save()
                if self.tell_studio is not None:
                    await self.tell_studio()                # its folder is on Studio's list, or the recording shows nowhere there
            except OSError as e:
                print(f"[SHOOT] couldn't make its folder: {e}")
        with contextlib.suppress(RuntimeError):             # no loop running: it is made when the clips come
            task = asyncio.get_running_loop().create_task(work())
            self._log_tasks.add(task)
            task.add_done_callback(self._log_tasks.discard)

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
        job["stages"]["conform"].update(state="waiting", asked=False, progress=None, message="New reads since the edit")
        if job["stages"]["deliver"]["state"] in ("done", "failed"):
            job["stages"]["deliver"].update(state="waiting", asked=False, progress=None,
                                            message="New reads since the upload")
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
        # Never by itself, whatever the settings: it sends the sound away and costs credit. Asking for the edit
        # used to ask for it too, and an old freestyle was sent the moment it was switched on (22 Dec 2026)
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

    # ------------------------------------------------------- hearing a recording's sound, and choosing

    async def _run_cleaned(self, stamp: str, master: Path) -> None:
        if self.cleaning.settings.get("check", True):
            job = self.pipeline.jobs.get(stamp) or {}
            self.clean_check.offer(stamp, str(job.get("name") or "This session"))
        await self._sound_told()

    async def _runs_enhanced(self, stamp: str, masters: list[Path]) -> None:
        await self._sound_told()

    async def _sound_told(self) -> None:
        await self.broadcast({"type": "clean_check", **self.clean_check.state()})

    def _sound_kept(self, stamp: str | None) -> str | None:
        """The version the user chose for a recording, if they did ("versions" is how a skipped check was kept before 0.11.8)."""
        facts = (self.pipeline.jobs.get(str(stamp)) or {}).get("facts") or {}
        kept = facts.get("sound") or ("raw" if facts.get("versions") == "raw" else None)
        return kept if kept in KINDS else None

    def _sent_whole(self) -> dict[str, float]:
        """Recordings in the Drive with the sound as it was recorded, and when they were sent: only these may make room."""
        return {stamp: float(job["facts"]["sent_at"]) for stamp, job in self.pipeline.jobs.items()
                if (job.get("facts") or {}).get("sent_at") and job["stages"].get("deliver", {}).get("state") == "done"
                and self._versions_for(stamp) != "processed"}

    def _nearly_full(self, left: float) -> None:
        said = (f"The prompter's drive is nearly full: {left / 1e9:.1f} GB left. Nothing unsent is cleared away by itself: "
                "delete sessions you have finished with")
        print(f"[TAKE] {said}")
        with contextlib.suppress(RuntimeError):
            asyncio.ensure_future(self.broadcast({"type": "recorder_warning", "message": said}))

    def _versions_for(self, stamp: str | None) -> str:
        """Which versions go in a recording's edit: the delivery setting, unless it leaves out the one the user chose."""
        facts = (self.pipeline.jobs.get(str(stamp)) or {}).get("facts") or {}
        if facts.get("versions") == "raw":
            return "raw"
        asked, kept = str(self.delivery.settings.get("versions", "all")), self._sound_kept(stamp)
        if self.cleaning.settings.get("processing") == "off":
            asked = "raw"
        if kept is not None and asked != "all" and (asked == "raw") != (kept == "raw"):
            return "all"
        return asked

    def _sound_files(self, master: Path) -> dict[str, Path]:
        from .cleaning import clean_path
        return {"raw": master, "clean": clean_path(master), "enhanced": enhanced_path(master)}

    def _sound_runs(self, stamp: str) -> list[dict[str, Any]]:
        return [{"n": n, **found} for n, m in enumerate(self._masters(stamp)) if (found := run_sound(self._sound_files(m))) is not None]

    async def _sound_used(self, stamp: str) -> str:
        """The version a recording's edit has switched on."""
        return sound_used(self._sound_kept(stamp), await asyncio.to_thread(self._sound_runs, stamp), self._versions_for(stamp))

    async def _hearing_state(self, stamp: str) -> dict[str, Any]:
        """A recording's sound for the player: its runs with their pictures, what the edit uses, and what else could be made."""
        runs, job = await asyncio.to_thread(self._sound_runs, stamp), self.pipeline.jobs[stamp]
        facts, stages = job.get("facts") or {}, job["stages"]
        said, masters = await asyncio.to_thread(lambda: (self.line_check.first_words(stamp), self._masters(stamp)))
        kept, conform = self._sound_kept(stamp), stages.get("conform", {})
        level = noise_level(self.cleaning.settings_for(stamp))
        now = sound_used(kept, runs, self._versions_for(stamp))
        service = self.enhancing.service
        made = facts.get("edit_sound") if conform.get("state") == "done" else None
        other = made == "clean" == now and facts.get("edit_level") not in (None, level)       # the same version, at another strength
        for run in runs:
            path = masters[run["n"]]
            run["speech"] = said.get(f"{path.parent.name}/{path.name}", first_loud(run))
        return {"stamp": stamp, "name": str(job.get("name") or ""), "runs": runs, "used": now, "kept": kept, "edit": made,
                "stages": {n: {k: stages[n].get(k) for k in ("state", "asked", "progress", "message")} for n in ("clean", "enhance", "conform") if n in stages},
                "level": level, "all": noise_level(self.cleaning.settings), "own": facts.get("noise_level") in NOISE_LEVELS, "oldEdit": made is not None and (made != now or other),
                "last": self.samples_last, "levels": {k: NOISE_SAYS[k] for k in STRENGTHS}, "sampleSeconds": SECONDS,
                "off": self.cleaning.settings.get("processing") == "off",
                "enhance": {"key": bool(getattr(service, "key", lambda: None)()), "service": service.name, "minutes": self._sound_cost(stamp)}}

    def _sound_cost(self, stamp: str) -> float:
        """About how many minutes of credit enhancing a recording would take."""
        about = []
        for m in self._masters(stamp):
            with contextlib.suppress(OSError, ValueError):
                about.append(wav_info(m))
        return credit_needed([(rate, seconds) for rate, seconds in about if rate]) or 3.0

    def _samples_wait(self) -> str:
        """What the samples wait for: everything else the Pi may be doing comes first."""
        if self.is_prompting or self.free.on or self.sound_check.busy() or self.cameras_page.test.busy():
            return "Starts when the session is over"
        if any(card.get("state") == "copying" for card in self.footage.cards.values()):
            return "Starts when the footage is copied"
        for job in self.pipeline.jobs.values():
            for name, words in (("clean", "the sound is cleaned"), ("enhance", "the sound is enhanced"), ("ingest", "the footage is copied"),
                                ("conform", "the edit is made"), ("deliver", "it is sent")):
                stage = job["stages"].get(name) or {}
                if stage.get("state") == "running" or (name in ("clean", "conform") and stage.get("state") == "waiting" and stage.get("asked")):
                    return f"Starts when {words}"
        return ""

    async def _handle_samples(self, request: web.Request) -> web.Response:
        await self.samples.fresh()
        return web.json_response(self.samples.state(), headers={"Cache-Control": "no-store"})

    async def _handle_samples_do(self, request: web.Request) -> web.Response:
        """start (a set for a recording: stamp, run, at) or stop (the samples are thrown away)."""
        try:
            data = await request.json()
            what, stamp, run = data.get("do"), str(data.get("stamp") or ""), int(data.get("run") or 0)
            at = None if data.get("at") is None else float(data["at"])
        except (ValueError, TypeError, AttributeError):
            return web.json_response({"error": "No such answer"}, status=400)
        if what == "stop":
            if data.get("id") in (None, self.samples.count):        # a screen closing late does not stop another's
                await self.samples.stop()
        elif what == "start":
            if (no := self._sound_wait()) is not None:
                return no
            if stamp not in self.pipeline.jobs:
                return web.json_response({"error": "That session is gone"}, status=404)
            if self.cleaning.settings.get("processing") == "off":
                return web.json_response({"error": "Sound cleaning is off in Settings"}, status=409)
            if problem := await self.samples.start(stamp, run, at):
                return web.json_response({"error": problem}, status=409)
        else:
            return web.json_response({"error": "No such answer"}, status=400)
        return web.json_response(self.samples.state())

    async def _handle_samples_audio(self, request: web.Request) -> web.StreamResponse:
        if (no := self._sound_wait()) is not None:
            return no
        kind, now = request.match_info["kind"], self.samples.state()
        if str(now.get("id")) != request.match_info["id"] or kind not in now.get("have", ()):
            raise web.HTTPNotFound()
        return web.FileResponse(self.samples.file(kind), headers={"Cache-Control": "no-store", "Content-Type": "audio/wav"})

    async def _handle_sound_credit(self, request: web.Request) -> web.Response:
        """What enhancing this recording would use, and what is left. Only asks; nothing is sent and nothing is used."""
        stamp = request.match_info["stamp"]
        if stamp not in self.pipeline.jobs:
            return web.json_response({"error": "That session is gone"}, status=404)
        service = self.enhancing.service
        if not getattr(service, "key", lambda: None)():
            return web.json_response({"key": False, "needs": self._sound_cost(stamp), "left": None, "problem": ""})
        if hasattr(service, "credits"):
            service.credits = None          # never an old figure as if it were today's
        problem, needs = await service.check(), await asyncio.to_thread(self._sound_cost, stamp)
        hours = getattr(service, "credits", None)
        left = None if hours is None else round(max(0.0, hours) * 60)
        return web.json_response({"key": True, "needs": needs, "left": left, "problem": problem if left is None else "",
                                  "enough": left is None or left >= needs}, headers={"Cache-Control": "no-store"})

    def _sound_wait(self) -> web.Response | None:
        """Never while reading: the sound would play over the read, and the Pi has better things to do."""
        if self.is_prompting or self.free.on:
            return web.json_response({"error": "After the read: nothing plays while you are recording"}, status=409)
        return None

    async def _handle_recording_sound(self, request: web.Request) -> web.Response:
        if (no := self._sound_wait()) is not None:
            return no
        stamp = request.match_info["stamp"]
        if stamp not in self.pipeline.jobs:
            return web.json_response({"error": "That session is gone"}, status=404)
        return web.json_response(await self._hearing_state(stamp), headers={"Cache-Control": "no-store"})

    async def _handle_recording_sound_do(self, request: web.Request) -> web.Response:
        """
        keep (a version: the edit uses it), use (the original, or the whole recording cleaned at one strength, for this recording
        only), again (clean it with the settings as they are now), enhance (online; asked for each time), edit (make the edit again).
        """
        stamp = request.match_info["stamp"]
        job = self.pipeline.jobs.get(stamp)
        if job is None:
            return web.json_response({"error": "That session is gone"}, status=404)
        try:
            data = await request.json()
            what, kind = data.get("do"), data.get("kind")
        except (ValueError, AttributeError):
            return web.json_response({"error": "No such answer"}, status=400)
        facts = job.setdefault("facts", {})
        if job["stages"].get("conform", {}).get("state") == "done" and "edit_level" not in facts:
            facts["edit_level"] = self._clean_level(stamp)      # an edit from before this was noted has the clean as it is now
        if what == "use" and kind in STRENGTHS:
            if self.cleaning.settings.get("processing") == "off":
                return web.json_response({"error": "Sound cleaning is off in Settings"}, status=409)
            if job["stages"].get("conform", {}).get("state") == "done":
                facts.setdefault("edit_sound", await self._sound_used(stamp))
            facts.update(noise_level=kind, sound="clean")
            facts.pop("versions", None)
            self._sample_chosen(kind)
            how = self.cleaning.settings_for(stamp)
            if not all(is_clean(m, how) for m in self._masters(stamp)) and (problem := self.pipeline.ask(stamp, "clean")):
                return web.json_response({"error": problem}, status=409)
            self.pipeline.save()
        elif what == "edit":
            if problem := self.pipeline.ask(stamp, "conform"):
                return web.json_response({"error": problem}, status=409)
        elif what == "keep" or (what == "use" and kind in ("raw", "enhanced")):
            state = await self._hearing_state(stamp)
            if not any(kind in run["have"] for run in state["runs"]):
                return web.json_response({"error": "That one is not made yet"}, status=409)
            if job["stages"].get("conform", {}).get("state") == "done":
                facts.setdefault("edit_sound", state["used"])       # an edit from before this was noted had what was used until now
            facts["sound"] = kind
            facts.pop("versions", None)
            if what == "use":
                self._sample_chosen(kind)
            self.pipeline.save()
        elif what in ("again", "enhance"):
            if what == "enhance" and not getattr(self.enhancing.service, "key", lambda: None)():
                return web.json_response({"error": "Enhancing needs your Auphonic key first: Settings, Sound cleaning"}, status=409)
            if what == "again":
                facts.pop("noise_level", None)          # as the settings are now, not as it was chosen before
            elif self.pipeline.jobs[stamp]["stages"]["enhance"].get("asked") and self.pipeline.at_work(stamp):
                return web.json_response({"error": "It is being sent already"}, status=409)
            if problem := self.pipeline.ask(stamp, "clean" if what == "again" else "enhance"):
                return web.json_response({"error": problem}, status=409)
        else:
            return web.json_response({"error": "No such answer"}, status=400)
        self.clean_check.answer(stamp)
        await self._sound_told()
        return web.json_response(await self._hearing_state(stamp))

    def _clean_level(self, stamp: str) -> str | None:
        """The strength a recording's clean files were made at."""
        return next((found for m in self._masters(stamp) if (found := level_of(m)) is not None), None)

    def _sample_chosen(self, kind: str) -> None:
        """What was used last is what the next comparing starts on."""
        self.samples_last = kind
        config = load_config()
        config["sound_compare_last"] = kind
        save_config(config)

    async def _handle_recording_sound_audio(self, request: web.Request) -> web.StreamResponse:
        """A run in one version, as it is on the disk: a browser asks for the parts it plays."""
        if (no := self._sound_wait()) is not None:
            return no
        stamp, kind, n = request.match_info["stamp"], request.match_info["kind"], int(request.match_info["run"])
        masters = self._masters(stamp) if stamp in self.pipeline.jobs else []
        path = self._sound_files(masters[n]).get(kind) if n < len(masters) else None
        if path is None or not path.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(path, headers={"Cache-Control": "no-store", "Content-Type": "audio/wav"})

    async def _handle_clean_check(self, request: web.Request) -> web.Response:
        """The message that sound was cleaned was opened or closed: every screen lets it go."""
        self.clean_check.answer()
        await self._sound_told()
        return web.json_response(self.clean_check.state())

    async def _handle_sound_pick_script(self, request: web.Request) -> web.StreamResponse:
        """The player, which the prompter and the remote both draw, and what keeps to one sound at a time."""
        name = "one-sound.js" if request.path == "/one-sound.js" else "sound-pick.js"
        return web.FileResponse(Path(__file__).parent / "static" / name,
                                headers={"Content-Type": "text/javascript; charset=utf-8", "Cache-Control": "no-cache"})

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
            if self.cameras_page.test.busy():
                return web.json_response({"error": "Wait for the camera test to finish"}, status=409)
            if self.level()["missing"]:
                return web.json_response({"error": "No sound is coming in. Plug in a microphone first"}, status=409)
            self.monitor.stop()         # what is played in the headphones would be in the quiet room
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
        if self.cameras_page.test.busy():
            return web.json_response({"error": "Wait for the camera test to finish"}, status=409)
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
        self.mode = data["mode"]
        if self.line_check.file is None:
            # A recording that is open stays what it was made as. It became this mode's, and one made as sound only was
            # then given other recordings' clips (28 Dec 2026)
            self.line_check.mode = self.mode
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
        """Pair a camera showing its pairing screen, and add it under the first free letter."""
        data = await self._recorder_body(request)
        address = str((data or {}).get("address") or "").upper()
        cameras = [dict(c) for c in self.recorder_settings.get("cameras") or []]
        if not recorders.ADDRESS.match(address):
            return web.json_response({"error": "Bad request"}, status=400)
        if self.is_prompting or self.recorder_busy:
            return web.json_response({"error": "Stop the prompter first" if self.is_prompting else "Busy"}, status=409)
        self.recorder_busy = True
        try:
            ok, why = await self.recorder_pair(address)
        finally:
            self.recorder_busy = False
        if not ok:
            return web.json_response({"error": why}, status=502)
        if address not in {c.get("address") for c in cameras}:
            taken = {c.get("name") for c in cameras}
            cameras.append({"name": next(n for i in range(len(cameras) + 1) if (n := recorders.letter(i)) not in taken),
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
        if rolling:
            await self.cameras_page.test.finish(hurry=True)     # a read goes before a camera test
        if self.recorder.name == "off" or (rolling and self.mode_now() == "audio"):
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
        return web.json_response(self._online_state())

    def _online_state(self) -> dict[str, Any]:
        """How transcripts are made: the online one, the accurate one on this computer (`here`), and the names to be spelt just so."""
        return {**self.online.state(), "here": self.local_words.state()}

    async def _handle_accurate_here(self, _request: web.Request) -> web.Response:
        """Download the accurate engine to this computer. It goes on by itself, and the pages are told how far it is."""
        if not self.local_words.possible:
            return web.json_response({"error": "The accurate engine can't be used on this machine"}, status=409)
        self.local_words.get()
        return await self._online_changed()

    async def _online_changed(self) -> web.Response:
        state = self._online_state()
        await self.broadcast({"type": "online_state", **state})
        return web.json_response(state)

    async def _handle_online_save(self, request: web.Request) -> web.Response:
        """Switch the online transcript on or off, change where it is processed, or the names every transcript is to spell just so."""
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
        if "names" in data:
            try:
                current["names"] = ownwords.parse(data["names"])
            except ValueError as e:
                return web.json_response({"error": str(e)}, status=400)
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
        await self.quiet_mic.tell()          # the gain may have been turned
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
        if "gain_db" in data and self.is_prompting:
            return web.json_response({"error": self.sound_page.locked()}, status=409)       # the recording stays even
        if isinstance(data.get("gain_db"), (int, float)) and not isinstance(data["gain_db"], bool):
            current["gain_db"] = min(24.0, max(-24.0, round(float(data["gain_db"]), 1)))    # heard straight away
        if data.get("audio_rate") in (0, 44100, 48000, 88200, 96000) and not isinstance(data["audio_rate"], bool):
            current["audio_rate"] = int(data["audio_rate"])     # asked of the mic the next time it is opened
        if isinstance(data.get("shorten_pauses"), (int, float)) and not isinstance(data["shorten_pauses"], bool):
            current["shorten_pauses"] = min(10.0, max(0.0, float(data["shorten_pauses"])))
        if data.get("end_quiet") in END_QUIETS:
            current["end_quiet"] = int(data["end_quiet"])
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

    async def _handle_prompter(self, request: web.Request) -> web.Response:
        """The script alone, for a phone or tablet that is the prompter's screen."""
        return self._page(request, "prompter.html")

    async def _handle_tv(self, request: web.Request) -> web.Response:
        """The script, the cameras or both, for a television and its remote."""
        return self._page(request, "tv.html")

    async def _handle_prompter_part(self, request: web.Request) -> web.StreamResponse:
        name = next(n for n in ("keep-awake.mp4", "prompter.js", "prompter-screens.js", "studio-home.js", "script-folders.js", "in-studio.js", "tv.js", "network.js", "glass.js", "glass.css", "studio-pixels.png") if request.path == "/" + n)
        kind = {"mp4": "video/mp4", "css": "text/css; charset=utf-8", "png": "image/png"}.get(name.rpartition(".")[2], "text/javascript; charset=utf-8")
        return web.FileResponse(Path(__file__).parent / "static" / name, headers={"Content-Type": kind, "Cache-Control": "no-cache"})

    async def _handle_editor(self, request: web.Request) -> web.Response:
        """Serve the live script editor (for a phone or laptop)."""
        html = (Path(__file__).parent / "static" / "edit.html").read_text(encoding="utf-8")
        return web.Response(text=html, content_type='text/html')

    def screens_here(self) -> int:
        """How many pages are open on this computer itself (window.py: whether its window is there still, on a Mac)."""
        return sum(1 for ws in self.websockets if getattr(ws, "here", False))

    async def _handle_pad(self, request: web.Request) -> web.StreamResponse:
        """The controller, for the prompter on this computer's second screen while another window is in front (winpad.py)."""
        if self.gate is not None and self.gate.is_public(request):
            raise web.HTTPNotFound
        return await winpad.serve(request, HERE, on=load_config().get("controller_from_windows") is not False)

    async def _handle_websocket(self, request: web.Request) -> web.WebSocketResponse:
        """Handle WebSocket connections for real-time updates."""
        start_time = time.time()
        print(f"[WS] Connection attempt received at {start_time}")

        ws = Screen()
        ws.follows = self.camera_access.follows(request)
        ws.here = request.remote in ("127.0.0.1", "::1")
        ws.agent = request.headers.get("User-Agent", "")
        ws.away = self.gate is not None and self.gate.is_public(request)
        ws.prompter = not ws.follows and self.prompters.wants(request)
        prepare_start = time.time()
        await ws.prepare(request)
        print(f"[WS] prepare() took {time.time() - prepare_start:.3f}s")

        self.websockets.add(ws)
        self.camera_access.joined(ws, request)
        print(
            f"[WS] WebSocket connected in {time.time() - start_time:.3f}s. Total: {len(self.websockets)}")

        try:
            # Send current state
            config = load_config()
            await ws.send_json({"type": "recorder_state", **self._recorder_state()})
            await ws.send_json({
                "type": "init",
                "freestyle": self.free.state(),
                "script": self.script_text,
                "scriptHtml": self.script_html,
                "key": key_of(self.script_html),
                "totalWords": self.total_words,
                "settings": self.settings,
                "samples": self._get_sample_scripts(),
                "projects": self.projects.state(),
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
                "mover": self.mover.state(),
                "loadedScript": self._loaded_script_info(),
                "retakes": self._retakes(),
                "review": self._review(),
                "mode": self.mode,
                "battery": self.battery.state(),
                "soundcheck": self.sound_check.state(),
                "camerasPage": self.cameras_page.state(),
                "profiles": self.profiles.state(),
                "clean_check": self.clean_check.state(),
                "clearing": self.clearing_page.told(),
                "quietMic": self.quiet_mic.state(),
                "practice": self.practice.state(),
                "voiceControl": {"on": self.spoken.on},
                "sounding": self.sounding,
                "ups": self.ups.state(),
                "net": self.net.last,
                "prompterScreens": self.prompters.state()["screens"],
            })
            if self.camera_access.asking:
                await self.camera_access.tell(ws)
            if self.assist.asks:
                await self.assist.tell_asks(ws)

            async for msg in ws:
                if msg.type == web.WSMsgType.TEXT:
                    if ws.follows:
                        continue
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
                        if ws.prompter:
                            await self.prompters.heard(ws, data)
                            continue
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
            self.camera_access.left(ws)
            await self.prompters.left(ws)
            if self._sounds_on is ws:
                await self._sounding_now("")
            print(f"WebSocket disconnected. Total: {len(self.websockets)}")

        return ws

    async def _handle_ws_message(self, ws: web.WebSocketResponse, data: dict[str, object]) -> None:
        """Handle incoming WebSocket messages using dispatch pattern."""
        msg_type: object | None = data.get("type")
        if not msg_type:
            return
        if msg_type not in ("frontend_highlight", "steady_at", "showing"):  # the display's own chatter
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
            "freestyle_name": self._on_freestyle_name_message,
            "freestyle_mark": self._on_freestyle_mark_message,
            "keep_on": self._on_keep_on_message,
            "stop_cameras": self._on_stop_cameras_message,
            "stop_prompting": self._on_stop_prompting_message,
            "pause": self._on_pause_message,
            "mover": self._on_mover_message,
            "nudge": self._on_nudge_message,
            "steady_at": self._on_steady_at_message,
            "prompter_look": self._on_prompter_look_message,
            "update_tracking_settings": self._on_update_tracking_settings_message,
            "new_take": self._on_new_take_message,
            "redo": self._on_redo_message,
            "mark_take": self._on_mark_take_message,
            "trim_take": self._on_trim_take_message,
            "flag_take": self._on_flag_take_message,
            "use_take": self._on_use_take_message,
            "close_script": self._on_close_script_message,
            "new_script": self._on_new_script_message,
            "new_folder": self._on_new_folder_message,
            "project": self._on_project_message,
            "rename_folder": self._on_rename_folder_message,
            "delete_folder": self._on_delete_folder_message,
            "move_script": self._on_move_script_message,
            "start_redos": self._on_start_redos_message,
            "open_recording": self._on_open_recording_message,
            "delete_recording": self._on_delete_recording_message,
            "restore_recording": self._on_restore_recording_message,
            "new_recording": self._on_new_recording_message,
            "save_script_as": self._on_save_script_as_message,
            "rename_script": self._on_rename_script_message,
            "rename_recording": self._on_rename_recording_message,
            "delete_script": self._on_delete_script_message,
            "get_takes": self._on_get_takes_message,
            "review_play": self._on_review_play_message,
            "review_stop": self._on_review_stop_message,
            "delete_line": self._on_delete_line_message,
            "leave_out": self._on_leave_out_message,
            "leave_out_end": self._on_leave_out_end_message,
            "good_take": self._on_good_take_message,
            "page_playing": self._on_page_playing_message,
            "sounding": self._on_sounding_message,
            "stop_sound": self._on_stop_sound_message,
            "voice_undo": self._on_voice_undo_message,
            "showing": self.assist.seen,
        }

        handler: object | None = handlers.get(
            msg_type)  # type: ignore[arg-type]
        if msg_type in AT_HOME_MESSAGES and getattr(ws, "away", False):
            await ws.send_json({"type": "recorder_warning", "message": AT_HOME})
            return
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
        self.line_check.note_press("back to the top")
        self.mover.moved(0)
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
        if time.monotonic() - self._pressed_jump[0] > 1.0 and not data.get("noted"):
            self.line_check.note_press("jump", word=word_index)
        self._pressed_jump = (time.monotonic(), word_index)
        self.loop_wake.set()
        self.line_check.on_manual_jump()
        # So a live edit straight after a jump keeps the reader here
        self.take_log.position = word_index
        self.mover.moved(word_index)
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

        If the script on screen is one of them it is reloaded straight away,
        but never during a read: then the new text waits until it is over
        (drive_after_read). If scripts were added, removed or renamed, or
        one in the lists changed, every client's list is refreshed.
        """
        mine = {self._drive_file(fid): fid for fid in self._drive_used()} if changed else {}
        listed = any(self.scripts_folder is not None and self.scripts_folder / name in mine for name in changed)
        on_screen = self.loaded_script_source == "extras" and self.loaded_script_filename in changed
        if self._drive_followed():
            listing_changed = True
            # Renamed and edited in Drive at once: under its new name nothing is known of the edit
            on_screen = on_screen or self.loaded_script_source == "extras"
        if on_screen and self._load_sample_script(str(self.loaded_script_filename), "extras") not in (None, self.script_text):
            if self.is_prompting:
                self.drive_waiting = True
                await self.on_drive_state()
            else:
                await self._drive_reload()
        if listing_changed or listed:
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
        if self.is_prompting and self._levels and time.monotonic() - self._levels[-1][0] < 2.0:
            # Only a mic that has gone may be changed for another in the middle of a read
            await ws.send_json({"type": "audio_device_updated", "success": False, "error": self.sound_page.locked()})
            return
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
        await self.practice.end()
        self.bluetooth.stop_looking()
        await self._review_stop_for_read()          # the mic and the sound out are the read's now
        self.start_prompting_requested = True
        self.loop_wake.set()
        self.is_prompting = True
        self.ending.begin()
        # Carry on from where the reader stopped (from the top once the end was reached)
        last = len(self.parsed_script.raw_tokens) - 1 if self.parsed_script else 0
        if self.take_log.position >= last - 1 and self.redos is None:
            self.take_log.position = 0
        if self.redos is None and not self._opened_by_hand:
            self._fresh_for_part()
        self.line_check.record_as(self.mode_now())
        self.line_check.start_session()
        self.line_check.note_press("start", word=self.take_log.position)
        self._roll_soon(True)
        print(f"[TAKE] Cut list: {self.line_check.cutlist}")
        # The screens clear the last session's lines
        await self.broadcast({"type": "line_check_state", **self.line_check.state()})
        # Include transcript preference
        self.start_transcript_on_script = bool(data.get("saveTranscript", False))
        self.is_paused = False
        self.mover.moved(self.take_log.position)
        self.line_check.steady = self.mover.steady
        self.mover.start()
        # Every screen follows, so the phone can start the prompter display
        await self.broadcast({"type": "prompting_state", "prompting": True, "paused": False,
                              "wordIndex": self.take_log.position})
        self.camera_marks.begin(self.take_log.position)
        await self.mover.tell("start")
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
        self.line_check.note_press("stop", word=self.take_log.position)
        self.loop_wake.set()
        self.is_prompting = False
        self.is_listening = False
        self.is_paused = False
        self._roll_soon(False)
        self.camera_marks.end(self._recorder_task)       # the lights go back once the cameras have stopped
        if self.redos is not None:
            self.redos = None
            self.line_check.note_asked(None)
            await self.broadcast({"type": "redos", "lines": [], "index": 0, "done": True})
        await self.broadcast({"type": "prompting_state", "prompting": False, "paused": False})
        logger.info("Stop prompting requested")

    async def _on_start_freestyle_message(self, _ws: web.WebSocketResponse | None, data: dict[str, object]) -> None:
        await self.practice.end()
        self.bluetooth.stop_looking()
        await self.free.start("prompter", str(data.get("mode") or "new"), str(data.get("target") or ""), data.get("sound") is True)

    async def _on_stop_freestyle_message(self, _ws: web.WebSocketResponse | None, _data: dict[str, object]) -> None:
        if self.free.on and self.free.clock() - self.free.mono < TWICE:
            print("[FREE] Pressed twice: still recording")      # one press starts it, so a second straight after is a slip
            return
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
        await self._say_recording("Recording")

    async def _say_recording(self, text: str) -> None:
        """Large on the glass for a moment, so that nobody (nor an AI) has to say it out loud over the first words."""
        if self.is_prompting and self.line_check.master is not None:
            await self.broadcast({"type": "heard", "say": text, "seconds": 2.0})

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
        was = self.is_paused
        self.mover.reckon()
        self.is_paused = (not self.is_paused) if paused is None else bool(paused)
        if self.is_paused != was:
            if was and self.is_prompting:
                await self.stop_sounds()        # a preview begun in the pause is no part of the read
                await self._say_recording("Recording again")
            self.line_check.note_press("pause" if self.is_paused else "resume", word=self.take_log.position)
            if self.follower is not None and not self.mover.steady:
                # The place is held; what is said meanwhile is recorded and written down, and not looked at
                (self.follower.pause if self.is_paused else self.follower.resume)()
        await self.broadcast({"type": "paused", "paused": self.is_paused})
        if self.mover.steady:
            self.mover.start()
            await self.mover.tell("pause")

    async def _on_mover_message(self, _ws: web.WebSocketResponse | None, data: dict[str, object]) -> None:
        """What moves the script (how: voice or steady), and the steady speed (wpm, or by: so many more or fewer)."""
        wpm, by = data.get("wpm"), data.get("by")
        if isinstance(wpm, (int, float)) and not isinstance(wpm, bool):
            await self.mover.set_speed(wpm)
        elif isinstance(by, (int, float)) and not isinstance(by, bool):
            await self.mover.set_speed(self.mover.speed + by)
        how = data.get("how")
        if how == "other":
            how = VOICE if self.mover.steady else STEADY
        await self.mover.choose(str(how or ""))

    async def _on_nudge_message(self, _ws: web.WebSocketResponse | None, data: dict[str, object]) -> None:
        await self.mover.nudge(self._int_or_none(data.get("rows")) or 0)

    async def _on_steady_at_message(self, _ws: web.WebSocketResponse | None, data: dict[str, object]) -> None:
        word = data.get("word")
        if isinstance(word, (int, float)) and not isinstance(word, bool):
            self.prompters.main_said()
            self.mover.report(float(word))

    async def _on_prompter_look_message(self, _ws: web.WebSocketResponse | None, data: dict[str, Any]) -> None:
        """A remote sets the text size, sides or mirroring of a phone or tablet that is a prompter."""
        await self.prompters.set_look(data)

    def redo_heard(self, word_index: int) -> None:
        """Steady speed: the line being read again was heard to its end."""
        self._redo_moved(word_index)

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
            if data.get("follow") in ("smooth", "classic"):
                config["tracking"]["follow"] = data["follow"]
            if data.get("scrollFeel") in ("slower", "normal", "quicker"):
                config["tracking"]["scroll_feel"] = data["scrollFeel"]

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
            "key": key_of(self.script_html),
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
            await self.spoken.let_go()
            if self.audio_idle():
                # Each paired Bluetooth headset or mic is an input (see monitor.py): written before looking
                await self._write_sound(paired)
                rescan_devices()
            device_list = input_devices()
            names = self.sound_page.names()
            for device in device_list:
                device["label"] = input_label(device["name"], paired)
                own = names.get(base_name(device["name"]))
                if device["label"] not in (device["name"], ADAPTER):
                    device["channels"] = 1      # a Bluetooth mic is mono; its plug would offer a hundred
                device["label"] = own or device["label"]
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
                "selectedName": names.get(base_name(name or "")) or input_label(name or "", paired) or name,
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
        self.line_check.note_press("redo", word=word_index)
        await self._on_jump_to_message(ws, {"wordIndex": word_index, "noted": True})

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

    @property
    def redo_line(self) -> int | None:
        """The line to read now in a run of retakes. None with no run on, and once the last is read and the prompter is about to stop."""
        return self.redos[self.redo_at] if self.redos is not None and self.redo_at < len(self.redos) else None

    async def _on_start_redos_message(self, ws: web.WebSocketResponse | None, data: dict[str, object]) -> None:
        lines = self.line_check.redo_lines()
        if not lines or self.is_prompting or self.line_check.stale:
            return
        await self.start_redos(lines, ws, data)

    async def start_redos(self, lines: list[int], ws: Any = None, data: dict[str, object] | None = None) -> None:
        """Begin a read of these lines only, one after the other."""
        check = self.line_check
        self.redos, self.redo_at = lines, 0
        self._redo_since = time.monotonic()
        self.take_log.position = check.sentences[lines[0]].first_raw
        await self._on_start_prompting_message(ws, data or {})
        check.note_asked(self.redo_line)
        await self.broadcast({"type": "redos", "lines": lines, "index": 0, "done": False})

    def _end_moved(self, word_index: int) -> None:
        """The reader is on the last word of the script: that is the end of the read, once they have stopped talking."""
        sentences = self.line_check.sentences
        if self.mover.steady:
            return      # the script running out is not the end of the read: Stop is
        if (not self.is_prompting or self.is_paused or self.redos is not None or self._end_task is not None
                or not sentences or word_index < sentences[-1].last_raw):
            return
        self._end_task = asyncio.ensure_future(self._end_reached())

    async def _said_no_more(self, still: Callable[[], bool]) -> bool:
        """
        Waits until nobody has said anything, on the script or off it, for as long as is set. False once `still` no longer
        holds: they went back, or stopped it themselves. Nothing is counted while it is paused.
        """
        self.ending.wait()
        while still():
            if self.is_paused:
                self.ending.wait()
            elif self.ending.quiet(float(self.line_check.settings["end_quiet"])):
                return True
            await asyncio.sleep(0.1)
        return False

    def _at_the_end(self) -> bool:
        """In a read, with the reader on the last word of the script as it is now."""
        sentences = self.line_check.sentences
        return bool(self.is_prompting and self.redos is None and not self.mover.steady
                    and sentences and self.take_log.position >= sentences[-1].last_raw)

    async def _end_reached(self) -> None:
        try:
            if not await self._said_no_more(self._at_the_end):
                return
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
        if not self._redo_heard(sentences[line]):
            return
        self._redo_task = asyncio.ensure_future(self._redo_next())

    def _redo_heard(self, sentence: Any) -> bool:
        """
        Was a very short line said, since the prompter came to it? It is on its last word from the start, and anything heard
        at all took the reader past it unread. Longer lines, and the old way of following, go by the place alone.
        """
        placed = self.line_check.placed
        if placed is None or sentence.last_raw - sentence.first_raw >= 2:
            return True
        return any(w.line == sentence.index and w.on and w.hit and w.k == w.of - 1 for w in placed(self._redo_since))

    async def redo_from(self, line: int) -> None:
        """In a run of lines to read again: this one now, then those after it. One that wasn't among them joins them here."""
        if self.redos is None:
            return
        if self._redo_task is not None:
            self._redo_task.cancel()
            await asyncio.gather(self._redo_task, return_exceptions=True)
            if self.redos is None:
                return
        if line in self.redos:
            self.redo_at = self.redos.index(line)
        else:
            self.redos = [*self.redos[:self.redo_at], line, *self.redos[self.redo_at:]]
        await self._on_redo_message(None, {"wordIndex": self.line_check.sentences[line].first_raw})  # type: ignore[arg-type]
        self.line_check.note_asked(line)
        self._redo_since = time.monotonic()
        await self.broadcast({"type": "redos", "lines": self.redos, "index": self.redo_at, "done": False})

    async def _redo_next(self) -> None:
        try:
            await asyncio.sleep(self.redo_pause)    # the last word is still being said
            if self.redos is None:
                return
            check = self.line_check
            check.finish_line()
            self.redo_at += 1
            if self.redo_at >= len(self.redos) or self.redos[self.redo_at] >= len(check.sentences):
                run = self.redos
                if await self._said_no_more(lambda: self.is_prompting and self.redos is run):
                    await self._on_stop_prompting_message(None, {})
                return
            await self._on_jump_to_message(
                None, {"wordIndex": check.sentences[self.redos[self.redo_at]].first_raw, "noted": True})
            check.note_asked(self.redo_line)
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
            # In a read followed the smooth way only what a person asked for is red
            lines = [] if check.stale else check.asked_again() if check.quiet else check.redo_lines()
        return {"type": "retakes", "running": running,
                "spans": [[sentences[n].first_raw, sentences[n].last_raw] for n in lines if 0 <= n < len(sentences)],
                "at": min(self.redo_at + 1, len(self.redos or [])) if running else 0,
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
        check = self.line_check
        pieces = await asyncio.to_thread(lambda: pieces_from(check.timeline(), check.audio_file))
        at: float = 0.0
        take_id = self._int_or_none(data.get("id"))
        if take_id is not None:
            # One take on its own, whichever it is: from just before its first word to its end
            pieces = await asyncio.to_thread(self._take_piece, take_id)
            if not pieces:
                await self.broadcast({"type": "review_player", **self.review_player.state(),
                                      "problem": "That read's sound was not kept"})
                return
        line = self._int_or_none(data.get("line")) if take_id is None else None
        if line is not None:
            first = next((p for p in pieces if p["sentence"] == line), None)
            if first is None:
                await self.broadcast({"type": "review_player", **self.review_player.state(),
                                      "problem": "That line has no read to hear"})
                return
            at = first["at"]
        else:
            with contextlib.suppress(TypeError, ValueError):
                at = float(data.get("at") or 0)     # type: ignore[arg-type]
        if not await self.play_pieces(pieces, at):
            await self.broadcast({"type": "review_player", **self.review_player.state(),
                                  "problem": "No sound was kept of this read"})

    async def play_pieces(self, pieces: list[dict[str, Any]], at: float) -> bool:
        """These, on the prompter's own speakers, with the screens told how far in it is. False: there is nothing to play."""
        self._review_loop = asyncio.get_running_loop()
        if not await asyncio.to_thread(self.review_player.play, pieces, at):
            return False
        await self._sounding_now(SPEAKERS)
        if self._review_task is None or self._review_task.done():
            self._review_task = asyncio.create_task(self._review_follow())
        return True

    async def _on_page_playing_message(self, _ws: web.WebSocketResponse | None, data: dict[str, object]) -> None:
        """A page is playing some of a recording by itself: so that what is being heard can be told (assist.py)."""
        self.assist.heard_on_page(data)

    async def _review_stop_for_read(self) -> None:
        await self.stop_sounds()

    # ---- one sound at a time (one-sound.js): the newest is heard, wherever it plays, and one press stops it

    async def _sounding_now(self, by: str, ws: web.WebSocketResponse | None = None) -> None:
        """What is playing: a page's id, SPEAKERS for the prompter's own speakers, "" for nothing. The other pages go quiet."""
        self.sounding, self._sounds_on = by, ws
        await self.broadcast({"type": "sounding", "id": by})

    async def _on_sounding_message(self, ws: web.WebSocketResponse | None, data: dict[str, object]) -> None:
        by = str(data.get("id") or "")[:40]
        if not by or by == SPEAKERS:
            return
        if data.get("on") is True:
            await self._sounding_now(by, ws)
            await self._quiet_here()
        elif by == self.sounding:
            await self._sounding_now("")

    async def _quiet_here(self) -> bool:
        """The prompter's own speakers. Whether they were playing anything."""
        self.sound_page.hush()
        if not self.review_player.playing:
            return False
        await asyncio.to_thread(self.review_player.stop)
        return True

    async def stop_sounds(self) -> bool:
        """Stop whatever is played back, here and on every page: a read starts or goes on, or somebody pressed Stop."""
        was = bool(self.sounding)
        was = await self._quiet_here() or was
        self.sounding, self._sounds_on = "", None
        await self.broadcast({"type": "stop_sound"})
        return was

    async def _on_stop_sound_message(self, _ws: web.WebSocketResponse | None, _data: dict[str, object]) -> None:
        await self.stop_sounds()

    async def _handle_stop_sound(self, _request: web.Request) -> web.Response:
        """The same for the suite's other apps, and for Claude. {"stopped": whether anything was playing}."""
        return web.json_response({"stopped": await self.stop_sounds()})

    async def _on_voice_undo_message(self, _ws: web.WebSocketResponse | None, _data: dict[str, object]) -> None:
        """Undo, beside what voice control did."""
        _, told = await self.spoken.undo()
        await self.spoken.say(told)

    def _take_piece(self, take_id: int) -> list[dict[str, Any]]:
        from .linecheck import public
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
        if self.sounding == SPEAKERS:
            await self._sounding_now("")

    async def _on_leave_out_message(self, ws: web.WebSocketResponse | None, data: dict[str, object]) -> None:
        """Delete a line from the edit, or put it back (LineCheck.leave_out). An edit already made says it is behind."""
        out = data.get("out") is not False
        if self.is_prompting or self.free.on:
            await self.broadcast({"type": "error", "message": "Stop first, then change the lines"})
            return
        await asyncio.to_thread(self.review_player.stop)
        if not await self.line_check.leave_out(self._int_or_none(data.get("line")), out):
            return
        behind = await self.edit_behind()
        await self.broadcast({"type": "left_out", "line": data.get("line"), "out": out, "behind": behind})

    async def _on_leave_out_end_message(self, ws: web.WebSocketResponse | None, _data: dict[str, object]) -> None:
        """The end of a freestyle, from where somebody says that they have finished: out of the edit. Each line can be put back."""
        end = self.line_check.ending()
        for line in end["lines"] if end else []:
            await self._on_leave_out_message(ws, {"line": line})

    async def _on_good_take_message(self, _ws: web.WebSocketResponse | None, data: dict[str, object]) -> None:
        """A line the prompter wants read again is good as it was read, or isn't after all (Assist.good)."""
        line, on = self._int_or_none(data.get("line")), data.get("on") is not False
        if line is None:
            return
        await asyncio.to_thread(self.review_player.stop)
        why = await self.assist.good(line, on)
        await self.broadcast({"type": "error", "message": why} if why else {"type": "good_taken", "line": line, "on": on})

    async def edit_behind(self) -> bool:
        """The lines of the recording in hand were changed: an edit made of it says it is behind. Was there one?"""
        job = self.pipeline.jobs.get(self.line_check.stamp or "")
        if job is None or job["stages"]["conform"]["state"] not in ("done", "running"):
            return False
        sent = job["stages"]["deliver"]["state"] in ("done", "running")
        job["stages"]["conform"]["behind"] = "Lines changed since: make the edit again" + (", then send it" if sent else "")
        self.pipeline.save()
        await self._jobs_changed()
        return True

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
            passed = {s.index for s in check.unread_lines(passed=True)}
            by_line = {line["sentence"]: line for line in check.lines() if not line["retired"]}
            read = {k: line["best"] for k, line in by_line.items()}
            for sentence in check.sentences:
                best = read.get(sentence.index)
                said = ""
                if best and best.get("online") == "done" and best.get("heard"):
                    words = str(best["heard"]).split()
                    cut = set(best.get("cut") or []) if len(words) == len(best.get("words") or []) else set()
                    said = " ".join(word for n, word in enumerate(words) if n not in cut)
                line = by_line.get(sentence.index)
                out = line["out"] if line else sentence.index in passed
                state = "out" if out else "retake" if sentence.index in redo else "read" if best else "unread"
                takes = [t for t in (line["takes"] if line else []) if not t.get("falseStart")]
                lines.append({"text": sentence.text, "said": said, "state": state, "line": sentence.index,
                              "free": bool(line and all(t.get("freestyle") for t in line["takes"])),
                              "id": best["id"] if best else None, "redo": bool(best and best.get("redo")),
                              "madeGood": bool(best and best.get("madeGood")),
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
        self.assist.told(message)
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
        smooth: dict[str, Any] | None = None,
    ) -> None:
        """
        Send position update to all clients. `smooth`: heard and followed the smooth way. Sent for everything
        heard, whether or not the place moved, so that the screens know there is a voice, and if it is on the script.
        """
        self.take_log.on_position(word_index)
        self.camera_marks.reached(word_index)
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
            **({"smooth": smooth} if smooth is not None else {}),
        })

    async def start(self) -> None:
        """Start the web server."""
        start_time = time.time()
        print(f"[SERVER] Starting web server setup at {start_time}")

        self.line_check.write_in_thread = True      # the log is pushed to the drive off the main loop
        self.projects.write_in_thread = True
        if not self.media_problem:                  # with the recordings' drive not there, it waits for a start when it is
            self.projects.from_folders(self.line_check.recordings(every=True))
            if not self.projects.read_only:
                self.imports.settle(self._drive_found(), self._drive_ids() or {})
        self._volume_task = asyncio.create_task(self.sound_page.bring_back())
        self._first_of_this_kind()
        self.pipeline.start()
        self.footage.start()
        self.clearing_page.start()
        self._others_task = asyncio.create_task(self._watch_others())
        self._carried_task = asyncio.create_task(self._watch_carried())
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
        self._camera_test_task = asyncio.create_task(self.cameras_page.test.after_restart())

        if self.ups_task is None and (self.power.available or Board.present()):
            self.ups_task = asyncio.create_task(self.ups.run())
        if self.sound_task is None and shutil.which("bluealsa-cli"):
            self.sound_task = asyncio.create_task(self._sound_watch())
        self._battery_start()
        if self.net_task is None and self.net.available:
            self.net_task = asyncio.create_task(self.net.run())
            self.wifi_task = asyncio.create_task(self._wifi_tidy())
            self.network_task = asyncio.create_task(self._network_watch())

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
        self.room.close()           # what is recorded is finished, so its files open
        if self._mix_task is not None:
            self._mix_task.cancel()
        await self.camera_access.stop()
        await self.practice.close()
        await self.spoken.close()
        self.monitor.stop()
        self.review_player.stop()
        self.line_check.settle()            # the last take's log is on the drive before it goes
        if self._others_task is not None:
            self._others_task.cancel()
            self._others_task = None
        if self._carried_task is not None:
            self._carried_task.cancel()
            self._carried_task = None
        await self.footage.stop()
        await self.samples.stop()
        await self.clearing_page.stop()
        await self.pipeline.stop()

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
            if self.wifi_task:
                self.wifi_task.cancel()
            if self.network_task:
                self.network_task.cancel()
            self.net_task = None

        if self.runner:
            await self.runner.cleanup()

    def _get_html(self) -> str:
        """Load and return the HTML for the autocue interface from static/index.html."""
        static_dir: Path = Path(__file__).parent / "static"
        html_path: Path = static_dir / "index.html"
        return html_path.read_text(encoding="utf-8")
