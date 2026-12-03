# Copyright © 2025 Ed Nutting
# SPDX-License-Identifier: MIT
# See LICENSE file for details

"""Tests for audio conversion (AudioConverter) and capture queueing (AudioCapture)."""

import numpy as np
import pytest

from autocue.audio import AudioCapture, AudioConverter


def _tone(freq: float, rate: int, seconds: float, amp: float = 0.5) -> np.ndarray:
    t = np.arange(int(rate * seconds)) / rate
    return amp * np.sin(2 * np.pi * freq * t)


def _rms(x: np.ndarray) -> float:
    return float(np.sqrt(np.mean(np.square(x.astype(np.float64)))))


def _run_in_chunks(conv: AudioConverter, raw: bytes, chunk_bytes: int) -> np.ndarray:
    out = b"".join(conv.process(raw[i:i + chunk_bytes])
                   for i in range(0, len(raw), chunk_bytes))
    return np.frombuffer(out, dtype=np.int16)


class TestFormatAndChannels:
    """Sample format conversion and channel selection."""

    def test_passthrough_mono_16k(self):
        """16 kHz mono int16 passes through unchanged."""
        conv = AudioConverter(in_rate=16000)
        original = np.array([0, 1000, -1000, 32767, -32768], dtype=np.int16)
        result = np.frombuffer(conv.process(original.tobytes()), dtype=np.int16)
        np.testing.assert_array_equal(result, original)

    def test_float32_to_int16(self):
        """float32 in [-1, 1] maps to int16 full scale."""
        conv = AudioConverter(in_rate=16000, dtype=np.float32)
        original = np.array([0.0, 0.5, -0.5, 1.0], dtype=np.float32)
        result = np.frombuffer(conv.process(original.tobytes()), dtype=np.int16)
        np.testing.assert_array_equal(result, [0, 16384, -16384, 32767])

    def test_float32_overrange_clips_not_wraps(self):
        """Samples beyond full scale clip instead of wrapping to the opposite sign."""
        conv = AudioConverter(in_rate=16000, dtype=np.float32)
        original = np.array([1.5, -1.5], dtype=np.float32)
        result = np.frombuffer(conv.process(original.tobytes()), dtype=np.int16)
        assert result[0] == 32767
        assert result[1] == -32768

    def test_select_second_channel(self):
        """channel=2 keeps only input 2 of a stereo interface."""
        conv = AudioConverter(in_rate=16000, in_channels=2, channel=2)
        frames = np.array([[100, 2000], [300, -4000]], dtype=np.int16)
        result = np.frombuffer(conv.process(frames.tobytes()), dtype=np.int16)
        np.testing.assert_allclose(result, [2000, -4000], atol=1)

    def test_mix_all_channels(self):
        """No channel selected averages channels to mono."""
        conv = AudioConverter(in_rate=16000, in_channels=2)
        frames = np.array([[1000, 3000], [-2000, 0]], dtype=np.int16)
        result = np.frombuffer(conv.process(frames.tobytes()), dtype=np.int16)
        np.testing.assert_allclose(result, [2000, -1000], atol=1)

    def test_invalid_channel_rejected(self):
        """Asking for a channel the device lacks fails loudly."""
        with pytest.raises(ValueError):
            AudioConverter(in_rate=16000, in_channels=2, channel=3)


