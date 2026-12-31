"""
Every setting of the prompter in one list, for an AI that somebody asks about them: what each is called on the screen, what it
does, how it stands and what it may be. A change goes through the very routes the screens use, so the same things are refused
at the same moments. Left out on purpose, and named in NOT_HERE: whatever holds a key or a sign-in, lets a device in, or can cut
the prompter off.
"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from aiohttp import web

from . import cleaning, ending, mover, suite
from .config import load_config

if TYPE_CHECKING:
    from .server import WebServer

NOT_HERE = ("The microphone, its level and its gain: set_microphone. Bluetooth devices, Wi-Fi, the drive recordings are kept on, the speech model, the "
            "cameras' Bluetooth pairing, accounts, keys, who may use the prompter, and restarting it: the person does those in Settings.")

Read = Callable[["WebServer"], Any]
Write = Callable[["WebServer", Any], Awaitable["web.Response | None"]]


@dataclass(frozen=True)
class Setting:
    id: str
    where: str              # the entry of Settings it is under
    name: str               # as the screen has it
    does: str
    read: Read
    write: Write
    may: Any = bool         # bool, a tuple (least, most), a dict {value: what it means}, str (words) or "colour"
    sends: bool = False     # changing it can have something leave this machine: an AI that has to ask, asks first
    there: Callable[[WebServer], bool] = lambda _s: True

    def told(self, server: WebServer) -> dict[str, Any]:
        may = {"kind": "on or off"} if self.may is bool else {"from": self.may[0], "to": self.may[1]} if isinstance(self.may, tuple) \
            else {"choices": [{"value": v, "means": says} if says else {"value": v} for v, says in self.may.items()]} if isinstance(self.may, dict) \
            else {"kind": "a colour, such as #ffffff"} if self.may == "colour" else {"kind": "words"}
        return {"id": self.id, "where": self.where, "name": self.name, "does": self.does, "value": self.read(server), **may,
                **({"can_send_things_out": True} if self.sends else {})}

    def fits(self, value: Any) -> Any:
        """The value as it is kept. Raises ValueError, in words, for one that it may not be."""
        number = isinstance(value, (int, float)) and not isinstance(value, bool)
        if self.may is bool:
            if isinstance(value, bool):
                return value
            raise ValueError(f"{self.name}: true or false")
        if isinstance(self.may, tuple):
            if number and self.may[0] <= value <= self.may[1]:
                return value
            raise ValueError(f"{self.name}: from {self.may[0]} to {self.may[1]}")
        if isinstance(self.may, dict):
            for v in self.may:
                if v == value and isinstance(v, bool) == isinstance(value, bool):
                    return v
            raise ValueError(f"{self.name}: one of " + ", ".join(json.dumps(v, ensure_ascii=False) for v in self.may))
        if self.may == "colour":
            if isinstance(value, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", value):
                return value.lower()
            raise ValueError(f"{self.name}: a colour such as #ffffff")
        if isinstance(value, str) and value.strip() and len(value) <= 2000:
            return value.strip()
        raise ValueError(f"{self.name}: some words")


def asked(data: dict[str, Any]) -> Any:
    """What a route's own function is given, in place of a request from a page."""
    async def body() -> dict[str, Any]:
        return data
    return SimpleNamespace(json=body, headers={}, query={})


def _post(route: str, key: str) -> Write:
    async def write(server: WebServer, value: Any) -> web.Response:
        return await getattr(server, route)(asked({key: value}))        # type: ignore[no-any-return]
    return write


async def _names(server: WebServer, value: Any) -> web.Response:
    return await server._handle_online_save(asked({"names": [] if value.lower() == "none" else value}))


async def _accurate_here(server: WebServer, value: Any) -> web.Response:
    if not value:
        return web.json_response({"error": "It can't be taken off from here. It isn't used while the online transcript is on"}, status=409)
    return await server._handle_accurate_here(asked({}))


def _look(key: str) -> tuple[Read, Write]:
    async def write(server: WebServer, value: Any) -> web.Response:
        await server._on_settings_message(None, {"settings": {key: value}})  # type: ignore[arg-type]
        return await server._handle_save_config(asked({}))
    return (lambda s: s.settings.get(key)), write


