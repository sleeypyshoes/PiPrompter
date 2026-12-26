"""
The installed PiPrompter (Windows and Mac): what its program runs. PyInstaller makes the program from this (piprompter.spec).

Started by a person, or by the GORILLAGEAR Studio hub, not from a command line, so it sees to what the command line did:
a folder of its own for settings, scripts and recordings (PiPrompter, in the person's own folder), its speech model and
tools, a free port, one copy at a time, and a file for what it prints. Everything else is autocue.main, as on the Pi.

Only Python's own modules are imported at the top: what is set here has to be set before autocue is.
"""

from __future__ import annotations

import contextlib
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

NAME = "PiPrompter"
MUTEX = "PiPrompterRunning"         # the installer looks for it (piprompter.iss)
LOG_MOST = 5_000_000                # bytes, before a new log is begun
PORTS = range(8000, 8010)
_mutex = None


def home() -> Path:
    """Where its settings, scripts and recordings are. Not in Documents: OneDrive may be copying that, and footage is big."""
    return Path(os.environ.get("PIPROMPTER_HOME") or Path.home() / NAME)


def bundled() -> Path:
    """The folder the program's own files are in."""
    return Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))


def no_consoles() -> None:
    """A program without a console opens one for each small tool it runs (ffmpeg, rclone) unless it asks for none."""
    if sys.platform != "win32":
        return
    started = subprocess.Popen.__init__

    def quietly(self, *args, **more):
        if not more.get("creationflags", 0) & (0x8 | 0x10):     # its own console, or none at all, was asked for
            more["creationflags"] = more.get("creationflags", 0) | 0x08000000       # CREATE_NO_WINDOW
        started(self, *args, **more)
    subprocess.Popen.__init__ = quietly


def certificates() -> None:
    """The Python inside a Mac app looks for them where the building machine had them: the Mac's own are used."""
    if sys.platform == "darwin" and Path("/etc/ssl/cert.pem").is_file():
        os.environ.setdefault("SSL_CERT_FILE", "/etc/ssl/cert.pem")


def log_to(folder: Path) -> None:
    """What it prints goes to a file: there is nowhere else."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "piprompter.log"
    with contextlib.suppress(OSError):
        if path.stat().st_size > LOG_MOST:
            path.replace(folder / "piprompter-before.log")
    sys.stdout = sys.stderr = open(path, "a", encoding="utf-8", errors="replace", buffering=1)      # noqa: SIM115 - for as long as it runs
    print(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} {' '.join(sys.argv[1:])}")


def hold_mutex() -> bool:
    """False if a copy is open already. The system lets go of it however this one ends."""
    global _mutex
    if _mutex is not None:
        return True
    if sys.platform != "win32":
        import fcntl
        lock = open(home() / ".running", "w", encoding="utf-8")     # noqa: SIM115 - held for as long as it runs
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            lock.close()
            return False
        _mutex = lock
        return True
    import ctypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.restype = ctypes.c_void_p
    handle = kernel.CreateMutexW(None, False, MUTEX)
    if handle and ctypes.get_last_error() == 183:       # ERROR_ALREADY_EXISTS
        kernel.CloseHandle(ctypes.c_void_p(handle))
        return False
    _mutex = handle
    return True


def free_port() -> int:
    """The first of its ports that nothing else has."""
    for port in PORTS:
        with socket.socket() as s:
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            with contextlib.suppress(OSError):
                s.bind(("0.0.0.0", port))
                return port
    return PORTS[0]


def open_port() -> int:
    """The port of the copy that is open, or 0."""
    from autocue import suite, window
    port = suite.read(suite.shared_folder() / "running" / f"{suite.APP}.json").get("port")
    return port if isinstance(port, int) and window.running(port) else 0


def which_port(wait: float = 30.0) -> int:
    """
    The open copy's port, so that main() brings its window up; a free one if there is none. A copy that is starting or
    closing holds the mutex and doesn't answer: waited for. 0 if it never does, and then a second isn't started beside it.
    """
    until = time.monotonic() + wait
    while not hold_mutex():
        if port := open_port():
            return port
        if time.monotonic() >= until:
            return 0
        time.sleep(0.5)
    return free_port()


def first_settings() -> None:
    """
    The settings file, the first time: the speech model that comes with it, and ready for the remote and the tablets on this
    network, but answering this computer alone until somebody at it lets them in ("network": the button beside the code).
    Who gets in after that is the PIN switch's to say (signin.py), and that is settled first.
    """
    from autocue import camera_access
    from autocue.config import get_config_path, load_config, save_config
    camera_access.begin()           # while there is still no settings file: with one, this wouldn't be a new computer to it
    if get_config_path().exists():
        return
    config = load_config()
    config["transcription"]["model_id"] = "vosk-en-gb-small"
    config["host"] = "0.0.0.0"
    config["network"] = {"others": False}
    save_config(config)


def selftest(out: Path) -> int:
    """Whether everything it needs is in it and loads (the build asks: it has no console to say so on)."""
    import shutil
    import traceback
    checks: dict[str, str] = {}
    good = True

    def check(name, what):
        nonlocal good
        try:
            checks[name] = str(what() or "ok")
        except Exception:  # noqa: BLE001 - said, whatever it is
            good, checks[name] = False, "FAILED: " + traceback.format_exc(limit=4)

    def hears() -> str:
        """The speech model that comes with it loads, and takes sound."""
        from autocue.transcribe import Transcriber
        Transcriber(provider="vosk", model_id="vosk-en-gb-small").process_audio(b"\0\0" * 16000)
        return "ok"

    def tool(name: str) -> str:
        found = shutil.which(name)
        if not found:
            raise FileNotFoundError(name)
        return subprocess.run([found, "version" if name == "rclone" else "-version"], capture_output=True, text=True, timeout=60, check=True).stdout.splitlines()[0]

    def pages() -> str:
        import autocue
        static = Path(autocue.__file__).parent / "static"
        for name in ("index.html", "remote.html", "prompter.html", "tv.html", "gg/gg-theme.css"):
            if not (static / name).is_file():
                raise FileNotFoundError(name)
        return str(static)

    def apart() -> str:
        """The edit runs as a program of its own: this one again. Nothing to edit, so it says it can't."""
        done = subprocess.run([sys.executable, "-m", "autocue.conform.apart"], input=b'{"source": "nowhere", "edits": "nowhere", "cameras": []}\n',
                              capture_output=True, timeout=120)
        if b"error" not in done.stdout:
            raise RuntimeError(f"{done.returncode} {done.stdout[-300:]!r} {done.stderr[-300:]!r}")
        return "ok"

    def plays() -> str:
        """So does playing sound: a tenth of a second of silence. The machines it is built on may have no speakers."""
        from autocue import speaker
        done = subprocess.run(speaker.command(48000), input=b"\0\0" * 4800, capture_output=True, timeout=120)
        said = done.stdout.decode("utf-8", "replace").strip()
        if said != speaker.NONE_HERE and (said != speaker.READY or done.returncode):
            raise RuntimeError(f"{done.returncode} {said!r} {done.stderr[-300:]!r}")
        return said
    check("playing sound", plays)
    check("sound", lambda: __import__("sounddevice").get_portaudio_version()[1])
    check("speech", hears)
    check("bluetooth", lambda: __import__("bleak.backends.winrt.scanner", fromlist=["x"]).__name__ if sys.platform == "win32" else
          __import__("bleak.backends.corebluetooth.scanner", fromlist=["x"]).__name__ if sys.platform == "darwin" else "not here")
    check("claude", lambda: __import__("anthropic").__version__)
    check("clips over wi-fi", lambda: __import__("pyftpdlib").__name__)
    check("pages", pages)
    check("ffmpeg", lambda: tool("ffmpeg"))
    check("ffprobe", lambda: tool("ffprobe"))
    check("rclone", lambda: tool("rclone"))
    check("the edit", apart)
    from autocue import __version__
    out.write_text(json.dumps({"ok": good, "version": __version__, "checks": checks}, indent=2), encoding="utf-8")
    return 0 if good else 1


