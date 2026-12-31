# Copyright © 2025 Ed Nutting
# SPDX-License-Identifier: MIT
# See LICENSE file for details

"""
Configuration management for Autocue.
Handles loading and saving settings from a YAML config file.
"""

import contextlib
import copy
from pathlib import Path
from typing import Any, TypedDict

import yaml

from .safefile import PART, write_safely

CONFIG_FILENAME: str = ".autocue.yaml"


class DisplaySettings(TypedDict):
    """Type definition for display configuration settings."""
    fontSize: int
    fontFamily: str
    lineHeight: float
    pastLines: int
    futureLines: int
    theme: str
    highlightColor: str
    textColor: str
    dimColor: str
    backgroundColor: str
    skipHeaders: bool
    # Prompter glass settings
    mirrorHorizontal: bool
    mirrorVertical: bool
    # Mirror the menus too, to use them through the glass with a controller
    mirrorMenus: bool
    eyeLine: int  # Reading line position, percent of screen height from top
    # Clear space each side of the text, percent of the picture's width. The
    # picture is wider than the glass, so some of each side is never seen.
    sideMargin: int
    showEyeLine: bool


class TrackingSettings(TypedDict):
    """Type definition for tracking configuration settings."""
    window_size: int
    # Listen only for the script's words (faster, more accurate tracking)
    restrict_vocabulary: bool
    match_threshold: float
    backtrack_threshold: int
    max_jump_distance: int
    skip_headers: bool
    follow: str         # "smooth" (finds the place anywhere, scrolls at the reader's pace) or "classic" (word by word, the old way)
    scroll_feel: str    # how quickly the smooth way corrects itself: "slower", "normal" or "quicker"
    mover: str          # what moves the script: "voice", or "steady" (a regular teleprompter)
    steady_wpm: int | None      # its speed, words a minute (None: the reader's own pace once known)
    learned_wpm: int | None


class TranscriptionConfig(TypedDict):
    """Type definition for transcription configuration settings."""
    provider: str  # "vosk" or "sherpa"
    model_id: str  # Model identifier (e.g., "vosk-en-us-small")
    model_path: str | None  # Optional custom path


class DriveSyncConfig(TypedDict):
    """Mirror a Google Drive folder, shared by link, into scripts_folder."""
    # Share link of the folder ("Anyone with the link: Viewer"). None = off.
    folder: str | None
    # Seconds between checks of the script on screen
    interval: float
    # Seconds between checks of the whole folder (and of everything when idle)
    full_interval: float


class Config(TypedDict):
    """Type definition for the complete configuration."""
    # Which look the file was saved under (see purple_to_midnight)
    look: int
    # Transcription settings (new)
    transcription: TranscriptionConfig
    # Legacy settings (deprecated but kept for backward compatibility)
    model: str | None
    model_path: str | None
    # Server settings
    host: str
    port: int
    audio_device: int | None
    # Input channel to listen to (1-based). None = mix all channels to mono.
    audio_channel: int | None
    chunk_ms: int
    # What the suite's other apps have been told: `shoots_listed`, the session folders Studio's list has had
    suite: dict[str, Any]
    # Take logging
    takes_dir: str
    tc_fps: int
    # video: the cameras roll with the read; audio: sound only
    mode: str
    # Scripts folder (optional)
    scripts_folder: str | None
    # Google Drive sync into scripts_folder (optional)
    drive_sync: DriveSyncConfig
    # PIN-protected entrance for Tailscale Funnel (optional)
    remote_access: dict[str, Any]
    # Takes: whether to note what was said on each one (see linecheck.py)
    line_check: dict[str, Any]
    # Online transcript of each take (see online.py)
    online: dict[str, Any]
    # PiSugar UPS: battery warnings and shutdown (see ups.py)
    ups: dict[str, Any]
    # The V-lock battery the box runs from (see battery.py)
    battery: dict[str, Any]
    # "Hey Studio" (see spoken.py)
    voice_control: dict[str, Any]
    # UI settings
    display: DisplaySettings
    tracking: TrackingSettings


# What is being made: video (the cameras roll with the read) or audio (sound only)
MODES = ("video", "audio")