class _Answer:
    """In place of the screen that a message came from: keeps what it would have been told."""

    def __init__(self) -> None:
        self.said: dict[str, Any] = {}

    async def send_json(self, said: dict[str, Any]) -> None:
        self.said = said


def _tracking(key: str, kept: str, standard: Any) -> tuple[Read, Write]:
    async def write(server: WebServer, value: Any) -> web.Response | None:
        screen = _Answer()
        await server._on_update_tracking_settings_message(screen, {key: value})  # type: ignore[arg-type]
        return web.json_response({"error": screen.said.get("error")}, status=500) if screen.said.get("success") is False else None
    return (lambda _s: load_config()["tracking"].get(kept, standard)), write


async def _moves(server: WebServer, value: Any) -> None:
    await server._on_mover_message(None, {"how": value, "wpm": None})  # type: ignore[arg-type]


async def _speed(server: WebServer, value: Any) -> None:
    await server._on_mover_message(None, {"how": "", "wpm": value})  # type: ignore[arg-type]


async def _voice_control(server: WebServer, value: Any) -> web.Response | None:
    return None if await server.spoken.switch(value) else web.json_response({"error": "Couldn't save the settings"}, status=500)


async def _profile(server: WebServer, value: Any) -> web.Response:
    return await server._handle_profiles_do(asked({"action": "use", "name": value}))


async def _emails(server: WebServer, value: Any) -> web.Response:
    return await server._handle_delivery_save(asked({"emails": [] if value.lower() == "nobody" else [e.strip() for e in value.split(",") if e.strip()]}))


async def _review(server: WebServer, value: Any) -> web.Response:
    return await server._handle_multicam_save(asked({"review_pictures": value}))


def _syncs(key: str) -> tuple[Read, Write]:
    async def write(server: WebServer, value: Any) -> web.Response:
        return await server._handle_footage_save(asked({"anysync": {key: value}}))
    return (lambda s: s.syncing.settings[key]), write


FONTS = {'"Merriweather", Georgia, serif': "Merriweather", '"Crimson Pro", Georgia, serif': "Crimson Pro", '"Playfair Display", Georgia, serif': "Playfair Display",
         "Georgia, serif": "Georgia", "system-ui, sans-serif": "The computer's own"}


def _lines(id_: str, where: str, name: str, does: str, key: str, may: Any = bool, standard: Any = False, sends: bool = False) -> Setting:
    return Setting(id_, where, name, does, lambda s: s.line_check.settings.get(key, standard), _post("_handle_line_check_save", key), may, sends)


def _clean(id_: str, name: str, does: str, key: str, may: Any = None, sends: bool = False) -> Setting:
    choices = may or (bool if key in cleaning.SWITCHES else dict.fromkeys(cleaning.CHOICES[key], ""))
    return Setting(id_, "Sound", name, does, lambda s: s.cleaning.settings.get(key), _post("_handle_cleaning_save", key), choices, sends)


def _delivery(id_: str, name: str, does: str, key: str, may: Any = bool, sends: bool = False) -> Setting:
    return Setting(id_, "After filming", name, does, lambda s: s.delivery.settings.get(key), _post("_handle_delivery_save", key), may, sends)


def _footage(id_: str, name: str, does: str, key: str) -> Setting:
    return Setting(id_, "After filming", name, does, lambda s: bool(s.footage.settings.get(key)), _post("_handle_footage_save", key))


def _handover(id_: str, name: str, does: str, key: str) -> Setting:
    return Setting(id_, "After filming", name, does, lambda s: s.handover_settings[key], _post("_handle_handover_save", key))


def _battery(id_: str, name: str, does: str, key: str, may: Any) -> Setting:
    return Setting(id_, "This machine", name, does, lambda s: s.battery.settings.get(key), _post("_handle_battery_save", key), may, there=lambda _s: not suite.on_computer())


