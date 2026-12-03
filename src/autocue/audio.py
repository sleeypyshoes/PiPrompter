# Copyright © 2025 Ed Nutting
# SPDX-License-Identifier: MIT
# See LICENSE file for details

"""
Audio capture for streaming transcription.

Split into two parts:

* ``AudioConverter`` is pure NumPy and turns raw device frames into 16 kHz
  mono int16 for the recogniser: it picks one input channel (or mixes all),
  converts the sample format, and resamples with an anti-aliasing low-pass
  filter. Its state carries across chunks so there are no clicks at chunk
  boundaries.
* ``AudioCapture`` opens the device. It tries a range of channel counts,
  sample rates and formats so pro interfaces that only offer 2+ channels or
  48 kHz still work. The audio callback only copies raw bytes into a bounded
  queue: all conversion happens on the consumer side, outside the real-time
  thread. When the consumer falls behind (for example a busy Raspberry Pi),
  the oldest audio is dropped so latency stays bounded instead of growing.

Hot-plugging: PortAudio only lists devices when it starts, so
``rescan_devices`` restarts it (only while no stream is open) and
``sound_cards`` gives a cheap fingerprint of the Linux sound cards to notice
a mic being plugged in or out. Mics are found by name (``find_input``), as
device numbers shift when USB devices come and go.
"""

import contextlib
import re
import logging
import math
import queue
import time as time_m
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt
import sounddevice as sd

logger = logging.getLogger(__name__)

# Recogniser input format
TARGET_SAMPLE_RATE = 16000


def _design_lowpass(cutoff_hz: float, sample_rate: float, num_taps: int = 63) -> npt.NDArray[np.float64]:
    """Windowed-sinc low-pass FIR (Blackman window), unity DC gain."""
    fc = cutoff_hz / sample_rate  # normalised cutoff, cycles per sample
    n = np.arange(num_taps) - (num_taps - 1) / 2
    taps = 2 * fc * np.sinc(2 * fc * n) * np.blackman(num_taps)
    return taps / taps.sum()


class AudioConverter:
    """
    Stateful converter from raw device frames to mono int16 at the target rate.

    Args:
        in_rate: Device sample rate in Hz
        in_channels: Number of interleaved channels in the raw data
        dtype: Raw sample format, np.int16 or np.float32
        channel: 1-based channel to keep, or None to average all channels
        out_rate: Output sample rate in Hz
    """

    def __init__(
        self,
        in_rate: int,
        in_channels: int = 1,
        dtype: type[np.int16] | type[np.float32] = np.int16,
        channel: int | None = None,
        out_rate: int = TARGET_SAMPLE_RATE,
    ) -> None:
        if channel is not None and not 1 <= channel <= in_channels:
            raise ValueError(
                f"Channel {channel} not available (device has {in_channels})")
        self.in_rate = int(in_rate)
        self.in_channels = int(in_channels)
        self.dtype = dtype
        self.channel = channel
        self.out_rate = int(out_rate)

        self.needs_resample = self.in_rate != self.out_rate
        self.step = self.in_rate / self.out_rate  # input samples per output sample

        self._taps: npt.NDArray[np.float64] | None = None
        self._fir_history = np.zeros(0)
        if self.in_rate > self.out_rate:
            # Remove content above the new Nyquist before decimating.
            # Speech energy above ~7 kHz matters little to recognition.
            cutoff = 0.45 * self.out_rate
            self._taps = _design_lowpass(cutoff, self.in_rate)
            self._fir_history = np.zeros(len(self._taps) - 1)

        # Fractional resampler state
        self._tail = np.zeros(0)   # filtered samples not yet consumed
        self._t = 0.0              # next output position, in _tail sample units

    def reset(self) -> None:
        """Clear filter and resampler state (e.g. after dropping audio)."""
        if self._taps is not None:
            self._fir_history = np.zeros(len(self._taps) - 1)
        self._tail = np.zeros(0)
        self._t = 0.0

    def _to_mono_float(self, raw: bytes) -> npt.NDArray[np.float64]:
        samples = np.frombuffer(raw, dtype=self.dtype)
        usable = len(samples) - len(samples) % self.in_channels
        frames = samples[:usable].reshape(-1, self.in_channels)

        if self.channel is not None:
            mono = frames[:, self.channel - 1].astype(np.float64)
        elif self.in_channels == 1:
            mono = frames[:, 0].astype(np.float64)
        else:
            mono = frames.astype(np.float64).mean(axis=1)

        if self.dtype == np.int16:
            mono /= 32768.0
        return mono

    def _lowpass(self, x: npt.NDArray[np.float64]) -> npt.NDArray[np.float64]:
        if self._taps is None or len(x) == 0:
            return x
        buf = np.concatenate([self._fir_history, x])
        y = np.convolve(buf, self._taps, mode="valid")
        self._fir_history = buf[-(len(self._taps) - 1):]
        return y

    def _resample(self, x: npt.NDArray[np.float64]) -> npt.NDArray[np.float64]:
        buf = np.concatenate([self._tail, x])
        n = len(buf)
        if n < 2:
            self._tail = buf
            return np.zeros(0)

        # Output positions strictly before the last sample, so each has a
        # right-hand neighbour to interpolate towards.
        count = math.ceil((n - 1 - self._t) / self.step)
        if count <= 0:
            self._tail = buf
            return np.zeros(0)

        positions = self._t + self.step * np.arange(count)
        out = np.interp(positions, np.arange(n), buf)

        next_t = self._t + self.step * count
        keep_from = int(math.floor(next_t))
        self._tail = buf[keep_from:]
        self._t = next_t - keep_from
        return out

    def process(self, raw: bytes) -> bytes:
        """Convert one block of raw device bytes to mono int16 bytes."""
        mono = self._to_mono_float(raw)
        if self.needs_resample:
            mono = self._resample(self._lowpass(mono))
        # Same 32768 scale as the int16 input path, so int16 round-trips exactly
        out = np.clip(np.round(mono * 32768.0), -32768, 32767).astype(np.int16)
        return out.tobytes()