def mode_of(value: object) -> str:
    """A saved mode as one of MODES. Audio mode was saved as "voiceover" for a day; anything else is video."""
    if value == "voiceover":
        return "audio"
    return value if value in MODES else "video"

# Default configuration values
DEFAULT_CONFIG: Config = {
    # In every file saved since Midnight became the look (see purple_to_midnight)
    "look": 2,

    # Transcription settings (new)
    "transcription": {
        "provider": "vosk",
        "model_id": "vosk-en-us-small",
        "model_path": None,
    },

    # Legacy settings (deprecated but kept for backward compatibility)
    "model": None,
    "model_path": None,

    # Server settings
    "host": "127.0.0.1",
    "port": 8000,
    "audio_device": None,
    "audio_channel": None,
    "chunk_ms": 100,
    "suite": {"shoots_listed": []},
    "takes_dir": "takes",
    "tc_fps": 25,
    # video: the cameras roll with the read; audio: sound only, no cameras
    "mode": "video",
    # Where recordings, their sound and footage are kept: None is takes_dir;
    # a folder on a plugged-in drive otherwise (chosen in the remote)
    "media": {"folder": None},
    # Footage from a camera (USB, Mass Storage) or its card plugged into the Pi
    # Where a finished recording is sent (Google Drive, by rclone), and how it is filed there
    "delivery": {"destination": "none", "folder": "Autocue", "by_script": True, "auto": True, "clips": True,
                 "proxies": True, "limit": 0.0, "emails": [], "role": "reader"},
    "footage": {"ftp": False, "card": True, "auto": True, "proxies": True, "edit": True},
    # Sound cleaning: whatever is not given here is as cleaning.DEFAULTS has it
    "cleaning": {},
    # Where the prompter's sound goes (an output's id, "" for the Pi's own choice) and the monitor's volume
    "sound": {"out": "", "volume": 100},
    # Finished recordings fetched by a computer on the same network (Autocue Edit): on or off,
    # the one computer they go to ("" for any that asks), and what goes
    # Whether other devices on the network may reach it at all. Off: this computer alone, whatever the PIN switch says.
    # A new Windows or Mac copy starts with it off (packaging/start.py), until somebody at the computer lets them in.
    "network": {"others": True},
    "device_access": {"on": True},      # off: the PiPrompter alone lets anyone in. The switch for the whole suite is security.json (camera_access.py)
    "handover": {"on": True, "to": "", "clips": True, "proxies": True},

    # Scripts folder (optional - set to a folder path to show extra scripts in UI)
    "scripts_folder": None,

    # Google Drive sync (needs scripts_folder and a folder shared by link)
    "drive_sync": {
        "folder": None,
        "interval": 5.0,
        "full_interval": 60.0,
    },

    # PIN-protected second port for use over the internet through
    # Tailscale Funnel. port None = off.
    "remote_access": {
        "port": None,
        "pin": None,
    },

    # Takes log themselves (see linecheck.py). enabled = a second recogniser
    # also notes roughly what was said on each take, ad-libs included.
    "line_check": {
        "enabled": False,
        "keep_audio": True,     # keep each take's sound, to play back in the remote
        "auto_tidy": False,     # Claude tidies each line as its accurate words arrive (needs a key)
        "shorten_pauses": 0,    # seconds: longer silences inside a line are cut short in the edit (0: never). Was trim_pauses, on unasked
        "end_quiet": 7,         # seconds with nothing said, after the script's last word, before the recording stops
        "audio_bits": 32,       # each run's whole recording: 32 (float), 24 or 16 bits
        "gain_db": 0.0,          # the mic turned up or down, in decibels
        "audio_rate": 0,         # the sample rate asked of the mic (0: its own)
        "audio_mb": 32000,       # most disk for it; the oldest sessions' sound goes first
    },

    # Online transcript (optional, see online.py): each take's audio goes to
    # AssemblyAI for an accurate transcript. The API key is kept in
    # ~/.autocue-speech-key, never in this file. region: us or eu.
    "online": {
        "enabled": False,
        "region": "us",
        "names": [],        # spelt just so in every transcript, online or not
    },

    # Cameras rolled when prompting starts and cut when it stops (see
    # recorder.py). backend: off; sony_ble for Sony cameras over
    # Bluetooth (any number, paired from the remote's Settings), which
    # record to their own cards; usb for a camera plugged into the Pi as
    # a webcam, whose picture the Pi records itself (megabits: how much
    # it keeps a second); or both. press: "pair" (record pressed and released) or
    # "single".
    "recorder": {
        "backend": "off",
        "cameras": [],
        "press": "pair",
        # sound: the camera's own, over USB. delay: seconds the camera takes
        # to send a picture, taken off each clip's stamp (see recorder.py)
        "usb": {"megabits": 12, "sound": False, "delay": 0.0},
    },

    # "Hey Studio, fresh take" (see spoken.py). On, the microphone stays open between reads
    "voice_control": {"on": False},

    # PiSugar UPS under the Pi (see ups.py). On battery: warn the screens at
    # these levels, and shut down cleanly at shutdown_at (0 = never).
    "ups": {
        "warn_at": [20, 10],
        "shutdown_at": 5,
        "usual_per_hour": 0,    # learned: percent an hour on battery
    },

    # The V-lock battery the box runs from (see battery.py): read over
    # Bluetooth for now; ina219 (a wired monitor) later; or off
    "battery": {
        "source": "vlock_ble",
        "address": "",
        "interval_s": 60,
        "low_percent": 20,
        "critical_percent": 10,
        "usual_w": 0,           # learned: the watts the box draws
    },

    # UI display settings
    "display": {
        "fontSize": 48,
        "fontFamily": "Georgia, serif",
        "lineHeight": 1.6,
        "pastLines": 1,
        "futureLines": 8,
        "theme": "midnight",        # and its four colours for the script (THEMES in index.html)
        "highlightColor": "#D58CFF",
        "textColor": "#F6EEFF",
        "dimColor": "#6F5A94",
        "backgroundColor": "#150A26",
        "skipHeaders": False,
        "mirrorHorizontal": False,
        "mirrorVertical": False,
        "mirrorMenus": False,
        "eyeLine": 35,
        "sideMargin": 10,
        "showEyeLine": True,
    },

    # Tracking thresholds
    "tracking": {
        "window_size": 8,
        "restrict_vocabulary": True,
        "match_threshold": 65.0,
        "backtrack_threshold": 3,
        # Max words to jump (prevents jumping to similar text far away)
        "max_jump_distance": 50,
        # Skip headers during tracking (headers still displayed but not tracked)
        "skip_headers": False,
        "follow": "smooth",
        "scroll_feel": "normal",
        "mover": "voice",
        "steady_wpm": None,
        "learned_wpm": None,
    },
}