SETTINGS: list[Setting] = [
    Setting("text_size", "Prompter", "Font size", "How large the script is.", *_look("fontSize"), (24, 120)),
    Setting("line_spacing", "Prompter", "Line spacing", "The room between lines.", *_look("lineHeight"), (1, 3)),
    Setting("side_margin", "Prompter", "Side margin", "Clear space each side of the script, in per cent.", *_look("sideMargin"), (0, 30)),
    Setting("font", "Prompter", "Font", "The letters of the script.", *_look("fontFamily"), FONTS),
    Setting("eye_line", "Prompter", "Eye-line", "How far down the screen the line being read is, in per cent.", *_look("eyeLine"), (10, 80)),
    Setting("eye_line_marker", "Prompter", "Show eye-line marker", "A mark beside the line being read.", *_look("showEyeLine")),
    Setting("lines_above", "Prompter", "Lines above", "How many lines that were read stay on the screen.", *_look("pastLines"), (0, 5)),
    Setting("lines_below", "Prompter", "Lines below", "How many lines still to come are shown.", *_look("futureLines"), (3, 20)),
    Setting("mirror", "Prompter", "Mirror left/right", "For reading through a glass.", *_look("mirrorHorizontal")),
    Setting("upside_down", "Prompter", "Flip upside down", "Turns the picture top to bottom.", *_look("mirrorVertical")),
    Setting("mirror_menus", "Prompter", "Mirror menus too", "To use the menus through the glass.", *_look("mirrorMenus")),
    Setting("text_colour", "Prompter", "Text colour", "The script's colour.", *_look("textColor"), "colour"),
    Setting("word_colour", "Prompter", "Current word", "The colour of the word being said.", *_look("highlightColor"), "colour"),
    Setting("read_colour", "Prompter", "Words already read", "The colour of what was read.", *_look("dimColor"), "colour"),
    Setting("background_colour", "Prompter", "Background", "The colour behind the script.", *_look("backgroundColor"), "colour"),
    Setting("moves", "Prompter", "What moves the script", "Your voice, or a steady speed as on a regular teleprompter.", lambda s: "steady" if s.mover.steady else "voice", _moves,
            {"voice": "it follows the reader", "steady": "it scrolls at one speed"}),
    Setting("words_a_minute", "Prompter", "Steady speed", "Words a minute, when the script moves at a steady speed.", lambda s: s.mover.speed, _speed, (mover.SLOWEST, mover.FASTEST)),
    Setting("follow", "Prompter", "How it follows", "How the script keeps up with the voice.", *_tracking("follow", "follow", "smooth"),
            {"smooth": "smoothly, at the reader's pace", "classic": "word by word, the old way"}),
    Setting("scroll_corrects", "Prompter", "Scroll corrects itself", "How quickly the smooth scroll catches up when the reader speeds up or slows down.",
            *_tracking("scrollFeel", "scroll_feel", "normal"), {"slower": "", "normal": "", "quicker": ""}),
    Setting("script_words_only", "Prompter", "Script words only", "Listen only for the script's own words. Only when following word by word.", *_tracking("restrictVocabulary", "restrict_vocabulary", True)),
    Setting("skip_headings", "Prompter", "Skip headings", "Headings aren't read aloud, so the script passes them by.", *_tracking("skipHeaders", "skip_headers", False)),
    Setting("voice_control", "Prompter", "Listen for “Hey Studio”", "Commands spoken to the prompter. The microphone stays open between reads while it is on.", lambda s: s.spoken.on, _voice_control),
    _lines("what_was_said", "Prompter", "Note what was said on each read", "What was said: a second recogniser writes down roughly what was said on each read, ad-libs included. Without the internet, and it makes mistakes.", "enabled"),
    _lines("keep_sound", "Prompter", "Keep the sound of each read", "So that a read can be played back.", "keep_audio", standard=True),
    _lines("stop_after_quiet", "Prompter", "At the end, stop after quiet for",
           "Seconds with nothing said, once the script's last word was reached, before the recording stops. Talking on, in any words, keeps it going.",
           "end_quiet", {n: f"{n} seconds" for n in ending.CHOICES}, ending.QUIET),
    _lines("cut_silences", "Prompter", "Cut short a silence in a read", "A silence longer than this many seconds is cut down in the edit. 0 is never.", "shorten_pauses", (0, 10), 0),

    Setting("records", "Cameras and lights", "Record", "What is made: the cameras and the sound, or the sound only.", lambda s: s.mode, _post("_handle_mode_save", "mode"),
            {"video": "cameras and sound", "audio": "sound only"}),
    Setting("cameras_roll", "Cameras and lights", "Roll cameras when the prompter starts", "Which cameras start and stop with the read.", lambda s: s.recorder_settings.get("backend") or "off",
            _post("_handle_recorder_save", "backend"), {"off": "none", "multicam": "every camera in Multicam", "sony_ble": "a Sony over Bluetooth", "usb": "the prompter records a camera's feed", "both": "a Sony and a USB camera"}),
    Setting("camera_picture_in_review", "Cameras and lights", "Camera picture in the prompter's review", "Shows the cameras' pictures while a recording is looked through.", lambda s: s.review_pictures, _review),

    _lines("bit_depth", "Sound", "Bit depth", "Of the recording. From the next start.", "audio_bits", {32: "32-bit float, best", 24: "24-bit", 16: "16-bit"}, 32),
    _lines("sample_rate", "Sound", "Sample rate", "Asked of the microphone the next time it is opened. 0 is automatic.", "audio_rate", {0: "automatic", 44100: "", 48000: "", 88200: "", 96000: ""}, 0),
    Setting("speaker_volume", "Sound", "Volume", "How loud the prompter plays sound, in per cent.", lambda s: s.monitor.volume, _post("_handle_sound_save", "volume"), (10, 400)),
    Setting("sound_profile", "Sound", "Profile", "A place's own cleaning settings and room tone, by its name.", lambda s: s.profiles.current, _profile, str),
    _clean("cleaning", "Processing", "When the clean copy of a recording's sound is made.", "processing", {"auto": "after each recording", "manual": "only when Clean is pressed", "off": "never: raw only"}),
    _clean("cleaning_preset", "Preset", "Sets all of the cleaning at once.", "preset", {"voiceover": "", "podcast": "", "tidy": "", "post": "nothing done to the sound", "custom": "the person's own mix"}),
    Setting("noise", "Sound", "Noise", "How much noise is taken out, with the gaps between words.", lambda s: cleaning.noise_level(s.cleaning.settings), _post("_handle_cleaning_save", "noise_level"),
            {k: v for k, v in cleaning.NOISE_SAYS.items() if k in cleaning.NOISE_LEVELS}),
    _clean("breaths", "Breaths", "What becomes of breaths.", "breaths", {"leave": "", "reduce": "turned down", "replace": "with the room's own quiet"}),
    _clean("loudness", "Loudness", "The clean copy's loudness, in LUFS. 0 leaves it as it is.", "loudness"),
    _clean("noise_engine", "What takes the noise out", "Under More settings.", "engine"),
    _clean("rumble", "Rumble", "Low sound below this many Hz is taken out. 0 is off.", "rumble"),
    _clean("hum", "Hum", "Steady tones, such as from a computer.", "tones"),
    _clean("clicks", "Mouth clicks", "How hard they are taken out.", "clicks"),
    _clean("plosives", "Pops", "Softens the thump of a P or a B.", "plosives"),
    _clean("harsh_s", "Harsh S sounds", "How far they are softened.", "deess"),
    _clean("tone", "Tone", "The colour of the voice.", "eq"),
    _clean("even_level", "Even out the level", "How firmly.", "level"),
    _clean("gaps", "Gaps between words", "Turned down by this many decibels. 0 is off.", "gaps"),
    _clean("check_after_recording", "Check after each recording", "Shows a card about the sound when a recording ends.", "check"),
    _clean("better_sound_online", "Enhanced clean online", "Sends the sound to Auphonic, when Enhance is pressed. It uses the person's credit there.", "enhance", sends=True),

    Setting("after_filming", "After filming", "When the clips are in", "Whether copying, the edit and the upload go by themselves.", lambda s: s._after()["after"], _post("_handle_footage_save", "after"),
            {"auto": "all of it by itself, the upload too", "manual": "each when it is pressed"}, sends=True),
    Setting("sync_too", "After filming", "Sync with AnySync too", "After the edit, every camera and recorder is lined up.", *_syncs("on")),
    Setting("cut_between_cameras", "After filming", "Let AnySync cut between the cameras", "It changes camera in the pauses.", *_syncs("cut")),
    _footage("copy_from_card", "Copy from a card", "Footage is copied from a camera or card that is plugged in.", "card"),
    _footage("copy_proxies", "Bring the camera's proxy files too", "Small copies the camera made.", "proxies"),
    _footage("copy_other_clips", "Copy clips filmed without the prompter too", "As a shoot of their own.", "loose"),
    _footage("camera_wifi", "Take clips over Wi-Fi", "A Sony camera sends its clips to the prompter (FTP).", "ftp"),
    _delivery("sound_versions", "Versions of the sound to send", "What goes in the edit, from the next one made.", "versions", {"all": "raw, clean and enhanced", "processed": "clean and enhanced", "raw": "raw"}),
    _delivery("send_to", "Send finished sessions to", "Where a finished recording goes.", "destination", {"none": "nowhere", "drive": "Google Drive"}, sends=True),
    _delivery("drive_folder", "Folder in the Drive", "What the folder there is called.", "folder", str),
    _delivery("folder_for_each_script", "A folder for each script", "With its sessions inside.", "by_script"),
    _delivery("send_clips", "Send the camera's full clips", "Premiere needs these.", "clips"),
    _delivery("send_proxies", "Send the camera's proxy files", "Small copies, there sooner.", "proxies"),
    Setting("share_with", "After filming", "Share each folder with", "Emails, with commas between them, or the word nobody. Google writes to each of them.",
            lambda s: ", ".join(s.delivery.settings.get("emails") or []) or "nobody", _emails, str, sends=True),
    _delivery("they_may", "They may", "What the people it is shared with can do.", "role", {"reader": "view", "writer": "edit"}, sends=True),
    _delivery("upload_limit", "Upload speed limit", "Megabytes a second. 0 is none.", "limit", (0, 1000)),
    _handover("fetched_by_computer", "Let a computer fetch finished sessions", "One on this network, with Autocue Edit.", "on"),
    _handover("fetch_clips", "Fetch the camera's clips", "Along with the edit.", "clips"),
    _handover("fetch_proxies", "Fetch the camera's proxy files", "Along with the edit.", "proxies"),

    Setting("online_transcripts", "Accounts and AI", "Accurate transcript online", "Sends the sound of each read to AssemblyAI. It needs the person's key.", lambda s: s.online.settings["enabled"],
            _post("_handle_online_save", "enabled"), sends=True),
    Setting("transcripts_where", "Accounts and AI", "Where the audio is processed", "By AssemblyAI.", lambda s: s.online.settings["region"], _post("_handle_online_save", "region"), {"us": "United States", "eu": "European Union"}),
    Setting("names_to_spell", "Accounts and AI", "Names and words to spell right", "Yours, with commas between them, or the word none: every transcript spells them this way. The whole list is replaced.",
            lambda s: ", ".join(s.online.settings["names"]) or "none", _names, str),
    Setting("accurate_here", "Accounts and AI", "Accurate words on this computer", "Downloads an engine (460 MB) that makes out recordings with no script here, with nothing sent anywhere. Once there it stays.",
            lambda s: s.local_words.ready or s.local_words.getting, _accurate_here, there=lambda s: s.local_words.possible),
    _lines("tidy_by_itself", "Accounts and AI", "Tidy each line by itself", "Claude cuts repeated starts as the accurate words arrive. It needs the person's key, and sends the words.", "auto_tidy", sends=True),

    _battery("battery_from", "Read the battery from", "Where its level comes from.", "source", {"vlock_ble": "the V-lock battery, over Bluetooth", "ina219": "the wired monitor", "off": "nowhere"}),
    _battery("battery_every", "Check the battery every", "Seconds.", "interval_s", (15, 3600)),
    _battery("battery_low", "Battery low at", "Per cent.", "low_percent", (1, 99)),
    _battery("battery_critical", "Battery critical at", "Per cent.", "critical_percent", (0, 98)),
]


def listed(server: WebServer) -> list[dict[str, Any]]:
    return [x.told(server) for x in SETTINGS if x.there(server)]


async def change(server: WebServer, id_: str, value: Any) -> dict[str, Any]:
    """Changes one, and says how it stands afterwards. Raises ValueError, in words, if it can't be."""
    setting = next((x for x in SETTINGS if x.id == id_ and x.there(server)), None)
    if setting is None:
        raise ValueError("There's no setting with that id")
    was, value = setting.read(server), setting.fits(value)
    said = await setting.write(server, value)
    if said is not None and said.status >= 400:
        try:
            why = json.loads(said.text or "{}")
        except ValueError:
            why = {}
        raise ValueError(str(why.get("error") or why.get("message") or "It couldn't be changed"))
    now = setting.told(server)
    if now["value"] != value and now["value"] == was:
        raise ValueError(f"{setting.name} stayed as it was")
    return {**now, "was": was}