class AudioCapture:
    """Captures audio from an input device for streaming transcription."""

    def __init__(
        self,
        sample_rate: int = TARGET_SAMPLE_RATE,
        chunk_duration_ms: int = 100,
        device: int | None = None,
        channel: int | None = None,
        max_latency_ms: int = 1500,
    ) -> None:
        """
        Args:
            sample_rate: Output sample rate in Hz (16000 suits Vosk and Sherpa)
            chunk_duration_ms: Device block size in milliseconds
            device: Input device index, or None for the system default
            channel: 1-based input channel to listen to (e.g. 2 for a lav on
                input 2), or None to mix all channels to mono
            max_latency_ms: Most audio to hold while the consumer catches up.
                Older audio beyond this is dropped so the prompter never
                falls further and further behind the speaker.
        """
        self.sample_rate = sample_rate
        self.chunk_duration_ms = chunk_duration_ms
        self.device = device
        self.channel = channel
        self.max_latency_ms = max_latency_ms

        max_chunks = max(2, math.ceil(max_latency_ms / chunk_duration_ms))
        # Items are (arrival time, raw bytes); the time feeds the latency readout
        self.audio_queue: queue.Queue[tuple[float, bytes]] = queue.Queue(maxsize=max_chunks)
        self.last_chunk_time: float = 0.0  # time.monotonic() of newest block consumed
        self.last_callback: float = 0.0    # time.monotonic() of newest block from the device
        self.opened_at: float = 0.0
        self.description: str = ""  # human-readable summary of the open device
        self.stream: sd.RawInputStream | None = None
        self.converter: AudioConverter | None = None
        self.running = False

        # Counters written by the audio thread, read and reported elsewhere
        self.dropped_chunks = 0
        self.status_events = 0
        self._reported_drops = 0
        self._reported_status = 0

    # ------------------------------------------------------------------ device

    def _device_info(self) -> dict[str, Any]:
        dev = self.device if self.device is not None else sd.default.device[0]
        return dict(sd.query_devices(dev, "input"))  # type: ignore[arg-type]

    def _candidate_settings(self, info: dict[str, Any]) -> list[tuple[int, int, Any]]:
        """Ordered (rate, channels, dtype) combinations to try opening."""
        max_ch = max(1, int(info.get("max_input_channels", 1)))
        native_rate = int(info.get("default_samplerate", 48000))

        if self.channel is not None:
            if self.channel > max_ch:
                raise ValueError(
                    f"Channel {self.channel} requested but "
                    f"'{info.get('name', 'device')}' has {max_ch} input(s)")
            channel_options = [self.channel] + ([max_ch] if max_ch != self.channel else [])
        else:
            # Mono first; many pro interfaces only open with all channels
            channel_options = [1] + ([max_ch] if max_ch != 1 else [])

        rates: list[int] = []
        for r in (self.sample_rate, native_rate, 48000, 44100):
            if r not in rates:
                rates.append(r)

        return [
            (rate, ch, dtype)
            for rate in rates
            for ch in channel_options
            for dtype in (np.int16, np.float32)
        ]

    def _audio_callback(
        self,
        indata: Any,
        frames: int,
        time: Any,
        status: sd.CallbackFlags,
    ) -> None:
        """Real-time thread: copy bytes and return. No printing, no maths."""
        if status:
            self.status_events += 1
        now = time_m.monotonic()
        self.last_callback = now
        data = (now, bytes(indata))
        try:
            self.audio_queue.put_nowait(data)
        except queue.Full:
            # Drop the oldest block to keep latency bounded
            with contextlib.suppress(queue.Empty):
                self.audio_queue.get_nowait()
            self.dropped_chunks += 1
            with contextlib.suppress(queue.Full):
                self.audio_queue.put_nowait(data)

    def start(self) -> None:
        """Open the device and start capturing."""
        if self.running:
            return

        start_time = time_m.time()
        info = self._device_info()
        errors: list[str] = []

        for rate, channels, dtype in self._candidate_settings(info):
            try:
                sd.check_input_settings(
                    device=self.device, channels=channels, dtype=dtype, samplerate=rate)
                blocksize = int(rate * self.chunk_duration_ms / 1000)
                stream = sd.RawInputStream(
                    samplerate=rate,
                    blocksize=blocksize,
                    device=self.device,
                    dtype=dtype,
                    channels=channels,
                    callback=self._audio_callback,
                )
            except (sd.PortAudioError, ValueError) as e:
                errors.append(f"{rate} Hz, {channels} ch, {np.dtype(dtype).name}: {e}")
                continue

            self.converter = AudioConverter(
                in_rate=rate,
                in_channels=channels,
                dtype=dtype,
                channel=self.channel if channels > 1 else None,
                out_rate=self.sample_rate,
            )
            self.stream = stream
            self.opened_at = time_m.monotonic()
            self.stream.start()
            self.running = True
            listen = f"channel {self.channel}" if self.channel else "all channels (mono mix)"
            self.description = f"{info.get('name', 'default')} ({listen})"
            print(
                f"[AUDIO] '{info.get('name', 'default')}' opened at {rate} Hz, "
                f"{channels} ch, {np.dtype(dtype).name}; listening to {listen}"
                f" ({time_m.time() - start_time:.2f}s)")
            return

        detail = "\n  ".join(errors) or "no candidate settings"
        raise RuntimeError(
            f"Could not open audio input '{info.get('name', self.device)}'. Tried:\n  {detail}")

    def stop(self) -> None:
        """Stop capturing audio."""
        self.running = False
        if self.stream:
            # A mic that has been unplugged can fail to stop cleanly
            with contextlib.suppress(Exception):
                self.stream.stop()
            with contextlib.suppress(Exception):
                self.stream.close()
            self.stream = None

    def is_alive(self, timeout: float = 2.0, now: float | None = None) -> bool:
        """
        False once the device has stopped delivering audio, e.g. a USB mic
        unplugged mid-take (PortAudio doesn't always report that as an error).
        """
        if not self.running or self.stream is None:
            return False
        now = time_m.monotonic() if now is None else now
        last = self.last_callback or self.opened_at
        return now - last <= timeout

    # ---------------------------------------------------------------- consumer

    def _report_problems(self) -> None:
        if self.dropped_chunks != self._reported_drops:
            dropped = self.dropped_chunks - self._reported_drops
            self._reported_drops = self.dropped_chunks
            logger.warning(
                "Audio: dropped %d chunk(s) (%d ms) because transcription fell behind",
                dropped, dropped * self.chunk_duration_ms)
            if self.converter:
                self.converter.reset()
        if self.status_events != self._reported_status:
            self._reported_status = self.status_events
            logger.warning("Audio: device reported overflow/underflow (%d total)",
                           self.status_events)

    def get_chunk(self, timeout: float = 0.5, max_batch: int = 5) -> bytes | None:
        """
        Get converted audio (16 kHz mono int16).

        Waits up to ``timeout`` for the first block, then also takes up to
        ``max_batch - 1`` blocks that are already waiting, so a slow consumer
        catches up in one recogniser call instead of many.

        Returns:
            Audio bytes, or None on timeout
        """
        try:
            blocks = [self.audio_queue.get(timeout=timeout)]
        except queue.Empty:
            return None
        while len(blocks) < max_batch:
            try:
                blocks.append(self.audio_queue.get_nowait())
            except queue.Empty:
                break

        self._report_problems()
        self.last_chunk_time = blocks[-1][0]
        raw = b"".join(data for _, data in blocks)
        if self.converter is None:
            return raw
        out = self.converter.process(raw)
        return out or None

    def clear_queue(self) -> None:
        """Clear any pending audio chunks."""
        while True:
            try:
                self.audio_queue.get_nowait()
            except queue.Empty:
                break
        if self.converter:
            self.converter.reset()


