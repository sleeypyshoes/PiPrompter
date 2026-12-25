"""WAV files read and written by hand: 32-bit float and 24-bit, which the standard library does not do."""

from __future__ import annotations

import struct
from pathlib import Path

import numpy as np
import numpy.typing as npt

BITS = (32, 24, 16)     # the kinds written: 32 is float, the others whole numbers


def wav_header(rate: int, frames: int, channels: int = 1, bits: int = 32) -> bytes:
    """The head of a WAV holding `frames` frames: 32-bit float, or 24 or 16-bit whole numbers."""
    if bits != 32:
        width = bits // 8 * channels
        data = frames * width
        return (b"RIFF" + struct.pack("<I", 36 + data) + b"WAVEfmt " +
                struct.pack("<IHHIIHH", 16, 1, channels, rate, rate * width, width, bits) +
                b"data" + struct.pack("<I", data))
    data = frames * channels * 4
    return (b"RIFF" + struct.pack("<I", 50 + data) + b"WAVEfmt " +
            struct.pack("<IHHIIHH", 18, 3, channels, rate, rate * channels * 4, channels * 4, 32) + bytes(2) +
            b"fact" + struct.pack("<II", 4, frames) + b"data" + struct.pack("<I", data))


def read_wav(path: Path, start: float = 0.0, seconds: float | None = None) -> tuple[int, npt.NDArray[np.float32]]:
    """
    A WAV (or a stretch of one) as its rate and mono samples between -1
    and 1: 16, 24 or 32-bit whole numbers, or 32-bit float, which the
    standard library's reader does not take.
    """
    with open(path, "rb") as f:
        head = f.read(12)
        if head[:4] != b"RIFF" or head[8:12] != b"WAVE":
            raise ValueError(f"{Path(path).name}: not a WAV")
        kind = channels = rate = bits = 0
        while True:
            chunk = f.read(8)
            if len(chunk) < 8:
                raise ValueError(f"{Path(path).name}: no sound in it")
            name, size = chunk[:4], struct.unpack("<I", chunk[4:])[0]
            if name == b"fmt ":
                fmt = f.read(size + size % 2)
                kind, channels, rate = struct.unpack("<HHI", fmt[:8])
                bits = struct.unpack("<H", fmt[14:16])[0]
                if kind == 0xFFFE and len(fmt) >= 26:       # extensible: the real kind is further in
                    kind = struct.unpack("<H", fmt[24:26])[0]
            elif name == b"data":
                break
            else:
                f.seek(size + size % 2, 1)
        if not rate or not channels or (kind, bits) not in ((1, 16), (1, 24), (1, 32), (3, 32)):
            raise ValueError(f"{Path(path).name}: a kind of WAV that is not read ({kind}, {bits} bits)")
        width = bits // 8 * channels
        here = f.tell()
        f.seek(0, 2)
        frames = min(size, f.tell() - here) // width        # a file still being written has no true size yet
        first = min(frames, max(0, round(start * rate)))
        count = frames - first if seconds is None else min(frames - first, max(0, round(seconds * rate)))
        f.seek(here + first * width)
        raw = f.read(count * width)
    if kind == 3:
        samples = np.frombuffer(raw, dtype="<f4")
    elif bits == 16:
        samples = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    elif bits == 32:
        samples = np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648.0
    else:
        b3 = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3).astype(np.int32)
        whole = b3[:, 0] | (b3[:, 1] << 8) | (b3[:, 2] << 16)
        samples = (np.where(whole >= 1 << 23, whole - (1 << 24), whole) / 8388608.0).astype(np.float32)
    mono = samples.reshape(-1, channels).mean(axis=1) if channels > 1 else samples
    return rate, mono.astype(np.float32)


def pad_wav(source: Path, target: Path, seconds: float) -> None:
    """A copy of a WAV (of a kind written here) with that much silence put before it, the sound itself untouched."""
    with open(source, "rb") as f:
        head = f.read(4096)
        at, data = head.find(b"fmt "), head.find(b"data")
        if at < 0 or data < 0:
            raise ValueError(f"{Path(source).name}: not a WAV")
        kind, channels, rate = struct.unpack("<HHI", head[at + 8:at + 16])
        bits = struct.unpack("<H", head[at + 22:at + 24])[0]
        if (kind, bits) not in ((3, 32), (1, 24), (1, 16)):
            raise ValueError(f"{Path(source).name}: a kind of WAV that is not copied ({kind}, {bits} bits)")
        width = bits // 8 * channels
        f.seek(0, 2)
        frames = (f.tell() - data - 8) // width
        extra = max(0, round(seconds * rate))
        f.seek(data + 8)
        part = Path(target).with_name(Path(target).name + ".part")      # in one step: a power cut leaves no half of it under its own name
        try:
            with open(part, "wb") as out:
                out.write(wav_header(rate, frames + extra, channels, bits))
                out.write(bytes(extra * width))
                while True:
                    block = f.read(1 << 20)
                    if not block:
                        break
                    out.write(block)
            part.replace(target)
        finally:
            part.unlink(missing_ok=True)


def wav_info(path: Path) -> tuple[int, float]:
    """A WAV's rate and how long it is."""
    try:
        with open(path, "rb") as f:
            head = f.read(4096)
            at, data = head.find(b"fmt "), head.find(b"data")
            if at < 0 or data < 0:
                return 0, 0.0
            rate, per_second = struct.unpack("<II", head[at + 12:at + 20])
            f.seek(0, 2)
            return rate, (f.tell() - data - 8) / per_second if per_second else 0.0
    except OSError:
        return 0, 0.0


def wav_seconds(path: Path) -> float:
    """How long a WAV is, by its size (so a file still being written is measured too)."""
    try:
        with open(path, "rb") as f:
            head = f.read(4096)
            at = head.find(b"fmt ")
            data = head.find(b"data")
            if at < 0 or data < 0:
                return 0.0
            rate, per_second = struct.unpack("<II", head[at + 12:at + 20])
            f.seek(0, 2)
            return (f.tell() - data - 8) / per_second if per_second else 0.0
    except OSError:
        return 0.0
