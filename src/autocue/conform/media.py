"""Reading what conform needs from a camera clip: its length, frame rate and sound."""

from __future__ import annotations

import re
import shutil
import struct
import subprocess
import wave
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

RATE = 8000             # everything is compared at this rate
CONTAINERS = {b"moov", b"trak", b"mdia", b"minf", b"stbl"}
PCM = {b"twos": ">", b"sowt": "<", b"ipcm": ">", b"lpcm": ">"}
VIDEO = (".mp4", ".mov", ".mxf", ".m4v")


@dataclass
class Clip:
    path: Path
    seconds: float = 0.0
    fps: float = 25.0
    width: int = 1920
    height: int = 1080
    channels: int = 2
    sample_rate: int = 48000
    timecode: float = 0.0           # seconds since midnight at the first frame (from the camera's sidecar)
    codec: bytes = b""
    _audio: dict = field(default_factory=dict, repr=False)


def _boxes(f, start: int, end: int, path: tuple[bytes, ...] = ()):
    """Every box in an MP4, as (path, start of its contents, end)."""
    pos = start
    while pos + 8 <= end:
        f.seek(pos)
        size, kind = struct.unpack(">I4s", f.read(8))
        head = 8
        if size == 1:
            size = struct.unpack(">Q", f.read(8))[0]
            head = 16
        elif size == 0:
            size = end - pos
        if size < head:
            return
        here = path + (kind,)
        yield here, pos + head, pos + size
        if kind in CONTAINERS:
            yield from _boxes(f, pos + head, pos + size, here)
        pos += size


DEVICE = re.compile(rb'<Device\b[^>]*\bmodelName="([^"]+)"')


MODEL = re.compile(rb"DJI ?(?:Osmo|Action|Pocket|Nano)[\w -]{0,24}|Canon EOS [\w -]{1,20}|NIKON [\w -]{1,16}|HERO\d+(?: [A-Z][a-z]+)?"
                   rb"|\bD(?:C|MC)-[A-Z0-9]{2,8}")


def model_noted(path: Path) -> str:
    """The camera a clip's own notes (the udta box of an MP4 or MOV) say it is from, for makers other than Sony. "" if none does."""
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            for where, start, end in _boxes(f, 0, f.tell()):
                if where[-1] in (b"udta", b"meta"):
                    f.seek(start)
                    found = MODEL.search(f.read(min(end - start, 1 << 20)))
                    if found:
                        return found.group(0).decode("ascii").strip(" -_")
    except (OSError, struct.error):
        pass
    return ""


def device(path: Path, reach: int = 4 << 20) -> str:
    """
    The camera a clip came from, by its model (Sony writes it into the
    clip, and into the sidecar beside it on the card): "ILCE-7M4". Empty
    if the clip does not say. What tells two cameras' clips apart once
    they lie in one folder.
    """
    sidecar = path.with_name(path.stem + "M01.XML")
    try:
        if sidecar.is_file():
            found = DEVICE.search(sidecar.read_bytes())
            if found:
                return found.group(1).decode("utf-8", "replace")
        with open(path, "rb") as f:         # the clip's own note of it, near one end or the other
            head = f.read(reach)
            f.seek(0, 2)
            f.seek(max(0, f.tell() - reach))
            found = DEVICE.search(head) or DEVICE.search(f.read(reach))
    except OSError:
        return ""
    return found.group(1).decode("utf-8", "replace") if found else model_noted(path)


def probe(path: Path) -> Clip:
    """What a clip is, read from the file itself (MP4 or MOV) and its Sony sidecar if there is one."""
    clip = Clip(Path(path))
    with open(path, "rb") as f:
        f.seek(0, 2)
        size = f.tell()
        tracks: list[dict] = []
        for where, start, end in _boxes(f, 0, size):
            kind = where[-1]
            f.seek(start)
            if kind == b"trak":
                tracks.append({})
            elif kind == b"mvhd":
                data = f.read(32)
                if data[0] == 1:
                    scale, length = struct.unpack(">IQ", data[20:32])
                else:
                    scale, length = struct.unpack(">II", data[12:20])
                clip.seconds = length / scale if scale else 0.0
            elif not tracks:
                continue
            elif kind == b"mdhd":
                data = f.read(36)
                tracks[-1]["scale"] = struct.unpack(">I", data[20:24] if data[0] == 1 else data[12:16])[0]
            elif kind == b"hdlr":
                tracks[-1].setdefault("kind", f.read(12)[8:12])      # the first: a QuickTime file has a second, for its data
            elif kind == b"stsd":
                tracks[-1]["stsd"] = f.read(min(end - start, 256))
            elif kind == b"stts":
                data = f.read(16)
                if struct.unpack(">I", data[4:8])[0]:
                    tracks[-1]["delta"] = struct.unpack(">I", data[12:16])[0]
            elif kind in (b"stsc", b"stsz", b"stco", b"co64"):
                tracks[-1][kind] = (start, end)
        for track in tracks:
            entry = track.get("stsd", b"")
            if track.get("kind") == b"vide" and len(entry) >= 44:
                clip.width, clip.height = struct.unpack(">HH", entry[40:44])
                if track.get("delta") and track.get("scale"):
                    clip.fps = track["scale"] / track["delta"]
            elif track.get("kind") == b"soun" and len(entry) >= 44 and not clip._audio:
                clip.codec = entry[12:16]
                clip.channels, bits = struct.unpack(">HH", entry[32:36])
                clip.sample_rate = struct.unpack(">I", entry[40:44])[0] >> 16 or track.get("scale", 48000)
                order = PCM.get(clip.codec)
                if clip.codec == b"ipcm" and b"pcmC" in entry:
                    at = entry.index(b"pcmC")
                    order = "<" if entry[at + 8] & 1 else ">"
                    bits = entry[at + 9]
                if order and bits in (16, 24):
                    clip._audio = {"order": order, "bits": bits, **{k: track[k] for k in track if isinstance(k, bytes)}}
        if tracks and not any(t.get("kind") == b"soun" for t in tracks):
            clip.channels = 0           # a picture with no sound (what the Pi records from a camera on USB)
    sidecar = path.with_name(path.stem + "M01.XML")
    if sidecar.is_file():
        text = sidecar.read_text(encoding="utf-8", errors="replace")
        fps = re.search(r'formatFps="([\d.]+)', text)
        if fps:
            clip.fps = float(fps.group(1))
        ltc = re.search(r'<LtcChange[^>]*frameCount="0"[^>]*value="(\d{8})"', text) or \
            re.search(r'<LtcChange[^>]*value="(\d{8})"[^>]*frameCount="0"', text)
        if ltc:
            v = ltc.group(1)        # frames, seconds, minutes, hours
            clip.timecode = int(v[6:8]) * 3600 + int(v[4:6]) * 60 + int(v[2:4]) + int(v[0:2]) / round(clip.fps)
    return clip