def _get_default_hostapi_index() -> int:
    """Get the index of the default host API."""
    hostapis = sd.query_hostapis()
    for i, api in enumerate(hostapis):
        api_dict: dict[str, Any] = dict(api)  # type: ignore[arg-type]
        if api_dict.get('name', '') == 'Windows WASAPI':
            return i
    # Fall back to the host API of the default input device
    default_dev: dict[str, Any] = dict(
        sd.query_devices(kind='input')  # type: ignore[arg-type]
    )
    return int(default_dev.get('hostapi', 0))


# --------------------------------------------------------------- hot-plugging

_HW_SUFFIX = re.compile(r"\s*\((hw:)?\d+(,\s*\d+)?\)\s*$")


def base_name(name: str) -> str:
    """A device name without the ALSA card number, which changes on replug:
    'Vocaster One USB: Audio (hw:1,0)' -> 'Vocaster One USB: Audio'."""
    return _HW_SUFFIX.sub("", name or "").strip()


def input_devices() -> list[dict[str, Any]]:
    """Input devices on the default host API: index, name, channels."""
    devices: Sequence[Any] = sd.query_devices()
    hostapi_index = _get_default_hostapi_index()
    result = []
    for i, device in enumerate(devices):
        dev: dict[str, Any] = dict(device)
        if dev.get("hostapi") != hostapi_index or int(dev.get("max_input_channels", 0)) <= 0:
            continue
        result.append({"index": i, "name": dev.get("name", "Unknown"),
                       "channels": int(dev.get("max_input_channels", 0))})
    return result


