"""
Playing the read back on the prompter itself (the review pane), through
whatever it plays sound on: a Bluetooth headset or speaker, the headphone
socket, the screen. The prompter plays it, not the page, because:

- a Bluetooth output takes one player at a time (bluealsa), so the page's
  own sound and the mic being heard live cannot share it: here the live
  mic is paused while the read plays;
- the page's browser may refuse to start sound from a controller press,
  which it does not count as a person pressing play.

The read is the take to use of each line, end to end, in pieces (see
LineCheck.timeline). One aplay (on Windows and Mac, speaker.py) is kept open for the whole run, so there is
no gap or Bluetooth start-up between lines, and it is fed no more than
AHEAD seconds in front of the clock, so stopping or seeking is quick and
where it has got to is known.
"""

from __future__ import annotations

import contextlib
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np

from . import speaker

AHEAD = 0.3         # seconds fed to aplay in front of the clock
CHUNK = 0.05        # seconds written at a time
SAMPLE = 0.05       # seconds listened to for each bar of the waveform


def player_command(pcm: str, rate: int) -> list[str]:
    if speaker.needed():
        return speaker.command(rate)
    return ["aplay", "-q", "-D", pcm or "default", "-t", "raw", "-f", "S16_LE", "-c", "1", "-r", str(rate)]


def pieces_from(timeline: dict[str, Any], audio_file: Callable[[int], Path | None]) -> list[dict[str, Any]]:
    """
    The timeline's pieces that have their sound, each with where it starts
    in the read as a whole (`at`): what the review's bar shows and seeks in.
    """
    out, at = [], 0.0
    for seg in timeline.get("segments") or []:
        path = audio_file(seg["id"])
        if path is None:
            continue
        length = max(0.0, float(seg.get("length") or 0))
        out.append({"path": path, "id": seg["id"], "sentence": seg["sentence"], "from": float(seg.get("from") or 0),
                    "length": length, "at": round(at, 3), "wall": seg.get("wall")})
        at += length
    return out


