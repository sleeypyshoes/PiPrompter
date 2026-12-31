# Copyright © 2025 Ed Nutting
# SPDX-License-Identifier: MIT
# See LICENSE file for details

"""
Main autocue application.
Orchestrates audio capture, transcription, script tracking, and the web UI.
"""

import argparse
import asyncio
import contextlib
import logging
import os
import queue
import re
import signal
import subprocess
import sys
import time
import traceback
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from . import camera_access, debug_log, projectfolder, suite, window
from .audio import (
    AudioCapture,
    device_name,
    find_input,
    list_devices,
    rescan_devices,
    sound_cards,
)
from .config import (
    DEFAULT_CONFIG,
    Config,
    DisplaySettings,
    DriveSyncConfig,
    TrackingSettings,
    TranscriptionConfig,
    get_config_path,
    get_display_settings,
    get_tracking_settings,
    load_config,
    save_config,
)
from .drive_sync import DriveSync, PublicFolderClient
from .follow import Follower
from .judge import Heard
from .listener import Listener
from .providers import get_all_available_models
from .server import WebServer
from .soundcheck import copy_room
from .threaded_tracker import ThreadedTracker
from .transcribe import Transcriber, download_model

logger = logging.getLogger(__name__)


# Transcript files location (in project root)
TRANSCRIPT_DIR = Path(__file__).parent.parent.parent / "transcripts"


def _model_key(config: Any) -> tuple[Any, Any]:
    """Provider and model id, for spotting a model change."""
    return (config.get("provider"), config.get("model_id"))


def script_vocabulary(parsed: Any) -> list[str]:
    """
    Words the recogniser should listen for: every word of the script as
    written (lower case, apostrophes kept, as in the model's dictionary) plus
    the spoken forms of numbers and symbols.
    """
    words: set[str] = set()
    for token in parsed.raw_tokens:
        for part in re.split(r"[\s\-–—/]+", token.text.lower().replace("’", "'")):
            word = re.sub(r"^[^\w']+|[^\w']+$", "", part).strip("'")
            if word and re.search(r"[a-z]", word) and not re.search(r"\d", word):
                words.add(word)
    for spoken in parsed.speakable_words:
        for expansion in spoken.all_expansions:
            words.update(w.lower() for w in expansion if w and re.search(r"[a-z]", w.lower()))
        if spoken.text and re.fullmatch(r"[a-z']+", spoken.text.lower()):
            words.add(spoken.text.lower())
    return sorted(words)



BUSY_REST, IDLE_REST = 0.01, 0.05     # seconds between turns of the main loop: in use, and with nothing running
MASTER_TAIL = 2.0       # seconds the master recording runs on after Stop