def find_input(name: str | None, devices: list[dict[str, Any]] | None = None) -> int | None:
    """Index of the input device with this name (ignoring the card number)."""
    if not name:
        return None
    devices = input_devices() if devices is None else devices
    for dev in devices:
        if dev["name"] == name:
            return int(dev["index"])
    want = base_name(name)
    for dev in devices:
        if base_name(dev["name"]) == want:
            return int(dev["index"])
    return None


def device_name(index: int | None, devices: list[dict[str, Any]] | None = None) -> str | None:
    """Name of the input device at this index, if there is one."""
    if index is None:
        return None
    devices = input_devices() if devices is None else devices
    for dev in devices:
        if dev["index"] == index:
            return str(dev["name"])
    return None


def rescan_devices() -> None:
    """Restart PortAudio so it sees mics plugged in since it started.
    Only call this with no audio stream open."""
    sd._terminate()   # noqa: SLF001 - sounddevice has no public rescan
    sd._initialize()  # noqa: SLF001


def sound_cards(path: str = "/proc/asound/cards") -> str | None:
    """The Linux sound card list, to spot plug and unplug cheaply. None
    where there is no such file (Windows, macOS)."""
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def list_devices() -> Sequence[Any]:
    """List available, enabled audio input devices."""
    print("Available audio input devices:")
    devices: Sequence[Any] = sd.query_devices()
    hostapi_index: int = _get_default_hostapi_index()
    for i, device in enumerate(devices):
        dev: dict[str, Any] = dict(device)
        if dev.get('hostapi') != hostapi_index:
            continue
        if dev.get('max_input_channels', 0) > 0:
            print(f"  [{i}] {dev.get('name', 'Unknown')} "
                  f"(inputs: {dev.get('max_input_channels', 0)}, "
                  f"{int(dev.get('default_samplerate', 0))} Hz)")
    print("\nUse --device N to pick one and --channel N to listen to a single input.")
    return devices