def _mono(samples: np.ndarray, rate: int) -> np.ndarray:
    """Mono at RATE, by averaging (enough of a low-pass for finding one sound in another)."""
    step = max(1, round(rate / RATE))
    usable = len(samples) - len(samples) % step
    return samples[:usable].reshape(-1, step).mean(axis=1).astype(np.float32)


def clip_audio(clip: Clip) -> np.ndarray:
    """A clip's sound, mono at RATE. PCM is read straight from the file; anything else needs ffmpeg."""
    if clip._audio:
        a = clip._audio
        width = a["bits"] // 8 * clip.channels
        with open(clip.path, "rb") as f:
            def table(kind: bytes, skip: int) -> bytes:
                start, end = a[kind]
                f.seek(start + skip)
                return f.read(end - start - skip)
            wide = b"co64" in a
            raw = table(b"co64" if wide else b"stco", 8)
            offsets = np.frombuffer(raw, dtype=">u8" if wide else ">u4").astype(np.int64)
            runs = np.frombuffer(table(b"stsc", 8), dtype=">u4").reshape(-1, 3)
            per_chunk = np.zeros(len(offsets), dtype=np.int64)
            for i, (first, count, _) in enumerate(runs):
                last = runs[i + 1][0] - 1 if i + 1 < len(runs) else len(offsets)
                per_chunk[first - 1:last] = count
            sizes = table(b"stsz", 0)
            fixed, total = struct.unpack(">II", sizes[4:12])
            unit = width if fixed in (0, 1) else fixed      # some files count a frame of all channels as one sample
            if fixed == 1:
                unit = width
            parts = []
            # A file whose two tables disagree is read as far as both go
            for offset, count in zip(offsets, per_chunk, strict=False):
                f.seek(int(offset))
                data = f.read(int(count) * unit)
                if a["bits"] == 16:
                    block = np.frombuffer(data[:len(data) - len(data) % width], dtype=a["order"] + "i2")
                else:
                    b = np.frombuffer(data[:len(data) - len(data) % width], dtype=np.uint8).reshape(-1, 3)
                    hi, lo = (0, 1) if a["order"] == ">" else (2, 1)
                    block = (b[:, hi].astype(np.int8).astype(np.int16) << 8) | b[:, lo]
                parts.append(block.reshape(-1, clip.channels).mean(axis=1).astype(np.float32))
        samples = np.concatenate(parts) if parts else np.zeros(0, np.float32)
        return _mono(samples, clip.sample_rate)
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError(
            f"{clip.path.name}: its sound is {clip.codec.decode('latin1') or 'in a format'} conform can't read by itself. "
            "Install ffmpeg (https://ffmpeg.org) and put it on the PATH, or record with Linear PCM sound.")
    out = subprocess.run([ffmpeg, "-v", "error", "-i", str(clip.path), "-vn", "-ac", "1", "-ar", str(RATE),
                          "-f", "s16le", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(out, dtype="<i2").astype(np.float32)


def lay_takes(target: Path, seconds: float, rate: int, takes: list[tuple[float, Path]]) -> None:
    """
    One WAV as long as a clip, with each take's sound at the very sample
    it was found at. An edit can only place things on whole frames: a
    take's own WAV put beside the clip would sit up to half a frame out,
    a different amount for every take. This file starts with the clip, so
    it is in step with it all the way along.
    """
    out = np.zeros(max(1, round(seconds * rate)), dtype="<i2")
    for at, path in takes:
        with wave.open(str(path), "rb") as w:
            if w.getframerate() != rate or w.getsampwidth() != 2:
                continue
            sound = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").reshape(-1, w.getnchannels())[:, 0]
        first = round(at * rate)
        skip = max(0, -first)
        room = len(out) - max(0, first)
        if room > 0 and skip < len(sound):
            piece = sound[skip:skip + room]
            out[max(0, first):max(0, first) + len(piece)] = piece
    with wave.open(str(target), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(out.tobytes())


def wav_audio(path: Path, start: float = 0.0, seconds: float | None = None) -> np.ndarray:
    """A WAV (a take's own, or a stretch of a run's master), mono at RATE, on the scale of 16-bit sound."""
    from ..wavs import read_wav
    try:
        rate, samples = read_wav(path, start, seconds)
    except ValueError as e:
        raise RuntimeError(str(e)) from e
    return _mono(samples * 32768.0, rate)
