"""
A second recogniser that hears everything.

The prompter's own recogniser is limited to the script's words. This one
uses the model's full vocabulary and runs beside it on the same audio, in
its own thread, sharing the already-loaded model. It keeps the words it
hears with their times, for the line judge.

On the Pi 4 this costs about a quarter of one core while someone speaks.
"""

from __future__ import annotations

import contextlib
import json
import queue
import threading
import time
from collections.abc import Callable
from typing import Any

from .judge import Heard

KEEP_SECONDS = 600.0      # how far back heard words are kept
MAX_QUEUE = 100           # chunks (about 10 s): beyond this audio is dropped
SEEN_LAG = 0.4            # seconds from a word being said to it first appearing


class Listener:
    """
    Args:
        make_recognizer: returns a fresh recogniser with AcceptWaveform,
            Result, PartialResult and FinalResult (a Vosk KaldiRecognizer
            with word times switched on for results)
        sample_rate: of the audio fed in (16-bit mono)
        unknown: whether finished words outside a limited vocabulary are told of
    """

    def __init__(self, make_recognizer: Callable[[], Any], sample_rate: int = 16000, unknown: bool = False) -> None:
        self._make = make_recognizer
        self._unknown = unknown         # words outside its vocabulary are told of too, as [unk]
        self.sample_rate = sample_rate
        self._queue: queue.Queue[tuple[bytes, float] | None] = queue.Queue(MAX_QUEUE)
        self._lock = threading.Lock()
        self._final: list[Heard] = []
        self._partial: list[Heard] = []
        self._origin: float | None = None   # clock time of the recogniser's zero
        # When each word of the utterance in progress was first seen. Its
        # exact times only come once the utterance is finished.
        self._seen: list[float] = []
        self._reset = threading.Event()
        self.dropped = 0
        self.heard_to: float | None = None      # when the last sound it has listened to arrived
        # Told of everything heard of the stretch in progress, each time that changes, and when it is
        # finished (True): on this thread
        self.on_words: Callable[[list[Heard], bool], None] | None = None
        self._thread = threading.Thread(target=self._run, name="listener", daemon=True)
        self._thread.start()

    @classmethod
    def for_vosk(cls, model: Any, sample_rate: int = 16000) -> Listener:
        """A listener on an already-loaded Vosk model."""
        from vosk import KaldiRecognizer

        def make() -> Any:
            recognizer = KaldiRecognizer(model, sample_rate)
            # Word times for finished utterances only. Asking for them on
            # the in-progress guesses too (SetPartialWords) makes those
            # guesses arrive in bursts a second or more late.
            recognizer.SetWords(True)
            return recognizer
        return cls(make, sample_rate)

    # ---------------------------------------------------------------- feeding

    def feed(self, audio: bytes, arrived: float | None = None) -> None:
        """Hand over a chunk of audio (never blocks)."""
        try:
            self._queue.put_nowait((audio, time.monotonic() if arrived is None else arrived))
        except queue.Full:
            self.dropped += 1

    def reset(self) -> None:
        """Start afresh, e.g. after the microphone was reopened."""
        self._reset.set()

    def stop(self) -> None:
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            # Make room: the thread must see the stop marker
            with contextlib.suppress(queue.Empty):
                self._queue.get_nowait()
            self._queue.put(None)
        self._thread.join(timeout=3)

    # ---------------------------------------------------------------- reading

    def words(self, since: float = 0.0, until: float | None = None) -> list[Heard]:
        """Words heard that started in the window, oldest first."""
        with self._lock:
            found = self._final + self._partial
        return [h for h in found if h.start >= since and (until is None or h.start <= until)]

    # ----------------------------------------------------------------- thread

    def _to_heard(self, items: list[dict[str, Any]]) -> list[Heard]:
        origin = self._origin or 0.0
        return [Heard(str(w.get("word", "")), origin + float(w.get("start", 0.0)),
                      origin + float(w.get("end", 0.0)), float(w.get("conf", 1.0)))
                for w in items if w.get("word") and (self._unknown or w.get("word") != "[unk]")]

    def _run(self) -> None:
        recognizer = self._make()
        fed = 0   # samples given to this recogniser
        while True:
            item = self._queue.get()
            if item is None:
                return
            audio, arrived = item
            if self._reset.is_set():
                self._reset.clear()
                recognizer = self._make()
                fed = 0
                self._origin = None
                self._seen = []
                with self._lock:
                    self._partial = []
            samples = len(audio) // 2
            # The recogniser counts time from its first sample. Tie that to
            # the clock from when chunks arrive, and follow slow drift
            origin = arrived - (fed + samples) / self.sample_rate
            if self._origin is None or abs(origin - self._origin) > 0.5:
                self._origin = origin
            fed += samples
            try:
                if recognizer.AcceptWaveform(audio):
                    result = json.loads(recognizer.Result())
                    new = self._to_heard(result.get("result", []))
                    self._seen = []
                    if self.on_words is not None:
                        self.on_words(new, True)
                    with self._lock:
                        self._final.extend(new)
                        self._partial = []
                        horizon = arrived - KEEP_SECONDS
                        if self._final and self._final[0].end < horizon:
                            self._final = [h for h in self._final if h.end >= horizon]
                else:
                    result = json.loads(recognizer.PartialResult())
                    text = [w for w in str(result.get("partial", "")).split() if w != "[unk]"]
                    del self._seen[len(text):]
                    while len(self._seen) < len(text):
                        self._seen.append(arrived)
                    # A word shows up roughly SEEN_LAG after it was said
                    new = [Heard(w, t - SEEN_LAG - 0.25, t - SEEN_LAG, -1.0)
                           for w, t in zip(text, self._seen, strict=True)]
                    if self.on_words is not None and new != self._partial:
                        self.on_words(new, False)
                    with self._lock:
                        self._partial = new
            except Exception as e:  # noqa: BLE001 - never take the app down
                print(f"[LISTENER] {e}")
                recognizer = self._make()
                fed = 0
                self._origin = None
                self._seen = []
            self.heard_to = arrived