def main() -> int:
    asked = sys.argv[1:]
    no_consoles()
    certificates()
    here = bundled()
    # After the person's own, which may be able to do more
    os.environ["PATH"] = os.pathsep.join([os.environ.get("PATH", ""), str(here / "tools")])
    os.environ.setdefault("AUTOCUE_MODELS", str(here / "models"))
    if asked[:2] in (["-m", "autocue.conform.apart"], ["-m", "autocue.speaker"], ["-m", "autocue.hear"]):
        # The edit (conform/apart.py), playing sound (speaker.py) and hearing a file (hear.py) run in processes of their own, as "python -m" from the source:
        # here python is this program
        for number, name, mode in ((0, "stdin", "r"), (1, "stdout", "w"), (2, "stderr", "w")):
            if getattr(sys, name) is None:
                setattr(sys, name, open(number, mode, encoding="utf-8", closefd=False))      # noqa: SIM115
        if asked[1] == "autocue.speaker":
            from autocue import speaker
            return speaker.main(asked[2:])
        if asked[1] == "autocue.hear":
            from autocue import hear
            return hear.main(asked[2:])
        from autocue.conform import apart
        return apart.main()
    folder = home()
    folder.mkdir(parents=True, exist_ok=True)
    os.chdir(folder)
    log_to(folder / "logs")
    if asked[:1] == ["--selftest"]:
        return selftest(Path(asked[1]))
    if asked[:1] == ["--uninstalled"]:
        from autocue import suite
        suite.this_copy().uninstalled()
        return 0
    first_settings()
    if "--no-window" in asked:           # GORILLAGEAR Studio shows its pages in its own window
        sys.argv.remove("--no-window")
    elif not {"--window", "--fullscreen", "--display"} & {a.split("=")[0] for a in asked}:
        sys.argv.append("--window")
    if not {"--port", "-p"} & {a.split("=")[0] for a in asked}:
        port = which_port()
        if not port:
            print("It is open already, but doesn't answer")
            return 1
        sys.argv += ["--port", str(port)]
    from autocue.main import main as run
    run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