class AutocueApp:
    """
    Main autocue application that coordinates all components.
    """

    def __init__(
        self,
        transcription_config: TranscriptionConfig | None = None,
        host: str = "127.0.0.1",
        port: int = 8000,
        audio_device: int | None = None,
        audio_channel: int | None = None,
        audio_device_name: str | None = None,
        chunk_ms: int = 100,
        takes_dir: str = "takes",
        media_dir: str | None = None,
        media_problem: str = "",
        tc_fps: int = 25,
        display_settings: DisplaySettings | None = None,
        tracking_settings: TrackingSettings | None = None,
        save_transcript: bool = False,
        scripts_folder: str | None = None,
        drive_sync: DriveSyncConfig | None = None,
        remote_access: dict | None = None,
    ) -> None:
        self.remote_access = remote_access
        # type: ignore[assignment]
        self.transcription_config: TranscriptionConfig = (
            transcription_config or DEFAULT_CONFIG["transcription"]
        )
        self.host: str = host
        self.port: int = port
        self.audio_device: int | None = audio_device
        self.audio_channel: int | None = audio_channel
        # The mic is found by name when it opens: device numbers shift
        # when USB devices are plugged in or out
        self.audio_device_name: str | None = audio_device_name
        self._mic_missing = False          # chosen mic gone: reopen it when it's back
        self._sound_cards: str | None = None
        self._next_audio_check = 0.0
        self._next_mic_retry = 0.0
        # The last fault in the main loop, so a repeating one is not logged every time
        self._loop_fault, self._loop_fault_at, self._loop_fault_count = "", 0.0, 0
        self._meter_audio = False          # the mic is open only for the level meter
        self._next_meter_try = 0.0
        self.takes_dir: str = takes_dir
        self.media_dir, self.media_problem = media_dir, media_problem
        self.tc_fps: int = tc_fps
        self.chunk_ms: int = chunk_ms
        # type: ignore[assignment]
        self.display_settings: DisplaySettings = (
            display_settings or DEFAULT_CONFIG["display"]
        )
        # type: ignore[assignment]
        self.tracking_settings: TrackingSettings = (
            tracking_settings or DEFAULT_CONFIG["tracking"]
        )
        self.save_transcript: bool = save_transcript
        self.scripts_folder: str | None = scripts_folder
        self.drive_sync_config: DriveSyncConfig | None = drive_sync
        self.drive_sync: DriveSync | None = None

        self.audio: AudioCapture | None = None
        self.transcriber: Transcriber | None = None
        # Second, open-vocabulary recogniser: notes what was said on each take
        self.listener: Listener | None = None
        self.tracker: ThreadedTracker | None = None
        # Following the smooth way: fed by the second recogniser, and the first then rests
        self.follower: Follower | None = None
        self._finished_words: queue.Queue[tuple[list[Heard], bool]] = queue.Queue()
        self.server: WebServer | None = None
        self.presence = suite.this_copy()
        self.show: Callable[[], subprocess.Popen[bytes] | None] | None = None      # opens the window, where one was asked for
        self._master_until: float | None = None    # when the run's master recording is to end
        self.transcript_file: Path | None = None

        self.running: bool = True       # until it is told to stop, which can be while it is still starting

        # Track last sent position to avoid duplicate updates
        self._last_sent_word_index: int | None = None
        self._last_sent_line_index: int | None = None
        self._last_sent_word_offset: int | None = None

        # Cache latest transcript for UI display
        self._latest_transcript: str = ""

        # Latency readout: arrival time of the audio behind the latest
        # transcription, and a smoothed speech-to-screen delay
        self._last_submitted_audio_time: float = 0.0
        self._latency_ema: float | None = None

    def write_transcript(self, text: str, is_partial: bool) -> None:
        """Write recognized text to the transcript file."""
        if not self.save_transcript or not self.transcript_file:
            return
        # Only write final (non-partial) results to avoid duplicates
        if not is_partial and text.strip():
            with open(self.transcript_file, 'a', encoding='utf-8') as f:
                f.write(f"{text}\n")

    async def start_transcript(self) -> None:
        """Start transcript recording."""
        assert self.server is not None, "Server must be initialized"
        if self.save_transcript and self.transcript_file:
            # Already recording
            await self.server.send_transcript_status(True, str(self.transcript_file))
            return

        self.save_transcript = True
        TRANSCRIPT_DIR.mkdir(exist_ok=True)
        timestamp: str = datetime.now().strftime("%Y%m%d_%H%M%S")
        self.transcript_file = TRANSCRIPT_DIR / f"transcript_{timestamp}.txt"
        with open(self.transcript_file, 'w', encoding='utf-8') as f:
            f.write(
                f"=== Transcript started at {datetime.now().isoformat()} ===\n\n")
        print(f"Transcript recording started: {self.transcript_file}")
        await self.server.send_transcript_status(True, str(self.transcript_file))

    async def stop_transcript(self) -> None:
        """Stop transcript recording."""
        assert self.server is not None, "Server must be initialized"
        if not self.save_transcript:
            # Already stopped
            await self.server.send_transcript_status(False)
            return

        if self.transcript_file:
            with open(self.transcript_file, 'a', encoding='utf-8') as f:
                f.write(
                    f"\n=== Transcript ended at {datetime.now().isoformat()} ===\n")
            print(f"Transcript recording stopped: {self.transcript_file}")

        self.save_transcript = False
        self.transcript_file = None
        await self.server.send_transcript_status(False)

    async def _initialize_audio_and_transcriber(self) -> bool:
        """
        Initialize audio capture and transcriber (called when prompting
        starts). False when the speech model could not be loaded: the
        screens are told and prompting is stopped, and the server stays up.
        """
        assert self.server is not None, "Server must be initialized"

        if self.audio is None:
            await self._start_audio()
        # The mic's recording of the run begins now, not after the model has loaded (3 to 4 s the
        # first time after a start-up): the cameras are already rolling
        self._master_tick()

        if self.transcriber is None:
            provider = self.transcription_config['provider']
            model_id = self.transcription_config['model_id']
            print(f"Loading transcription model: {provider} / {model_id}")

            # Notify clients that model is loading
            await self.server.send_model_loading_status("loading", provider, model_id)

            # Run model loading in executor to avoid blocking
            loop = asyncio.get_event_loop()
            try:
                self.transcriber = await loop.run_in_executor(
                    None,
                    lambda: Transcriber(
                        provider=provider,
                        model_id=model_id,
                        model_path=self.transcription_config.get("model_path"),
                    )
                )
            except Exception as e:  # noqa: BLE001 - say so and go back to the ready screen
                print(f"[MODEL] Could not load {provider} / {model_id}: {e}")
                traceback.print_exception(type(e), e, e.__traceback__)
                await self.server.send_model_loading_status("error", provider, model_id)
                await self.server.broadcast({
                    "type": "error",
                    "message": f"The speech model could not be loaded: {e}"})
                if self.server.mover.steady:
                    return True         # it needs no voice: the script goes on, and the mic is still recorded
                await self.server.stop_prompting()
                return False

            self._apply_vocabulary()

            # Notify clients that model is ready
            await self.server.send_model_loading_status("ready", provider, model_id)
            print(f"Transcription model loaded: {provider} / {model_id}")
        self._sync_listener()
        return True

    def _sync_listener(self, restart: bool = False) -> None:
        """
        Run the line check's recogniser while prompting with the line check
        on, and stop it otherwise. It shares the loaded Vosk model.
        """
        check = getattr(self.server, "line_check", None)
        if check is None:
            return
        free = getattr(self.server, "free", None)
        # A freestyle shoot always wants it: its live captions and its rough words are this recogniser's
        wanted = (check.enabled or bool(free is not None and free.on) or self._smooth) and self.transcriber is not None
        if self.listener and (restart or not wanted):
            self.listener.stop()
            self.listener = None
        check.unavailable = ""
        if wanted and self.listener is None and self.transcriber is not None:
            model = getattr(getattr(self.transcriber, "_provider", None), "model", None)
            if self.transcription_config.get("provider") == "vosk" and model is not None:
                self.listener = Listener.for_vosk(model, self.transcriber.sample_rate)
                self.listener.on_words = self._heard
                if check.enabled:
                    print("[TAKE] Noting what was said")
            else:
                check.unavailable = "Noting what was said needs a Vosk speech model"
                print(f"[LINE] {check.unavailable}")
        check.listening = self.listener is not None and check.enabled
        ending = getattr(self.server, "ending", None)
        if ending is not None:
            listener = self.listener
            ending.words = listener.words if listener is not None else None
            ending.heard_to = lambda: listener.heard_to if listener is not None else None
        self._sync_follower()

    # ------------------------------------------------- following the smooth way

    @property
    def _smooth(self) -> bool:
        """Wanted, and there is a recogniser that hears everything to follow with (Vosk's)."""
        mover = getattr(self.server, "mover", None)
        return ((self.tracking_settings.get("follow", "smooth") == "smooth" or (mover is not None and mover.steady))
                and self.transcription_config.get("provider") == "vosk")

    def _sync_follower(self, rebuild: bool = False, at: int | None = None) -> None:
        """A follower on the script in hand while the listener runs and the smooth way is chosen; none otherwise."""
        server = self.server
        parsed = getattr(server, "parsed_script", None)
        free = getattr(server, "free", None)
        if (server is None or parsed is None or not self._smooth or self.listener is None
                or (free is not None and free.on)):
            self.follower = None
        elif self.follower is None or rebuild:
            self.follower = Follower(parsed, not self.tracking_settings.get("skip_headers", False),
                                     self._current_raw_position() if at is None else at, before=self.follower, knows=self._knows())
            if server.is_paused:
                self.follower.pause()
        if server is not None:
            server.follower = self.follower
            server.line_check.placed = self.follower.words if self.follower is not None else None

    def _knows(self) -> Callable[[str], bool] | None:
        """Whether the recogniser has a word at all: several together that it hasn't are in another language."""
        model = getattr(getattr(self.transcriber, "_provider", None), "model", None)
        find = getattr(model, "vosk_model_find_word", None)
        return (lambda word: find(word) >= 0) if find is not None else None

    def _heard(self, words: list[Heard], final: bool) -> None:
        """From the listener's thread: what it has heard of the stretch in progress."""
        follower = self.follower
        if follower is None:
            return
        paused = follower.paused
        follower.hear(words, final)
        if final and words:
            self._finished_words.put((words, paused))

    async def _follow_tick(self) -> None:
        """Tell the screens where the reader is, as often as anything new is heard."""
        server, follower = self.server, self.follower
        while True:
            try:
                words, paused = self._finished_words.get_nowait()
            except queue.Empty:
                break
            text = " ".join(h.word for h in words)
            self.write_transcript(text, False)
            if server is not None:
                server.take_log.on_heard(text)
                server.line_check.note_heard(words, paused)
        if server is None or follower is None:
            return
        if server.mover.steady:
            # The voice moves nothing. In a run of retakes it does say when a line has been read
            place = follower.news()
            if place is not None and place.on and server.jump_requested is None:
                server.redo_heard(place.raw)
            return
        if server.is_paused:
            return
        if server.redos is None or server.redo_line is not None:    # not once a run's last line is read: nothing is left to go on to
            follower.quiet(server.redo_line)
        place = follower.news()
        if place is not None:
            await server.mover.heard(place.on)
        if place is None or server.jump_requested is not None or server.reset_requested:
            return
        lag = (time.monotonic() - self.audio.last_chunk_time) if self.audio else 0.0
        back = place.moved and self._last_sent_word_index is not None and place.raw < self._last_sent_word_index
        self._last_sent_word_index = place.raw
        await server.send_position(
            word_index=place.raw, line_index=0, word_offset=0, confidence=100.0 if place.on else 50.0,
            is_backtrack=back, latency_ms=round(1000 * lag) if 0 <= lag < 2 else None,
            smooth={"on": place.on, "away": place.away, "moved": place.moved,
                    "age": round(max(0.0, time.monotonic() - place.at), 2)})

    def _master_tick(self) -> None:
        """
        The mic is recorded whole from Start to Stop (and a moment more,
        for the end of the last line), as the run's master. Called on
        every turn of the loop.
        """
        if self.server is None:
            return
        check = self.server.line_check
        now = time.monotonic()
        audio = self.audio
        want = bool(self.server.is_prompting and check.in_session and check.settings.get("keep_audio"))
        if check.master is not None and (audio is None or getattr(audio, "master", None) is not check.master):
            check.end_master()              # the mic went (and closed the file) in the middle of the run
        checked = sound_check = getattr(self.server, "sound_check", None)
        page = getattr(self.server, "cameras_page", None)
        if page is not None and (page.test._tape is not None or page.test.want_path() is not None):
            sound_check = page.test             # "Test my cameras" records it the same way (cameratest.py)
        if sound_check is not None and not want:
            # The sound check's room tone and line are recorded the same way, while no read is
            wanted = sound_check.want_path()
            if wanted is not None:
                self.server._keep_mic_open()
            tape = getattr(audio, "master", None) if audio is not None else None
            if tape is not None and tape is sound_check._tape and (wanted is None or tape.path != wanted):
                audio.end_record()
                sound_check.ended(tape)
                tape = None
            if wanted is not None and audio is not None and hasattr(audio, "record") and tape is None and check.master is None:
                made = audio.record(wanted, 32)
                if made is not None:
                    sound_check.started(made)
            if sound_check._tape is not None or wanted is not None:
                return
        if audio is None or not hasattr(audio, "record"):
            return
        if want:
            self._master_until = None
            if sound_check is not None and sound_check._tape is not None and audio.master is sound_check._tape:
                # A read began in the middle of a sound check: the check gives way
                audio.end_record()
                sound_check.ended(audio.master)
                sound_check.abandon()
            tape = check.master
            if tape is not None and check.audio_dir is not None and tape.path.parent != check.audio_dir:
                audio.end_record()              # another recording begun before the last one's sound had ended
                check.end_master()
            if audio.master is None:
                path = check.master_path()
                tape = audio.record(path, int(check.settings.get("audio_bits") or 32)) if path is not None else None
                if tape is not None:
                    check.begin_master(tape)
                    if checked is not None:
                        copy_room(checked.room_file, path.parent)      # the latest room tone goes with the recording
        elif audio.master is not None:
            if self._master_until is None:
                self._master_until = now + MASTER_TAIL
            elif now >= self._master_until:
                audio.end_record()
                check.end_master()
                self._master_until = None

    async def _start_audio(self, quiet: bool = False, silent: bool = False) -> bool:
        """Open the selected audio input and tell the UI how it went.
        quiet: a retry while waiting for an unplugged mic; only report success.
        silent: opened for the level meter; report nothing."""
        assert self.server is not None, "Server must be initialized"
        if not quiet:
            print("Initializing audio capture...")
        if self.audio is None:
            # See mics plugged in since the last look. On this thread, like
            # every PortAudio call, so it never overlaps opening a stream.
            with contextlib.suppress(Exception):
                rescan_devices()
        device = self.audio_device
        if self.audio_device_name:
            found = find_input(self.audio_device_name)
            if found is None:
                self._mic_missing = True
                if not quiet:
                    print(f"[AUDIO] '{self.audio_device_name}' is not connected")
                    await self.server.broadcast({
                        "type": "audio_status", "ok": False, "flash": "Mic not connected",
                        "message": f"{self.audio_device_name} isn't connected. Plug it in and it "
                                   "will be picked up, or choose another input."})
                return False
            device = found
        self.audio = AudioCapture(
            chunk_duration_ms=self.chunk_ms,
            device=device,
            channel=self.audio_channel,
            full=True,      # the device's own rate, in float: what the master recording is made from
            rate=self._mic_setting("audio_rate"),
            gain_db=self._mic_setting("gain_db"),
        )
        try:
            self.audio.start()
        except Exception as e:  # noqa: BLE001 - PortAudio errors vary
            # Keep the server running so the input can be changed from the UI
            self.audio = None
            self._mic_missing = True
            if not quiet:
                print(f"[AUDIO] {e}")
                logger.error("Audio input failed to open: %s", e)
                await self.server.broadcast({
                    "type": "audio_status", "ok": False,
                    "message": f"Could not open audio input: {str(e).splitlines()[0]}"})
            return False
        self._mic_missing = False
        if silent:
            return True
        await self.server.broadcast({
            "type": "audio_status", "ok": True,
            "flash": "Mic back" if quiet else None,
            "message": f"Listening: {self.audio.description}"})
        return True

    def _mic_setting(self, name: str) -> Any:
        """The mic's gain or sample rate as set in the remote."""
        check = getattr(self.server, "line_check", None)
        value = check.settings.get(name) if check is not None else None
        return (float(value or 0.0) if name == "gain_db" else int(value or 0))

    def _practice_model(self) -> Any:
        """The speech model for a practice ("Show me how"), on a thread. None where nothing can follow with it."""
        config = self.transcription_config
        if config.get("provider") != "vosk":
            return None
        transcriber = Transcriber(provider="vosk", model_id=config["model_id"], model_path=config.get("model_path"))
        return getattr(getattr(transcriber, "_provider", None), "model", None)

    async def _meter_tick(self) -> None:
        """
        The level meter in the remote: while one is being watched and the
        prompter is not running, the mic is opened just to measure it, and
        closed again when nobody is looking. (While prompting, the levels
        come from the sound already being read.)
        """
        server = self.server
        if server is not None and self.audio is not None:
            self.audio.set_gain(self._mic_setting("gain_db"))      # the gain follows the remote as it is turned
            server.mic_opened = {"rate": self.audio.rate, "asked": self.audio.want_rate}
        if server is None or self._prompting_active():
            self._meter_audio = False
            return
        if self._meter_audio and self.audio is not None and self.audio.want_rate != self._mic_setting("audio_rate"):
            self.audio.stop()       # another sample rate was chosen: opened again at it below
            self.audio = None
        if server.meter_wanted():
            now = time.monotonic()
            if self.audio is None and now >= self._next_meter_try:
                # Voice control may want it all day, and there may be no microphone: that is looked for less often
                self._next_meter_try = now + (2.0 if now < server.meter_until else 10.0)
                missing = self._mic_missing
                if await self._start_audio(quiet=True, silent=True):
                    self._meter_audio = True
                else:
                    self._mic_missing = missing
            if self.audio is not None:
                chunk = await asyncio.get_event_loop().run_in_executor(None, self.audio.get_chunk, 0.05)
                if chunk:
                    server.note_level(chunk)
                    server.note_speech(chunk)
                    if server.listeners:
                        server.hear(chunk, self.audio.sample_rate)
                    server.practice.feed(chunk, self.audio.last_chunk_time)
                    server.spoken.feed(chunk, self.audio.last_chunk_time)
        elif self._meter_audio:
            if self.audio is not None:
                self.audio.stop()
                self.audio = None
            self._meter_audio = False

    async def _check_audio_hotplug(self) -> None:
        """
        About once a second: notice mics being plugged in or out.

        * The chosen mic stops delivering audio (unplugged mid-take): close
          it and wait for it to come back.
        * The sound card list changes: look for devices again so the new mic
          appears in Settings straight away. A working mic is reopened
          around the rescan (a moment's gap), as PortAudio can't rescan
          with a stream open.
        * While prompting with the chosen mic missing: try to reopen it.
        """
        assert self.server is not None, "Server must be initialized"
        now = time.monotonic()
        if now < self._next_audio_check:
            return
        self._next_audio_check = now + 1.0

        cards = sound_cards()
        changed = cards is not None and self._sound_cards is not None and cards != self._sound_cards
        if cards is not None:
            self._sound_cards = cards

        if self.audio is not None and not self.audio.is_alive(now=now):
            lost = self.audio.description
            print(f"[AUDIO] Lost the input: {lost}")
            self.audio.stop()
            self.audio = None
            self._mic_missing = True
            self._next_mic_retry = now + 2.0
            self._mic_unplugged()
            if getattr(self.server, "sound_check", None) is not None:
                await self.server.sound_check.lost()
            if getattr(self.server, "cameras_page", None) is not None:
                await self.server.cameras_page.test.lost()
            await self.server.broadcast({
                "type": "audio_status", "ok": False, "flash": "Mic lost",
                "message": f"Lost the mic ({lost}). Waiting for it to come back, "
                           "or choose another input."})

        if changed:
            print("[AUDIO] Sound devices changed")
            if self.audio is not None:
                self.audio.stop()
                self.audio = None
                if await self._start_audio(quiet=True):
                    if self.transcriber:
                        self.transcriber.reset()
                else:
                    await self._start_audio()   # report why
            else:
                with contextlib.suppress(Exception):
                    rescan_devices()
            with contextlib.suppress(Exception):
                if self.audio_device_name and find_input(self.audio_device_name) is None:
                    self._mic_unplugged()
            await self.server.broadcast({"type": "audio_devices_changed"})

        if (self._mic_missing and self.audio is None and self._prompting_active()
                and (changed or now >= self._next_mic_retry)):
            self._next_mic_retry = now + 3.0
            if await self._start_audio(quiet=True):
                print(f"[AUDIO] Input back: {self.audio.description if self.audio else ''}")
                if self.transcriber:
                    self.transcriber.reset()

    def _mic_unplugged(self) -> None:
        if (ear := getattr(self.server, "ear", None)) is not None:
            ear.unplugged()

    def _prompting_active(self) -> bool:
        """True while prompting (the recogniser is loaded)."""
        return self.transcriber is not None

    async def _switch_audio_input(
        self, device: int | None, channel: int | None, name: str | None = None
    ) -> None:
        """Change audio input now, without restarting prompting."""
        assert self.server is not None, "Server must be initialized"
        unchanged = (device == self.audio_device and channel == self.audio_channel
                     and name == self.audio_device_name)
        if unchanged and (self.audio is not None or not self._prompting_active()):
            return
        if self.audio:
            self.audio.stop()
            self.audio = None
        self.audio_device = device
        self.audio_channel = channel
        self.audio_device_name = name
        self._mic_missing = False
        print(f"Audio input changed to device {device}, channel {channel or 'mix'}")
        if self._prompting_active():
            if await self._start_audio() and self.transcriber:
                self.transcriber.reset()
        else:
            await self.server.broadcast({
                "type": "audio_status", "ok": True,
                "message": "Saved. Used when prompting starts."})

    async def _reload_transcriber(self) -> None:
        """
        Load the newly selected model while prompting. The old model keeps
        working until the new one has loaded, and stays if loading fails.
        """
        assert self.server is not None, "Server must be initialized"
        if not self._prompting_active():
            return  # loaded when prompting starts
        provider = self.transcription_config['provider']
        model_id = self.transcription_config['model_id']
        await self.server.send_model_loading_status("loading", provider, model_id)
        loop = asyncio.get_event_loop()
        try:
            new_transcriber = await loop.run_in_executor(
                None,
                lambda: Transcriber(
                    provider=provider,
                    model_id=model_id,
                    model_path=self.transcription_config.get("model_path"),
                )
            )
        except Exception as e:  # noqa: BLE001 - report and keep the old model
            print(f"[MODEL] Could not load {model_id}: {e}")
            await self.server.send_model_loading_status("error", provider, model_id)
            await self.server.broadcast({
                "type": "transcription_config_updated", "success": False,
                "error": f"Could not load {model_id}: {str(e).splitlines()[0]}"})
            return
        self.transcriber = new_transcriber
        self._apply_vocabulary()
        self._sync_listener(restart=True)   # it was using the old model
        await self.server.send_model_loading_status("ready", provider, model_id)
        print(f"Transcription model loaded: {provider} / {model_id}")

    def _apply_vocabulary(self) -> None:
        """Point the recogniser at the script's words (or the full vocabulary)."""
        if not self.transcriber or not self.server:
            return
        words: list[str] | None = None
        if self.tracking_settings.get("restrict_vocabulary", True) and self.server.parsed_script:
            words = script_vocabulary(self.server.parsed_script) or None
        self.transcriber.set_vocabulary(words)

    def _current_raw_position(self) -> int:
        """The prompter's current word (raw token index)."""
        if self._last_sent_word_index is not None:
            return self._last_sent_word_index
        return self.server.take_log.position if self.server else 0

    def _speakable_index_for_raw(self, raw_index: int) -> int | None:
        """First speakable word at or after a raw token (or the last before it)."""
        parsed = self.server.parsed_script if self.server else None
        if parsed is None:
            return None
        for r in range(max(0, raw_index), parsed.total_raw_tokens):
            found = parsed.raw_to_speakable.get(r)
            if found:
                return found[0]
        for r in range(min(raw_index, parsed.total_raw_tokens) - 1, -1, -1):
            found = parsed.raw_to_speakable.get(r)
            if found:
                return found[-1]
        return None

    def _build_tracker(self, script: str, raw_position: int | None = None) -> None:
        """(Re)create the tracker, optionally continuing from a word."""
        if self.tracker:
            self.tracker.shutdown()
        self.tracker = ThreadedTracker(
            script,
            window_size=self.tracking_settings.get("window_size", 8),
            match_threshold=self.tracking_settings.get("match_threshold", 65.0),
            jump_threshold=self.tracking_settings.get("backtrack_threshold", 3),
            max_jump_distance=self.tracking_settings.get("max_jump_distance", 50),
            skip_headers=self.tracking_settings.get("skip_headers", False),
            partial_throttle_ms=50,
            max_queue_size=10,
        )
        if raw_position:
            speakable = self._speakable_index_for_raw(raw_position)
            if speakable:
                self.tracker.jump_to(speakable)
        self._sync_follower(rebuild=True, at=raw_position or 0)
        self._last_sent_word_index = None
        self._last_sent_line_index = None
        self._last_sent_word_offset = None

    async def _cleanup_audio_and_transcriber(self) -> None:
        """Clean up audio capture and transcriber (called when prompting stops)."""
        if self.audio:
            self.audio.stop()
            self.audio = None
            print("Audio capture stopped")
        self._mic_missing = False

        if self.transcriber:
            self.transcriber = None
            print("Transcriber unloaded")
        self._sync_listener()

    async def start(self) -> None:
        """Start the autocue application."""
        print("Starting Autocue...")

        print("Starting web server...")
        self.server = WebServer(
            host=self.host,
            port=self.port,
            initial_settings=self.display_settings,
            scripts_folder=self.scripts_folder,
            takes_dir=self.takes_dir,
            media_dir=self.media_dir,
            media_problem=self.media_problem,
            tc_fps=self.tc_fps,
            remote_access=self.remote_access,
        )
        self.server.quit = lambda: setattr(self, "running", False)
        self.server.own_window = self.show is not None
        self.server.audio_idle = lambda: self.audio is None
        self.server.practice.load = self.server.spoken.load = self._practice_model
        await self.server.start()
        self.server.spoken.begin()
        self.presence.opened(self.port)     # the suite's other apps on this computer can find it now
        await self._list_shoots()
        self.server.tell_studio = self._list_shoots
        await self.server.restore_last()
        await self.server.practice.greet()
        self._start_drive_sync()

        # Don't start audio or load transcriber yet - wait for user to click Start

        print("\n✓ Autocue ready!")
        print(f"  Open http://{self.host}:{self.port} in your browser")
        print(f"  Live script editor: http://{self.host}:{self.port}/edit")
        print("  Press Ctrl+C to stop\n")

        # Main processing loop - run as background task to keep event loop responsive
        print(f"[DEBUG] Creating process loop task at {time.time()}")
        process_task = asyncio.create_task(self._process_loop())
        window_task = asyncio.create_task(self._window()) if self.show is not None else None

        # Wait for the process task to complete (only happens on shutdown)
        try:
            await process_task
        except asyncio.CancelledError:
            print("[DEBUG] Process task cancelled")
        if window_task is not None:
            window_task.cancel()

    async def _window(self) -> None:
        """The window that was asked for, and closing it closes the prompter: but never in the middle of a read or a shoot."""
        assert self.show is not None and self.server is not None
        process = await asyncio.to_thread(self.show)
        if process is None:
            return
        try:
            gone = window.PageGone()
            while process.poll() is None or await asyncio.to_thread(window.is_open, process):
                if sys.platform == "darwin" and gone(self.server.screens_here(), time.monotonic()):
                    window.close(process)
                    break
                await asyncio.sleep(0.5)
        except asyncio.CancelledError:          # the prompter was stopped another way: its window goes with it
            window.close(process)
            raise
        while self.server.is_prompting or self.server.free.on:
            await asyncio.sleep(0.5)
        print("The window was closed")
        self.running = False

    async def _loop_failed(self, exc: Exception) -> None:
        """
        Something in the main loop raised. It is written to the log with
        where it came from, the screens are told, and the loop carries on:
        a fault in one part must not end the read. The same fault over and
        over is waited out a little longer each time and logged only now
        and again.
        """
        what = f"{type(exc).__name__}: {exc}"
        now = time.monotonic()
        again = what == self._loop_fault and now - self._loop_fault_at < 30.0
        self._loop_fault_count = self._loop_fault_count + 1 if again else 0
        self._loop_fault, self._loop_fault_at = what, now
        if self._loop_fault_count == 0 or self._loop_fault_count % 50 == 0:
            print(f"[LOOP] {what}" + (f" (and {self._loop_fault_count} more like it)" if self._loop_fault_count else ""))
            traceback.print_exception(type(exc), exc, exc.__traceback__)
            if self.server is not None:
                with contextlib.suppress(Exception):
                    await self.server.broadcast({
                        "type": "error",
                        "message": f"Something went wrong ({what}). The prompter is still running."})
        await asyncio.sleep(min(2.0, 0.05 * 2 ** min(self._loop_fault_count, 6)))

    async def _rest(self) -> None:
        """
        The pause between turns of the main loop: short while the mic is open or a read is on. With
        nothing running (a hundred turns a second was most of what the prompter cost an idle Pi) it
        is longer, and ends at once when something is asked: Start, Stop, a freestyle, the meter.
        """
        server = self.server
        if server is None or self.audio is not None or self.transcriber is not None or server.is_prompting:
            await asyncio.sleep(BUSY_REST)
            return
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(server.loop_wake.wait(), IDLE_REST)
        server.loop_wake.clear()

    async def _process_loop(self) -> None:
        """Main loop that processes audio and updates position."""
        assert self.server is not None, "Server must be initialized"
        current_script: str = ""
        # The model chosen at startup (command line or config) is the one in
        # use. The config file only takes over when its model setting changes
        # after startup, i.e. when the user picks a model in the settings
        # panel. Previously the file's value always won on Start, so
        # --model-id was silently ignored.
        current_transcription_config: TranscriptionConfig = dict(  # type: ignore[assignment]
            self.transcription_config)
        startup_file_config = load_config()
        file_transcription_config: dict[str, Any] = dict(
            startup_file_config.get("transcription", DEFAULT_CONFIG["transcription"]))
        # Same rule for the audio input: --device/--channel stay in force
        # unless the device or channel is changed in the settings panel.
        file_audio: tuple[Any, Any] = (
            startup_file_config.get("audio_device"), startup_file_config.get("audio_channel"))

        loop_start = time.time()
        iteration = 0

        while self.running:
            try:
                iteration += 1
                if iteration == 1:
                    print(
                        f"[DEBUG] First loop iteration starting at {time.time()}, {time.time() - loop_start:.3f}s after loop entry")

                # Settings changed in the UI: apply now, no restart needed
                if self.server.apply_requested:
                    requested = self.server.apply_requested
                    self.server.apply_requested = set()
                    config = load_config()
                    if "audio" in requested:
                        file_audio = (config.get("audio_device"), config.get("audio_channel"))
                        await self._switch_audio_input(*file_audio, config.get("audio_device_name"))
                    if "transcription" in requested:
                        new_config = config.get("transcription", DEFAULT_CONFIG["transcription"])
                        file_transcription_config = dict(new_config)
                        if _model_key(new_config) != _model_key(current_transcription_config):
                            self.transcription_config = new_config
                            current_transcription_config = dict(new_config)  # type: ignore[assignment]
                            await self._reload_transcriber()
                            await self.server.spoken.again()
                    if "tracking" in requested:
                        self.tracking_settings = get_tracking_settings(config)
                        if self.tracker and current_script:
                            self._build_tracker(current_script, self._current_raw_position())
                        self._sync_listener()       # the smooth way needs it
                        self._apply_vocabulary()
                    if "line_check" in requested:
                        self._sync_listener()
                    if "mover" in requested:
                        # Steady speed or the voice, in mid-read: the voice is heard either way, so going back
                        # to it carries on from what it has heard
                        self._sync_listener()
                        if self.follower is None and self.tracker and not self.server.mover.steady:
                            self._build_tracker(current_script, self.server.take_log.position)

                await self._check_audio_hotplug()

                # Check for start prompting request
                if self.server.start_prompting_requested:
                    self.server.start_prompting_requested = False
                    # Check if model configuration has changed
                    config = load_config()
                    new_config = config.get("transcription", DEFAULT_CONFIG["transcription"])

                    file_changed = _model_key(new_config) != _model_key(file_transcription_config)
                    if file_changed:
                        file_transcription_config = dict(new_config)
                    if file_changed and _model_key(new_config) != _model_key(current_transcription_config):
                        # Model changed in settings - reload transcriber
                        if self.transcriber:
                            self.transcriber = None
                            self._sync_listener()
                            print("Transcription model changed, reloading...")
                        self.transcription_config = new_config
                        current_transcription_config = dict(new_config)  # type: ignore[assignment]

                    # Also update the audio input, but only if it was changed in
                    # settings since startup. Previously a config file with no
                    # device saved switched back to the Windows default input.
                    new_file_audio = (config.get("audio_device"), config.get("audio_channel"))
                    new_audio_device, new_audio_channel = self.audio_device, self.audio_channel
                    if new_file_audio != file_audio:
                        if new_file_audio[0] != file_audio[0]:
                            new_audio_device = new_file_audio[0]
                            self.audio_device_name = config.get("audio_device_name")
                        if new_file_audio[1] != file_audio[1]:
                            new_audio_channel = new_file_audio[1]
                        file_audio = new_file_audio
                    if (new_audio_device != self.audio_device
                            or new_audio_channel != self.audio_channel):
                        if self.audio:
                            self.audio.stop()
                            self.audio = None
                        self.audio_device = new_audio_device
                        self.audio_channel = new_audio_channel
                        print(f"Audio input changed to device {self.audio_device}, "
                              f"channel {self.audio_channel or 'mix'}")

                    if not await self._initialize_audio_and_transcriber():
                        continue    # the screens have been told why, and are back at the ready screen

                    # Carry on from where the reader stopped (the server has
                    # put that back to the top if they had reached the end)
                    if self.tracker:
                        resume = self.server.take_log.position
                        self.tracker.reset()
                        speakable = self._speakable_index_for_raw(resume) if resume else None
                        if speakable:
                            self.tracker.jump_to(speakable)
                        self._last_sent_word_index = None
                        if self.follower:
                            self.follower.paused = False
                            self.follower.jump(resume)
                        print(f"Tracker starts at word {resume}")

                    if self.transcriber:
                        self.transcriber.reset()
                        print("Transcriber reset")

                    print("Prompting started")
                    await self.server.listening_started()

                # Check for stop prompting request
                if self.server.stop_prompting_requested:
                    self.server.stop_prompting_requested = False
                    free = self.server.free
                    if free.wants_heard:
                        # A freestyle shoot ended: what was heard, placed in the mic track while it is still open
                        free.wants_heard = False
                        free.heard(self.listener.words(free.mono) if self.listener else [],
                                   getattr(self.audio, "master", None) if self.audio else None)
                    if self.follower is not None:
                        self.server.mover.learn(self.follower.pace())
                    await self.server.line_check.end_session(
                        self.listener.words if self.listener else None)
                    await self._cleanup_audio_and_transcriber()
                    # Stop transcript if running
                    if self.save_transcript:
                        await self.stop_transcript()
                    await self.server.drive_after_read()
                    print("Prompting stopped")

                # Check if script has changed
                if self.server.script_text and self.server.script_text != current_script:
                    current_script = self.server.script_text
                    # A live edit while prompting carries on from the mapped word
                    # instead of jumping back to the top
                    live_edit = self.tracker is not None and self.server.script_position_hint is not None
                    hint = self.server.script_position_hint if live_edit else None
                    self.server.script_position_hint = None
                    self._build_tracker(current_script, hint)
                    self._apply_vocabulary()
                    if live_edit:
                        print(f"Script edited live: continuing from word {hint}")
                        continue
                    print(f"Script loaded: {len(self.tracker.words) if self.tracker else 0} words")
                    print(
                        f"Prompter started using transcription model: "
                        f"{self.transcription_config['model_id']} "
                        f"(provider: {self.transcription_config['provider']})"
                    )
                    # Clear debug logs for new session
                    debug_log.clear_logs()
                    # Start transcript if preference was set (via UI checkbox or CLI flag)
                    if self.server.start_transcript_on_script or self.save_transcript:
                        self.server.start_transcript_on_script = False  # Reset flag
                        if not self.transcript_file:  # Don't restart if already recording
                            await self.start_transcript()

                # Check for reset request
                if self.server.reset_requested:
                    self.server.reset_requested = False
                    if self.follower and not self.server.mover.steady:
                        self.follower.jump(0)
                    if self.tracker:
                        self.tracker.reset()
                        print("Position reset to beginning")
                        # Reset last sent position to force update
                        self._last_sent_word_index = None
                        self._last_sent_line_index = None
                        self._last_sent_word_offset = None

                # Check for jump request
                if self.server.jump_requested is not None:
                    raw_token_index: int = self.server.jump_requested
                    self.server.jump_requested = None
                    if self.follower and (not self.server.mover.steady or self.server.redos is not None):
                        self.follower.jump(raw_token_index)
                        self._last_sent_word_index = raw_token_index
                    if self.tracker and self.server.parsed_script:
                        # Convert raw token index to speakable index
                        # When a raw token maps to multiple speakable words (e.g., "2^3" → [2, ^, 3]),
                        # jump to the first speakable word from that raw token
                        speakable_indices = self.server.parsed_script.raw_to_speakable.get(
                            raw_token_index, [])
                        if speakable_indices:
                            speakable_index = speakable_indices[0]
                            self.tracker.jump_to(speakable_index)
                            print(
                                f"Jumped to raw token {raw_token_index} (speakable word {speakable_index})")
                        else:
                            # No speakable words for this raw token (shouldn't happen)
                            print(
                                f"Warning: No speakable words for raw token {raw_token_index}")
                        # Reset last sent position to force update
                        self._last_sent_word_index = None
                        self._last_sent_line_index = None
                        self._last_sent_word_offset = None

                # Check for transcript toggle request
                if self.server.transcript_toggle_requested is not None:
                    enable: bool = self.server.transcript_toggle_requested
                    self.server.transcript_toggle_requested = None
                    if enable:
                        await self.start_transcript()
                    else:
                        await self.stop_transcript()

                self._master_tick()
                await self._meter_tick()

                # Process audio - only if audio and transcriber are initialized
                if self.audio and self.transcriber and self.tracker:
                    loop: asyncio.AbstractEventLoop = asyncio.get_event_loop()
                    audio_chunk: bytes | None = await loop.run_in_executor(
                        None, self.audio.get_chunk, 0.05
                    )
                    if audio_chunk:
                        if self.listener:
                            self.listener.feed(audio_chunk, self.audio.last_chunk_time)
                        self.server.spoken.feed(audio_chunk, self.audio.last_chunk_time)
                        if self.server.listeners:
                            self.server.hear(audio_chunk, self.audio.sample_rate)
                        self.server.note_speech(audio_chunk)
                        if self.server.meter_wanted():
                            self.server.note_level(audio_chunk)
                        if self.server.line_check.wants_audio:
                            # Kept for a few minutes, to cut each take's audio from
                            self.server.online.tape.add(
                                audio_chunk, self.audio.last_chunk_time, self.audio.sample_rate)
                        # Run blocking Vosk transcription in thread pool
                        if self.server.free.on:
                            # Freestyle: no script to follow, so the prompter's own recogniser rests
                            # (the processor is the cameras'); the second one gives the captions
                            if self.listener:
                                await self.server.free.caption(self.listener.words(self.server.free.mono))
                            result = None
                        elif self.follower is not None:
                            result = None       # followed by the second one: the first rests
                        else:
                            result = await loop.run_in_executor(
                                None, self.transcriber.process_audio, audio_chunk
                            )
                        if result and result.text:
                            # Save transcript if enabled
                            self.write_transcript(result.text, result.is_partial)

                            # Log what was heard against the current take
                            if not result.is_partial:
                                self.server.take_log.on_heard(result.text)

                            # Cache latest transcript for UI display
                            self._latest_transcript = result.text

                            # Submit transcription to tracker (non-blocking)
                            # Phase 3: This no longer blocks!
                            self.tracker.submit_transcription(
                                result.text,
                                is_partial=result.is_partial
                            )
                            self._last_submitted_audio_time = self.audio.last_chunk_time

                # Poll for tracking results (independent of audio processing)
                await self._follow_tick()
                if self.tracker and self.follower is None and not self.server.mover.steady:
                    tracking_result = self.tracker.get_latest_result(timeout=0)
                    if tracking_result:
                        position = tracking_result.position
                        word_offset = tracking_result.word_offset

                        # Only send update if position has actually changed
                        position_changed: bool = (
                            position.word_index != self._last_sent_word_index or
                            position.line_index != self._last_sent_line_index or
                            word_offset != self._last_sent_word_offset
                        )

                        # Send update only when position changes
                        if position_changed:
                            # Speech-to-screen delay: from when the audio arrived
                            # to now, smoothed. Only meaningful right after speech.
                            latency_ms: int | None = None
                            if self._last_submitted_audio_time:
                                lag = time.monotonic() - self._last_submitted_audio_time
                                if lag < 2.0:
                                    self._latency_ema = lag if self._latency_ema is None else (
                                        0.7 * self._latency_ema + 0.3 * lag)
                                    latency_ms = round(self._latency_ema * 1000)
                            # Send update to clients
                            await self.server.send_position(
                                word_index=position.word_index,
                                line_index=position.line_index,
                                word_offset=word_offset,
                                confidence=position.confidence,
                                is_backtrack=position.is_jump,
                                transcript=self._latest_transcript,
                                latency_ms=latency_ms,
                            )

                            # Update last sent position
                            self._last_sent_word_index = position.word_index
                            self._last_sent_line_index = position.line_index
                            self._last_sent_word_offset = word_offset

                # Takes are logged with or without the second recogniser
                if not self.server.free.on:
                    await self.server.line_check.tick(self.listener.words if self.listener else None)

                await self._rest()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - nothing in here may end the read
                await self._loop_failed(exc)

    async def _list_shoots(self) -> None:
        """
        Tell Studio where the sessions are, at each start and after each
        recording, in case its list has lost them: with none on it Studio
        shows no recordings at all, and can make no edit. A folder the
        person has since taken off its list stays off (suite.list_shoots).
        """
        if self.media_problem:                  # not where they are kept, only where they go meanwhile
            return
        lost = await asyncio.to_thread(suite.no_shoots)
        # The sessions, and the projects' own folders beside them (projectfolder.py)
        media = Path(self.server.media_dir)
        for folder in (os.path.abspath(f) for f in (media / "sessions", *reversed(projectfolder.places(media)))):
            config = load_config()
            told = (config.get("suite") or {}).get("shoots_listed") or []
            if not await asyncio.to_thread(suite.list_shoots, Path(folder), folder in told and not lost) or folder in told:
                continue
            config = load_config()              # afresh: a page may have saved a setting meanwhile
            config["suite"] = {**(config.get("suite") or {}), "shoots_listed": [*told, folder]}
            if not save_config(config):
                print("[SUITE] couldn't save that Studio knows where the sessions are")

    def _start_drive_sync(self) -> None:
        """Mirror the configured Google Drive folder into scripts_folder."""
        assert self.server is not None
        cfg = self.drive_sync_config
        if not cfg or not cfg.get("folder"):
            return
        if not self.scripts_folder:
            print("Drive sync off: set scripts_folder in .autocue.yaml")
            return
        try:
            client = PublicFolderClient(str(cfg["folder"]))
        except ValueError as e:
            print(f"Drive sync off: {e}")
            return
        full = float(cfg.get("full_interval", 60.0))
        self.drive_sync = DriveSync(
            client=client,
            dest=Path(self.scripts_folder),
            on_change=self.server.on_scripts_changed,
            interval=float(cfg.get("interval", 5.0)),
            full_interval=full,
            idle_interval=full,
            watch=self.server.drive_watch,
            busy=self.server.drive_busy,
            on_state=self.server.on_drive_state,
            keep=self.server.drive_in_use,
        )
        self.server.drive = self.drive_sync
        self.drive_sync.start()
        print(f"Drive sync: Google Drive -> {self.scripts_folder}")

    async def stop(self) -> None:
        """Stop the autocue application."""
        print("\nStopping Autocue...")
        self.running = False

        if self.drive_sync:
            await self.drive_sync.stop()

        if self.tracker:
            self.tracker.shutdown()

        if self.listener:
            self.listener.stop()

        if self.audio:
            self.audio.stop()

        self.presence.closed()
        if self.server:
            await self.server.stop()

        print("Autocue stopped.")