class TestResampling:
    """Anti-aliased, chunk-continuous resampling to 16 kHz."""

    @pytest.mark.parametrize("rate", [48000, 44100, 32000])
    def test_output_length(self, rate):
        """One second in gives one second (16000 samples) out, within a few samples."""
        conv = AudioConverter(in_rate=rate)
        raw = (_tone(440, rate, 1.0) * 32767).astype(np.int16).tobytes()
        out = _run_in_chunks(conv, raw, chunk_bytes=2 * rate // 10)
        assert abs(len(out) - 16000) <= 3

    def test_dc_preserved(self):
        """A constant level survives resampling once the filter settles."""
        conv = AudioConverter(in_rate=48000)
        raw = np.full(48000, 1000, dtype=np.int16).tobytes()
        out = _run_in_chunks(conv, raw, chunk_bytes=9600)
        np.testing.assert_allclose(out[200:], 1000, atol=2)

    def test_speech_band_tone_passes(self):
        """A 1 kHz tone keeps its level through 48k to 16k."""
        conv = AudioConverter(in_rate=48000)
        raw = (_tone(1000, 48000, 1.0) * 32767).astype(np.int16).tobytes()
        out = _run_in_chunks(conv, raw, chunk_bytes=9600)
        expected = 0.5 * 32767 / np.sqrt(2)
        assert _rms(out[400:]) == pytest.approx(expected, rel=0.05)

    def test_aliasing_suppressed(self):
        """
        A 13 kHz tone is above the new 8 kHz Nyquist. Without filtering it
        would fold down to 3 kHz at nearly full level. It must be heavily
        attenuated.
        """
        conv = AudioConverter(in_rate=48000)
        raw = (_tone(13000, 48000, 1.0) * 32767).astype(np.int16).tobytes()
        out = _run_in_chunks(conv, raw, chunk_bytes=9600)
        unfiltered = 0.5 * 32767 / np.sqrt(2)
        assert _rms(out[400:]) < unfiltered * 0.05

    def test_chunking_does_not_change_output(self):
        """Processing in small chunks matches processing in one block (no seams)."""
        raw = (_tone(700, 44100, 0.5) * 32767).astype(np.int16).tobytes()
        whole = np.frombuffer(AudioConverter(in_rate=44100).process(raw), dtype=np.int16)
        chunked = _run_in_chunks(AudioConverter(in_rate=44100), raw, chunk_bytes=2 * 441)
        n = min(len(whole), len(chunked))
        assert abs(len(whole) - len(chunked)) <= 1
        np.testing.assert_allclose(chunked[:n], whole[:n], atol=2)

    def test_float32_stereo_48k_pipeline(self):
        """Full pro-interface path: float32, 2 channels, pick input 2, 48 kHz."""
        conv = AudioConverter(in_rate=48000, in_channels=2, dtype=np.float32, channel=2)
        lav = _tone(500, 48000, 0.5)
        silence = np.zeros_like(lav)
        frames = np.stack([silence, lav], axis=1).astype(np.float32)
        out = _run_in_chunks(conv, frames.tobytes(), chunk_bytes=4800 * 2 * 4)
        assert abs(len(out) - 8000) <= 3
        assert _rms(out[400:]) == pytest.approx(0.5 * 32767 / np.sqrt(2), rel=0.05)


class TestCaptureQueue:
    """Bounded queue behaviour, exercised through the callback without a device."""

    def _capture(self, max_latency_ms: int = 300) -> AudioCapture:
        cap = AudioCapture(chunk_duration_ms=100, max_latency_ms=max_latency_ms)
        cap.converter = AudioConverter(in_rate=16000)
        return cap

    def _block(self, value: int) -> np.ndarray:
        return np.full(1600, value, dtype=np.int16)

    def test_queue_is_bounded_and_drops_oldest(self):
        """When the consumer stalls, old audio is dropped and the newest kept."""
        cap = self._capture(max_latency_ms=300)  # 3 blocks
        for v in range(1, 7):
            cap._audio_callback(self._block(v), 1600, None, None)  # type: ignore[arg-type]
        assert cap.dropped_chunks == 3
        out = np.frombuffer(cap.get_chunk(timeout=0.1, max_batch=10), dtype=np.int16)
        assert len(out) == 3 * 1600
        assert set(np.unique(out)) == {4, 5, 6}

    def test_get_chunk_batches_waiting_blocks(self):
        """Blocks already waiting are returned together, up to max_batch."""
        cap = self._capture(max_latency_ms=1000)
        for v in range(1, 5):
            cap._audio_callback(self._block(v), 1600, None, None)  # type: ignore[arg-type]
        first = cap.get_chunk(timeout=0.1, max_batch=3)
        second = cap.get_chunk(timeout=0.1, max_batch=3)
        assert len(first) == 3 * 1600 * 2
        assert len(second) == 1600 * 2

    def test_get_chunk_timeout_returns_none(self):
        """An empty queue times out with None."""
        assert self._capture().get_chunk(timeout=0.01) is None