def get_config_path() -> Path:
    """Get the path to the config file in the current working directory."""
    return Path.cwd() / CONFIG_FILENAME


def _deep_merge(base, override):
    """
    Deep merge two dictionaries, with override taking precedence.
    Returns a new dictionary without modifying the originals.

    Args:
        base: Base dictionary to merge from.
        override: Dictionary with values that take precedence over base.

    Returns:
        New dictionary with merged values.
    """
    result = base.copy()
    for key, value in override.items():
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def migrate_config(config: dict[str, Any]) -> dict[str, Any]:
    """
    Migrate old configuration format to new format.

    Automatically converts old 'model' and 'model_path' fields to new
    'transcription' structure.

    Args:
        config: Configuration dictionary (may be in old or new format)

    Returns:
        Migrated configuration dictionary
    """
    # Check if already using new format
    if "transcription" in config:
        return config

    # Check if old format exists
    if "model" in config or "model_path" in config:
        old_model = config.get("model", "small")
        old_path = config.get("model_path")

        if old_path:
            # Custom path provided
            config["transcription"] = {
                "provider": "vosk",
                "model_id": "custom",
                "model_path": old_path,
            }
        elif old_model:
            # Model name provided - convert to new model_id format
            config["transcription"] = {
                "provider": "vosk",
                "model_id": f"vosk-en-us-{old_model}",
                "model_path": None,
            }
        else:
            # Use default
            config["transcription"] = DEFAULT_CONFIG["transcription"].copy()

        # Clear old fields (but keep them for backward compat in config dict)
        config["model"] = None
        config["model_path"] = None

        print(
            f"Note: Migrated old config format to new transcription format "
            f"(provider={config['transcription']['provider']}, "
            f"model_id={config['transcription']['model_id']})"
        )

    return config