def main() -> None:
    """Main entry point."""
    # Configure logging - minimal console output
    logging.basicConfig(
        level=logging.WARNING,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S"
    )
    # Disable verbose tracker logging
    logging.getLogger("autocue.tracker").setLevel(logging.WARNING)

    # Load config first to use as defaults
    config: Config = load_config()

    parser: argparse.ArgumentParser = argparse.ArgumentParser(
        description="Autocue - Low-latency teleprompter with speech tracking"
    )

    # Transcription options
    transcription_config = config.get(
        "transcription", DEFAULT_CONFIG["transcription"])

    parser.add_argument(
        "--provider",
        default=transcription_config.get("provider", "vosk"),
        choices=["vosk", "sherpa"],
        help="Transcription provider (default: from config or 'vosk')"
    )

    parser.add_argument(
        "--model-id",
        default=transcription_config.get("model_id"),
        help="Model identifier (e.g., 'vosk-en-us-small', 'sherpa-zipformer-en-2023-06-26')"
    )

    parser.add_argument(
        "--model-path",
        default=transcription_config.get("model_path"),
        help="Path to custom model directory (optional)"
    )

    # Legacy options (deprecated)
    parser.add_argument(
        "--model", "-m",
        default=None,
        choices=["small", "medium", "large"],
        help="[DEPRECATED] Vosk model size (use --model-id instead)"
    )

    parser.add_argument(
        "--host",
        default=config.get("host", "127.0.0.1"),
        help="Web server host (default: from config or 127.0.0.1)"
    )

    parser.add_argument(
        "--port", "-p",
        type=int,
        default=config.get("port", 8000),
        help="Web server port (default: from config or 8000)"
    )

    parser.add_argument(
        "--device", "-d",
        type=int,
        default=config.get("audio_device"),
        help="Audio input device index"
    )

    parser.add_argument(
        "--channel", "-c",
        type=int,
        default=config.get("audio_channel"),
        help="Input channel to listen to, 1-based (e.g. 2 for a lav on input 2). "
             "Default: mix all channels"
    )

    parser.add_argument(
        "--takes-dir",
        default=config.get("takes_dir", "takes"),
        help="Folder for take logs (CSV), relative to where autocue is started "
             "(default: ./takes)"
    )

    parser.add_argument(
        "--tc-fps",
        type=int,
        default=config.get("tc_fps", 25),
        help="Frame rate for time-of-day timecode in take logs (default: 25)"
    )

    parser.add_argument(
        "--list-devices",
        action="store_true",
        help="List available audio input devices and exit"
    )

    parser.add_argument(
        "--list-models",
        action="store_true",
        help="List all available transcription models and exit"
    )

    parser.add_argument(
        "--download-model",
        action="store_true",
        help="Download the specified model and exit"
    )

    parser.add_argument(
        "--chunk-ms",
        type=int,
        default=config.get("chunk_ms", 100),
        help="Audio chunk size in milliseconds (default: from config or 100)"
    )

    parser.add_argument(
        "--save-config",
        action="store_true",
        help="Save current CLI options to config file and exit"
    )

    parser.add_argument(
        "--save-transcript",
        action="store_true",
        help="Save a transcript of all recognized speech to ./transcripts/"
    )

    parser.add_argument(
        "--debug-log",
        action="store_true",
        help="Enable debug logging to ./logs/"
    )

    shown = parser.add_mutually_exclusive_group()
    shown.add_argument(
        "--fullscreen",
        action="store_true",
        help="Open the prompter full screen on this computer (F11 goes back to a window)"
    )
    shown.add_argument(
        "--window",
        action="store_true",
        help="Open the prompter in a window on this computer"
    )
    parser.add_argument(
        "--display",
        type=int,
        default=None,
        metavar="N",
        help="Which screen it opens on: 1 is the main one (with --window or --fullscreen)"
    )

    args: argparse.Namespace = parser.parse_args()
    wants_window = args.window or args.fullscreen or args.display is not None

    # Handle special commands
    if args.list_devices:
        list_devices()
        return

    if args.list_models:
        models = get_all_available_models()
        print("\nAvailable transcription models:")
        print("-" * 80)
        current_provider = None
        for model in sorted(models, key=lambda m: (m.provider, m.name)):
            if model.provider != current_provider:
                current_provider = model.provider
                print(f"\n{model.provider.upper()} Models:")
            print(f"  {model.id}")
            print(f"    Name: {model.name}")
            print(f"    Size: {model.size_mb}MB")
            if model.description:
                print(f"    Description: {model.description}")
            print()
        return

    if args.download_model:
        # Determine model_id from args
        if args.model_id:
            model_id = args.model_id
        elif args.model:
            # Legacy model name - convert to model_id
            model_id = f"vosk-en-us-{args.model}"
        else:
            model_id = transcription_config.get("model_id", "vosk-en-us-small")

        print(f"Downloading model: {model_id}")
        download_model(model_id)
        return

    if args.save_config:
        # Save current CLI options to config
        # Build transcription config from CLI args
        if args.model_id:
            config["transcription"]["model_id"] = args.model_id
        elif args.model:
            # Legacy format - convert
            config["transcription"]["model_id"] = f"vosk-en-us-{args.model}"

        if args.provider:
            config["transcription"]["provider"] = args.provider

        if args.model_path:
            config["transcription"]["model_path"] = args.model_path

        config["host"] = args.host
        config["port"] = args.port
        config["audio_device"] = args.device
        config["audio_device_name"] = device_name(args.device)
        config["audio_channel"] = args.channel
        config["chunk_ms"] = args.chunk_ms

        # Clear legacy fields
        config["model"] = None
        config["model_path"] = None

        if save_config(config):
            print(f"Configuration saved to {get_config_path()}")
        return

    # Started again while it is open: that one comes to the front, and there is no second
    if wants_window and window.running(args.port):
        print(f"PiPrompter is already open, on port {args.port}")
        if not window.forward(True if args.fullscreen else False if args.window else None, wait=15.0 if window.has_one(args.port) else 0.0,
                              display=args.display):
            window.show(window.address(args.host, args.port), args.fullscreen, args.display)
        return

    # Enable debug logging if requested
    if args.debug_log:
        debug_log.enable()
        print("Debug logging enabled (logs will be saved to ./logs/)")

    # Build transcription config from CLI args and config file
    final_transcription_config: TranscriptionConfig = {
        "provider": args.provider,
        "model_id": args.model_id or transcription_config.get("model_id", "vosk-en-us-small"),
        "model_path": args.model_path,
    }

    # Handle legacy --model argument
    if args.model and not args.model_id:
        final_transcription_config["model_id"] = f"vosk-en-us-{args.model}"

    # Where recordings go: a chosen drive if it is there, the takes folder otherwise
    from . import storage
    media_dir, media_problem = storage.choose((config.get("media") or {}).get("folder"), args.takes_dir)
    if media_problem:
        print(f"[MEDIA] {media_problem}")
    elif media_dir != args.takes_dir:
        print(f"[MEDIA] Recordings are kept in {media_dir}")

    # Create and run the app
    camera_access.begin()
    app: AutocueApp = AutocueApp(
        transcription_config=final_transcription_config,
        host=args.host,
        port=args.port,
        audio_device=args.device,
        audio_channel=args.channel,
        audio_device_name=(config.get("audio_device_name")
                           if args.device == config.get("audio_device") else None),
        chunk_ms=args.chunk_ms,
        takes_dir=args.takes_dir,
        media_dir=media_dir,
        media_problem=media_problem,
        tc_fps=args.tc_fps,
        display_settings=get_display_settings(config),
        tracking_settings=get_tracking_settings(config),
        save_transcript=args.save_transcript,
        scripts_folder=config.get("scripts_folder"),
        drive_sync=config.get("drive_sync"),
        remote_access=config.get("remote_access"),
    )
    if wants_window:
        app.show = lambda: window.show(window.address(args.host, args.port), args.fullscreen, args.display)

    # Handle shutdown gracefully
    loop: asyncio.AbstractEventLoop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    shutdown_event: asyncio.Event = asyncio.Event()

    def shutdown(sig: int, frame: object) -> None:
        """Handle shutdown signals (SIGINT, SIGTERM) gracefully."""
        print("\nReceived shutdown signal...")
        # Set the running flag to false to stop the main loop
        app.running = False
        # Schedule setting the shutdown event on the loop
        loop.call_soon_threadsafe(shutdown_event.set)

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)

    try:
        loop.run_until_complete(app.start())
    except KeyboardInterrupt:
        app.running = False
    finally:
        # Ensure clean shutdown
        with contextlib.suppress(Exception):
            loop.run_until_complete(app.stop())
        # Cancel any remaining tasks
        pending: set[asyncio.Task[object]] = asyncio.all_tasks(loop)
        for task in pending:
            task.cancel()
        # Allow cancelled tasks to complete
        if pending:
            loop.run_until_complete(asyncio.gather(
                *pending, return_exceptions=True))
        loop.close()


if __name__ == "__main__":
    main()