class ReviewPlayer:
    """
    play(pieces, at): from `at` seconds into the read. stop(). state(): what
    is playing and how far in. `changed` is called (from the player's
    thread) when it starts and stops; `started`/`finished` around a run, to
    pause and bring back the live mic.
    """

    def __init__(self, pcm: Callable[[], str] = lambda: "default",
                 command: Callable[[str, int], list[str]] = player_command,
                 read: Callable[[Path, float, float], tuple[int, Any]] | None = None) -> None:
        self.pcm, self.command = pcm, command
        if read is None:
            from .wavs import read_wav
            read = read_wav
        self.read = read
        self.pieces: list[dict[str, Any]] = []
        self.started: Callable[[], None] = lambda: None
        self.finished: Callable[[], None] = lambda: None
        self.problem = ""
        self._at = 0.0                  # seconds into the read, as heard
        self._run: threading.Event | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    @property
    def total(self) -> float:
        return round(sum(p["length"] for p in self.pieces), 2)

    @property
    def playing(self) -> bool:
        return self._thread is not None and self._thread.is_alive() and self._run is not None and self._run.is_set()

    def state(self) -> dict[str, Any]:
        at = self._at
        piece = next((p for p in reversed(self.pieces) if p["at"] <= at + 0.001), None) if self.pieces else None
        sentence = piece["sentence"] if piece else None
        # The same moment by the clock, in milliseconds: which camera picture goes with it
        wall = None
        if piece is not None and piece.get("wall") is not None:
            wall = round((float(piece["wall"]) + at - piece["at"]) * 1000)
        # One take on its own (All takes), not the read: the page keeps the read's place
        take = self.pieces[0]["id"] if self.pieces and self.pieces[0].get("take") else None
        return {"playing": self.playing, "at": round(at, 2), "total": self.total, "sentence": sentence, "problem": self.problem,
                "take": take, "wall": wall}

    def shape(self, bars: int = 160) -> list[int]:
        """
        How loud the read is all the way along, as `bars` numbers from 0 to 100: a waveform to press on. Each looks at a
        twentieth of a second out of its stretch, so a long read costs a Pi no more than a short one.
        """
        pieces, total = self.pieces, self.total
        if not pieces or total <= 0:
            return []
        loud = []
        for i in range(bars):
            at = (i + 0.5) * total / bars
            piece = next((p for p in reversed(pieces) if p["at"] <= at), pieces[0])
            inside = min(at - piece["at"], max(0.0, piece["length"] - SAMPLE))
            try:
                _rate, sound = self.read(piece["path"], piece["from"] + max(0.0, inside), SAMPLE)
                loud.append(float(np.sqrt(np.mean(np.square(sound)))) if len(sound) else 0.0)
            except (OSError, ValueError):
                loud.append(0.0)
        most = max(loud)
        return [round(100 * x / most) for x in loud] if most > 0 else [0] * bars

    def play(self, pieces: list[dict[str, Any]], at: float = 0.0) -> bool:
        """Start (or move) playback. False when there is nothing to play."""
        self.stop(quiet=True)
        if not pieces:
            return False
        at = max(0.0, min(float(at), sum(p["length"] for p in pieces) - 0.05))
        with self._lock:
            self.pieces, self._at, self.problem = pieces, at, ""
            run = self._run = threading.Event()
            run.set()
            self._thread = threading.Thread(target=self._play, args=(run, at), daemon=True, name="review-player")
            self._thread.start()
        return True

    def stop(self, quiet: bool = False) -> None:
        with self._lock:
            run, thread = self._run, self._thread
            if run is not None:
                run.clear()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2)

    def _play(self, run: threading.Event, at: float) -> None:
        proc: subprocess.Popen[bytes] | None = None
        rate = 0
        with contextlib.suppress(Exception):    # pausing the live mic must not stop the playback
            self.started()
        try:
            first = next((i for i, p in enumerate(self.pieces) if p["at"] + p["length"] > at), None)
            if first is None:
                return
            clock = time.monotonic()
            fed = 0.0           # seconds written since clock
            heard_from = at     # the read's time at clock
            for piece in self.pieces[first:]:
                if not run.is_set():
                    return
                skip = max(0.0, at - piece["at"]) if piece is self.pieces[first] else 0.0
                try:
                    got_rate, sound = self.read(piece["path"], piece["from"] + skip, piece["length"] - skip)
                except (OSError, ValueError) as e:
                    self.problem = f"Couldn't load a read: {e}"
                    continue
                if proc is None or got_rate != rate:
                    if proc is not None:
                        self._close(proc)
                    rate = int(got_rate)
                    command = self.command(self.pcm(), rate)
                    speaks = speaker.MODULE in command      # ours, which says when it can be heard
                    proc = subprocess.Popen(command, stdin=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                            stdout=subprocess.PIPE if speaks else subprocess.DEVNULL)
                    if speaks and (wrong := self._wait_for(proc)):
                        self.problem = f"Couldn't play: {wrong}"
                        return
                    clock, fed, heard_from = time.monotonic(), 0.0, piece["at"] + skip
                data = (np.clip(np.asarray(sound, dtype=np.float32), -1, 1) * 32767).astype("<i2").tobytes()
                step = max(2, int(rate * CHUNK) * 2)
                for i in range(0, len(data), step):
                    if not run.is_set():
                        return
                    # Never more than AHEAD in front of what has been heard
                    wait = fed - (time.monotonic() - clock) - AHEAD
                    if wait > 0:
                        time.sleep(wait)
                    try:
                        assert proc.stdin is not None
                        proc.stdin.write(data[i:i + step])
                    except (BrokenPipeError, OSError):
                        self.problem = "The sound output went away"
                        return
                    fed += len(data[i:i + step]) / 2 / rate
                    self._at = heard_from + max(0.0, min(fed, time.monotonic() - clock))
            # Let the last of it be heard before saying it is over
            while run.is_set() and time.monotonic() - clock < fed:
                time.sleep(0.05)
                self._at = heard_from + min(fed, time.monotonic() - clock)
            self._at = 0.0
        except OSError as e:
            self.problem = f"Couldn't play: {e}"
        finally:
            if proc is not None:
                self._close(proc, now=not run.is_set())
            run.clear()
            with contextlib.suppress(Exception):
                self.finished()

    @staticmethod
    def _wait_for(proc: subprocess.Popen[bytes]) -> str:
        """Until our own player can be heard: "", or what is wrong."""
        assert proc.stdout is not None
        given_up = threading.Timer(speaker.PATIENCE, proc.kill)
        given_up.start()
        try:
            return speaker.said(proc.stdout.readline())
        finally:
            given_up.cancel()

    @staticmethod
    def _close(proc: subprocess.Popen[bytes], now: bool = False) -> None:
        try:
            if now:
                proc.kill()
            elif proc.stdin:
                proc.stdin.close()
            proc.wait(timeout=2)
        except (OSError, subprocess.TimeoutExpired):
            proc.kill()
        if proc.stdout:
            proc.stdout.close()