def purple_to_midnight(file_config: dict[str, Any]) -> dict[str, Any]:
    """
    Settings saved while purple was what the prompter came as get Midnight, the look that replaced it.

    Once only: a file saved since then has "look" in it, so purple chosen afterwards stays. The
    script's own colours are not touched.
    """
    display = file_config.get("display")
    if "look" in file_config or not isinstance(display, dict) or display.get("theme") != "purple":
        return file_config
    return {**file_config, "display": {**display, "theme": "midnight"}}


_PARTS_CLEARED: set[Path] = set()


def load_config(config_path: Path | None = None) -> Config:
    """
    Load configuration from file, merged with defaults.

    Automatically migrates old configuration format to new format.

    Args:
        config_path: Optional path to config file. If None, uses default location.

    Returns:
        Configuration dictionary with all values (defaults + overrides from file).
    """
    if config_path is None:
        config_path = get_config_path()

    # Start with defaults
    config: dict[str, Any] = copy.deepcopy(DEFAULT_CONFIG)      # type: ignore[arg-type]    # a copy all the way down: callers change it

    # A save cut off by the power leaves "<name>.part": the settings file
    # itself is whole. Looked for once, the first time a file is read, so
    # it never takes one away from under a save that is being made.
    if config_path not in _PARTS_CLEARED:
        _PARTS_CLEARED.add(config_path)
        with contextlib.suppress(OSError):
            config_path.with_name(config_path.name + PART).unlink(missing_ok=True)

    # Load from file if it exists
    if config_path.exists():
        try:
            with open(config_path, encoding='utf-8') as f:
                file_config: dict[str, Any] | None = yaml.safe_load(f)
                if file_config:
                    config = _deep_merge(config, purple_to_midnight(file_config))
        except (OSError, yaml.YAMLError) as e:
            print(f"Warning: Could not load config from {config_path}: {e}")

    # Migrate old config format if necessary
    config = migrate_config(config)

    return config  # type: ignore[return-value]


def save_config(config: Config, config_path: Path | None = None) -> bool:
    """
    Save configuration to file.

    Args:
        config: Configuration dictionary to save.
        config_path: Optional path to config file. If None, uses default location.

    Returns:
        True if save was successful, False otherwise.
    """
    if config_path is None:
        config_path = get_config_path()

    try:
        # Never opened to write: a power cut then would leave it empty (see safefile)
        # For its owner alone: the internet entrance's PIN is in it
        write_safely(config_path, yaml.dump(config, default_flow_style=False, sort_keys=False), private=True)
        return True
    except (OSError, yaml.YAMLError) as e:
        print(f"Error saving config to {config_path}: {e}")
        return False


def get_display_settings(config: Config) -> DisplaySettings:
    """
    Extract display settings from config in the format expected by WebServer.

    Args:
        config: Configuration dictionary.

    Returns:
        Display settings dictionary.
    """
    return config.get("display", DEFAULT_CONFIG["display"]).copy()  # type: ignore[return-value]


def get_tracking_settings(config: Config) -> TrackingSettings:
    """
    Extract tracking settings from config.

    Args:
        config: Configuration dictionary.

    Returns:
        Tracking settings dictionary.
    """
    return config.get("tracking", DEFAULT_CONFIG["tracking"]).copy()  # type: ignore[return-value]


def get_transcription_settings(config: Config) -> TranscriptionConfig:
    """
    Extract transcription settings from config.

    Args:
        config: Configuration dictionary.

    Returns:
        Transcription settings dictionary.
    """
    return config.get("transcription",
                      DEFAULT_CONFIG["transcription"]
                      ).copy()  # type: ignore[return-value]


def update_config_display(config: Config, display_settings: DisplaySettings) -> Config:
    """
    Update the display section of the config with new settings.
    Returns a new config dict.

    Args:
        config: Current configuration.
        display_settings: New display settings to merge in.

    Returns:
        New configuration with updated display settings.
    """
    new_config: dict[str, Any] = _deep_merge({}, config)
    new_config["display"] = _deep_merge(
        new_config.get("display", {}),
        display_settings
    )
    return new_config  # type: ignore[return-value]
