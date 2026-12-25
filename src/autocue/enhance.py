"""
The enhanced clean (HANDOVER-sound.md, Part F): a recording's runs sent
to an online service that cleans speech better than the Pi can, and
brought back as `enhanced_<run>.wav` beside each run, at the run's rate,
exactly its length and in step with it to the sample.

It is an extra. The offline clean is always made; with the setting off,
no key, no credit or no internet, nothing waits for this.

Auphonic is the first service (https://auphonic.com/help/api/, read 21
December 2026). Its key is kept in ~/.autocue-auphonic-key (mode 600)
and never sent to a browser. Auphonic bills by the length of the sound
sent, at least 3 minutes a production, so short runs are joined into one
upload with 2 s of silence between them and split again afterwards.
Every cutter is switched off: nothing may leave the timeline. The
production is deleted from Auphonic once its file is back.

Another service (ElevenLabs Voice Isolator, say) is another class with
the same `check` and `enhance`.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import os
import shutil
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Protocol

import numpy as np

from . import __version__
from . import online as keys
from .pipeline import Pipeline, Skip, idle_priority
from .shaping import raw_to_wav
from .wavs import wav_info

logger = logging.getLogger(__name__)

KEY_FILE = Path.home() / ".autocue-auphonic-key"
API = "https://auphonic.com/api"

GAP = 2.0               # seconds of silence between runs joined into one upload
LEAST = 180.0           # seconds: Auphonic charges at least this much a production
POLL = 5.0              # seconds between asking how a production is getting on
LONGEST = 3600.0        # seconds to wait for one before giving up
MARGIN = 1.0            # seconds either side of a run looked through to line it up
LOOK_FURTHER = 30.0     # and this far when it is not there, only to say why
MATCH = 0.3             # the least correlation believed when lining a run up

# Settings (they live with the cleaning's, so one profile drives both)
CHOICES: dict[str, tuple[str, ...]] = {
    "enhance": ("off", "auphonic"),
    "strength": ("gentle", "standard", "strongest"),
    "echo": ("off", "light", "strong"),
}
DEFAULTS = {"enhance": "off", "strength": "standard", "echo": "off"}

STRENGTH = {"gentle": ("dynamic", 12), "standard": ("dynamic", 0), "strongest": ("speech_isolation", 0)}
ECHO = {"off": -1, "light": 6, "strong": 15}
LOUDNESS = (-13, -14, -15, -16, -18, -19, -20, -23, -24, -26, -27, -31)
PEAKS = (0.0, -0.5, -1.0, -1.5, -2.0, -3.0, -4.0, -5.0, -6.0, -9.0)
BREATH = (3, 6, 9, 12, 15, 18, 24)
STATUS = {0: "Uploading", 1: "Waiting", 4: "Cleaning", 5: "Encoding", 6: "Sending back", 7: "Mixing down",
          12: "Fetching", 14: "Listening"}


def nearest(value: float, allowed: tuple[Any, ...]) -> Any:
    return min(allowed, key=lambda a: abs(a - value))


def algorithms(settings: dict[str, Any]) -> dict[str, Any]:
    """Auphonic's settings, from the cleaning's: strength and echo its own, the rest as the offline clean has them."""
    method, amount = STRENGTH.get(settings.get("strength"), STRENGTH["standard"])
    breaths = settings.get("breaths", "reduce")
    level = settings.get("level", "gentle")
    loudness = settings.get("loudness", -16)
    return {
        "denoise": True, "denoisemethod": method, "denoiseamount": amount,
        "deverbamount": ECHO.get(settings.get("echo"), -1),
        "debreathamount": -1 if breaths == "leave" else 24 if breaths == "replace"
        else nearest(settings.get("breath_db", 10), BREATH),
        "dehum": 0, "dehumamount": 0 if settings.get("tones", "auto") == "auto" else -1,
        "leveler": level != "off", "levelerstrength": 100 if level == "firm" else 70,
        "compressor": "auto" if level != "off" else "off",
        "normloudness": bool(loudness), "loudnesstarget": nearest(loudness or -16, LOUDNESS),
        "maxpeak": nearest(settings.get("ceiling", -1), PEAKS),
        "filtering": bool(settings.get("rumble", 80)), "filtermethod": "hipfilter",
        # Nothing may leave the timeline
        "cutter": False, "silence_cutter": False, "filler_cutter": False, "cough_cutter": False, "music_cutter": False,
    }


def enhanced_path(master: Path) -> Path:
    return master.with_name("enhanced_" + master.name)


def note_path(master: Path) -> Path:
    return enhanced_path(master).with_suffix(".json")


def returned_path(master: Path) -> Path:
    """What came back and could not be lined up: kept, so that a newer version can try again without paying again."""
    return master.with_name("returned_" + master.name)


def is_enhanced(master: Path, how: dict[str, Any]) -> bool:
    """Whether a run has its enhanced file, made from it as it is now and the way asked."""
    try:
        note = json.loads(note_path(master).read_text(encoding="utf-8"))
        return (enhanced_path(master).is_file() and note.get("how") == how
                and note.get("size") == master.stat().st_size)
    except (OSError, ValueError, AttributeError):
        return False


def batches(runs: list[tuple[int, float]]) -> list[list[int]]:
    """
    Which runs go up together: (rate, seconds) each, in order. Runs are
    joined until there are 3 minutes, the least a production costs; a
    short lot left at the end joins the one before. Only runs of one rate
    are joined.
    """
    out: list[list[int]] = []
    group: list[int] = []
    total = 0.0
    for i, (rate, seconds) in enumerate(runs):
        if group and runs[group[0]][0] != rate:
            out.append(group)
            group, total = [], 0.0
        group.append(i)
        total += seconds + (GAP if len(group) > 1 else 0)
        if total >= LEAST:
            out.append(group)
            group, total = [], 0.0
    if group:
        if out and runs[out[-1][0]][0] == rate and \
                sum(runs[i][1] for i in group) + sum(runs[i][1] for i in out[-1]) < 4 * LEAST:
            out[-1].extend(group)
        else:
            out.append(group)
    return out


def credit_needed(runs: list[tuple[int, float]]) -> float:
    """The minutes of credit these runs (rate, seconds) would take: each upload by its length, 3 at the least."""
    return round(sum(max(LEAST, sum(runs[i][1] for i in lot) + GAP * (len(lot) - 1)) for lot in batches(runs)) / 60, 1)


def lag(master: np.ndarray, other: np.ndarray, most: int, rate: int = 48000) -> tuple[int, float]:
    """
    How many samples `other` runs behind `master` (negative: ahead), up to
    `most` either way, and how well they then match (correlation, 0 to 1).
    In the speech band (300 Hz to 3.4 kHz), so the match is by the voice,
    not by the hiss a cleaner takes away or the rumble under it; over the
    loudest 30 s there is.
    """
    n = min(len(master), len(other) - 2 * most)
    if n <= most:
        return 0, 0.0
    step, tenth = min(n, 30 * rate), max(1, rate // 10)
    start = 0
    if n > step:                 # the loudest stretch of that length: speech, not silence
        x = master[:n // tenth * tenth].astype(np.float64)
        power = (x * x).reshape(-1, tenth).sum(axis=1)
        start = int(np.argmax(np.convolve(power, np.ones(max(1, step // tenth)), "valid"))) * tenth
    a = master[start:start + step].astype(np.float64)
    b = other[start:start + step + 2 * most].astype(np.float64)
    size = 1 << int(np.ceil(np.log2(len(b) + len(a))))
    hz = np.fft.rfftfreq(size, 1 / rate)
    band = (hz >= 300) & (hz <= 3400)
    fa, fb = np.fft.rfft(a, size) * band, np.fft.rfft(b, size) * band
    a, b = np.fft.irfft(fa, size)[:len(a)], np.fft.irfft(fb, size)[:len(b)]
    corr = np.fft.irfft(np.fft.rfft(b, size) * np.conj(np.fft.rfft(a, size)), size)[:2 * most + 1]
    energy = np.cumsum(np.concatenate(([0.0], b * b)))
    under = np.sqrt(np.maximum(energy[len(a):len(a) + 2 * most + 1] - energy[:2 * most + 1], 1e-18))
    score = corr / (under * np.sqrt(float(np.sum(a * a))) + 1e-18)
    best = int(np.argmax(score))
    return best - most, float(score[best])


# --------------------------------------------------------------- services

class Enhancer(Protocol):
    name: str

    async def check(self) -> str: ...
    async def enhance(self, src: Path, dst: Path, settings: dict[str, Any],
                      progress: Callable[[float, str], None]) -> dict[str, Any]: ...


class Auphonic:
    """Auphonic's production API: create, upload, start, wait, download, delete."""

    name = "Auphonic"

    def __init__(self, key_file: Path = KEY_FILE, api: str = API) -> None:
        self.key_file, self.api = key_file, api.rstrip("/")
        self.credits: float | None = None       # hours left, as Auphonic last said

    def key(self) -> str | None:
        return keys.load_key(self.key_file)

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"bearer {self.key()}"}

    async def _call(self, session: Any, method: str, path: str, **kw: Any) -> dict[str, Any]:
        async with session.request(method, self.api + path, headers=self._headers(), **kw) as r:
            try:
                body = await r.json(content_type=None)
            except ValueError:
                body = {}
            if r.status == 401:
                raise RuntimeError("Auphonic did not accept the key")
            if r.status >= 400:
                raise RuntimeError(f"Auphonic: {(body or {}).get('error_message') or r.status}")
            return (body or {}).get("data") or {}

    async def check(self) -> str:
        """"" if it can be used now, else what is wrong."""
        import aiohttp
        if not self.key():
            return "Add your Auphonic key"
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as session:
                user = await self._call(session, "GET", "/user.json")
        except RuntimeError as e:
            return str(e)
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError):
            return "Can't reach Auphonic: no internet?"
        with contextlib.suppress(TypeError, ValueError):
            self.credits = float(user.get("credits"))
        if self.credits is not None and self.credits <= 0:
            return "No Auphonic credit left this month"
        return ""

    async def enhance(self, src: Path, dst: Path, settings: dict[str, Any],
                      progress: Callable[[float, str], None]) -> dict[str, Any]:
        """Send one file, wait, and bring the result back as `dst` (as Auphonic made it: 24-bit, its rate)."""
        import aiohttp
        began = time.monotonic()
        timeout = aiohttp.ClientTimeout(total=None, sock_connect=30, sock_read=300)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            body = {"metadata": {"title": src.stem}, "algorithms": algorithms(settings),
                    "output_files": [{"format": "wav-24bit", "mono_mixdown": True}]}
            made = await self._call(session, "POST", "/productions.json", json=body)
            uuid = str(made.get("uuid") or "")
            if not uuid:
                raise RuntimeError("Auphonic did not make the production")
            try:
                progress(0.05, "Sending to Auphonic")
                with open(src, "rb") as f:
                    form = aiohttp.FormData()
                    form.add_field("input_file", f, filename=src.name, content_type="audio/wav")
                    await self._call(session, "POST", f"/production/{uuid}/upload.json", data=form)
                await self._call(session, "POST", f"/production/{uuid}/start.json")
                while True:
                    data = await self._call(session, "GET", f"/production/{uuid}.json")
                    status = data.get("status")
                    if status == 3:
                        break
                    if status in (2, 9, 11):
                        raise RuntimeError(f"Auphonic: {data.get('error_message') or data.get('status_string') or 'failed'}")
                    if time.monotonic() - began > LONGEST:
                        raise RuntimeError("Auphonic took more than an hour")
                    progress(0.35, f"Auphonic: {STATUS.get(status, data.get('status_string') or 'working')}")
                    await asyncio.sleep(POLL)
                files = [o for o in data.get("output_files") or [] if o.get("download_url")]
                if not files:
                    raise RuntimeError("Auphonic made no file")
                progress(0.8, "Bringing it back")
                part = dst.with_name(dst.name + ".part")
                async with session.get(files[0]["download_url"], headers=self._headers()) as r:
                    if r.status >= 400:
                        raise RuntimeError(f"Auphonic: the file could not be fetched ({r.status})")
                    with open(part, "wb") as out:
                        async for chunk in r.content.iter_chunked(1 << 20):
                            out.write(chunk)
                part.replace(dst)
                used = (data.get("used_credits") or {}).get("combined")
                return {"service": self.name, "production": uuid, "status": data.get("status_string"),
                        "minutes": round(float(used) * 60, 1) if isinstance(used, (int, float)) else None,
                        "warning": data.get("warning_message") or "", "took": round(time.monotonic() - began, 1)}
            finally:
                # Their copy of the sound and the result go, whatever happened
                with contextlib.suppress(Exception):
                    await self._call(session, "DELETE", f"/production/{uuid}.json")


# ------------------------------------------------------------------ the stage

async def _ffmpeg(args: list[str]) -> None:
    proc = await asyncio.create_subprocess_exec(*args, stdin=asyncio.subprocess.DEVNULL,
                                                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
                                                **({"preexec_fn": idle_priority} if os.name == "posix" else {}))
    _, err = await proc.communicate()
    if proc.returncode:
        said = err.decode(errors="replace").strip().splitlines()
        raise RuntimeError("ffmpeg: " + (said[-1] if said else "failed"))


def _raw(path: Path) -> np.ndarray:
    return np.fromfile(path, dtype="<f4")


class Enhancing:
    """
    The enhance stage of a recording's job: every run gets an enhanced
    file, unless it has one made the way asked now. Short runs go up
    together. A run whose result cannot be lined up with it is left
    without one, and the report says so.
    """

    def __init__(self, pipeline: Pipeline, masters: Callable[[str], list[Path]],
                 settings: Callable[[], dict[str, Any]], service: Enhancer | None = None) -> None:
        self.pipeline, self.masters, self.settings = pipeline, masters, settings
        self.service: Enhancer = service or Auphonic()
        self.tool = "ffmpeg"
        self.enhancer: Callable[..., Awaitable[dict[str, Any]]] = self.service.enhance
        self.on_enhanced: Callable[[str, list[Path]], Awaitable[None]] | None = None     # told of the runs enhanced
        pipeline.register("enhance", self.work)

    def how(self, settings: dict[str, Any]) -> dict[str, Any]:
        """What makes one enhanced file differ from another."""
        return {"service": settings.get("enhance"), "algorithms": algorithms(settings), "bits": settings.get("bits", 24)}

    def enhanced(self, stamp: str) -> dict[str, Path]:
        return {m.name: enhanced_path(m) for m in self.masters(stamp) if enhanced_path(m).is_file()}

    async def work(self, job: dict[str, Any], queue: Pipeline) -> str:
        stamp = job["stamp"]
        settings = dict(self.settings())
        if settings.get("processing") == "off":
            raise Skip("Sound processing is off: raw only")
        if settings.get("enhance", "off") == "off":
            # It is only ever done for a recording it was asked for: with a key saved, that is enough
            if not getattr(self.service, "key", lambda: None)():
                raise Skip("The enhanced clean is off: add your Auphonic key under Sound cleaning")
            settings["enhance"] = "auphonic"
        runs = self.masters(stamp)
        if not runs:
            raise Skip("No sound kept to enhance")
        tool = shutil.which(self.tool)
        if tool is None:
            raise RuntimeError("ffmpeg is not installed")
        how = self.how(settings)
        todo = [m for m in runs if not is_enhanced(m, how)]
        if not todo:
            return "Already enhanced"
        problem = await self.service.check()
        if problem:
            raise RuntimeError(problem)
        info = [wav_info(m) for m in todo]
        left = getattr(self.service, "credits", None)
        if left is not None and left * 60 < credit_needed(info):
            raise RuntimeError(f"Not enough credit: it needs {credit_needed(info):g} min and there are {left * 60:.0f} left. Nothing was sent")
        lots = batches(info)            # (rate, seconds) each
        made, refused, minutes, front = 0, [], 0.0, None
        for n, lot in enumerate(lots):
            await queue.clear()
            masters = [todo[i] for i in lot]

            def tell(done: float, words: str, n: int = n) -> None:
                queue.report(job, "enhance", (n + done) / len(lots), words + (f": part {n + 1} of {len(lots)}" if len(lots) > 1 else ""))
            report = await self._lot(masters, settings, how, tool, tell)
            made += report["made"]
            refused += report["refused"]
            minutes += report.get("minutes") or 0.0
            front = report["front"] if report["front"] is not None else front
        job.setdefault("facts", {})["enhance"] = len(self.enhanced(stamp))
        if made and self.on_enhanced is not None:
            with contextlib.suppress(Exception):
                await self.on_enhanced(stamp, [m for m in runs if enhanced_path(m).is_file()])
        words = f"{made} run{'' if made == 1 else 's'} enhanced"
        if minutes:
            words += f", {minutes:g} min of Auphonic credit"
        if refused:
            words += f"; {len(refused)} could not be lined up"
            if not made:
                # Not "Done": there is nothing to use, and it may have cost something
                why = (f"{self.service.name} put {front:.0f} s in front of it, maybe the jingle of its free plan" if front is not None
                       else "What came back doesn't match the recording")
                cost = f"It used {minutes:g} min of credit. " if minutes else ""
                raise RuntimeError(f"Not used. {why}. {cost}Your cleaned sound is still there")
        return words

    async def _lot(self, masters: list[Path], settings: dict[str, Any], how: dict[str, Any],
                   tool: str, tell: Callable[[float, str], None]) -> dict[str, Any]:
        """One upload: the runs joined, sent, brought back, split, lined up and written."""
        rate = wav_info(masters[0])[0]
        frames = [len(_read_master(m)) for m in masters]
        gap = round(GAP * rate)
        starts = [sum(frames[:i]) + i * gap for i in range(len(masters))]
        kept, sent = returned_path(masters[0]), {"how": how, "runs": [[m.name, m.stat().st_size] for m in masters]}
        work = masters[0].with_name(f".enhance_{masters[0].stem}")
        work.mkdir(exist_ok=True)
        try:
            joined, back, flat = work / "joined.wav", work / "back.wav", work / "back.f32"
            again = _kept(kept, sent)
            ins = [a for m in masters for a in ("-i", str(m))]
            pads = "".join(f"[{i}:a]aformat=channel_layouts=mono,apad=pad_len={gap if i < len(masters) - 1 else 0}[a{i}];"
                           for i in range(len(masters)))
            graph = pads + "".join(f"[a{i}]" for i in range(len(masters))) + f"concat=n={len(masters)}:v=0:a=1[out]"
            if again is not None:                       # paid for already, and this version may know better how to line it up
                report, back = {**again, "minutes": None}, kept
            else:
                tell(0.0, "Getting the sound ready")
                await _ffmpeg([tool, "-v", "error", "-y", *ins, "-filter_complex", graph, "-map", "[out]",
                               "-c:a", "pcm_s24le", "-ar", str(rate), str(joined)])
                report = await self.enhancer(joined, back, settings, tell)
            tell(0.9, "Lining it up")
            await _ffmpeg([tool, "-v", "error", "-y", "-i", str(back), "-ac", "1", "-af", f"aresample={rate}",
                           "-f", "f32le", "-c:a", "pcm_f32le", str(flat)])
            result = _raw(flat)
            made, refused, lines, front = 0, [], [], None
            margin = round(MARGIN * rate)

            def stretch(start: int, n: int) -> np.ndarray:
                """Where a run should be in what came back, and the margin either side of it (silence past its ends)."""
                a = start - margin
                piece = np.concatenate((np.zeros(max(0, -a), dtype=np.float32), result[max(0, a):start + n + margin]))
                return np.concatenate((piece, np.zeros(max(0, n + 2 * margin - len(piece)), dtype=np.float32)))
            found = []
            for master, start, n in zip(masters, starts, frames, strict=True):
                own, piece = _read_master(master), stretch(start, n)
                shift, match = lag(own, piece, margin, rate)
                lines.append({"run": master.name, "shift_ms": round(shift * 1000 / rate, 2), "match": round(match, 3)})
                found.append((shift, match))
                if match < MATCH:
                    if front is None:
                        front = _in_front(own, result, start, rate)
                    logger.warning("%s: the enhanced sound does not match the run (%.2f): sent %.1f s at %.0f dB, back %.1f s at %.0f dB",
                                   master.name, match, sum(frames) / rate, _loud(own), len(result) / rate, _loud(piece))
            for master, start, n, (shift, match), line in zip(masters, starts, frames, found, lines, strict=True):
                # With something in front of one, none is where it should be: another that seems to match does so by chance
                if match < MATCH or front is not None:
                    refused.append(master.name)
                    continue
                piece = stretch(start, n)
                aligned = piece[margin + shift:margin + shift + n]
                part = work / "aligned.f32"
                aligned.astype("<f4").tofile(part)
                dst = enhanced_path(master)
                await asyncio.to_thread(raw_to_wav, part, dst.with_name(dst.name + ".part"), n, rate,
                                        settings.get("bits", 24), None)
                dst.with_name(dst.name + ".part").replace(dst)
                note_path(master).write_text(json.dumps(
                    {"how": how, "size": master.stat().st_size,
                     "report": {**report, "joined": len(masters), "line_up": line}}, indent=1), encoding="utf-8")
                made += 1
            if refused:
                if back != kept:
                    back.replace(kept)
                kept.with_suffix(".json").write_text(json.dumps({**sent, "tried": __version__, "report": report, "lines": lines,
                                                                 "front": front}, indent=1), encoding="utf-8")
            else:
                for old in (kept, kept.with_suffix(".json")):
                    old.unlink(missing_ok=True)
            return {"made": made, "refused": refused, "minutes": report.get("minutes"), "lines": lines, "front": front}
        finally:
            shutil.rmtree(work, ignore_errors=True)


def _kept(kept: Path, sent: dict[str, Any]) -> dict[str, Any] | None:
    """The report of a file kept from the same runs and settings, if this version has not tried to line it up yet."""
    try:
        note = json.loads(kept.with_suffix(".json").read_text(encoding="utf-8"))
        same = kept.is_file() and {k: note[k] for k in sent} == sent and note["tried"] != __version__
        return dict(note["report"]) if same else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _in_front(own: np.ndarray, result: np.ndarray, start: int, rate: int) -> float | None:
    """
    How many seconds were put in front of a run that was not where it should be, or None if it is nowhere near. A free
    account's files come with Auphonic's jingle (https://auphonic.com/pricing, 22 December 2026). It is said and not cut
    off: files without it are what their paid plans are for.
    """
    most = min(round(LOOK_FURTHER * rate), len(own) - 1)
    piece = np.concatenate((np.zeros(max(0, most - start), dtype=np.float32), result[max(0, start - most):start + len(own) + most]))
    piece = np.concatenate((piece, np.zeros(max(0, len(own) + 2 * most - len(piece)), dtype=np.float32)))
    shift, match = lag(own, piece, most, rate)
    return shift / rate if match >= MATCH and shift > MARGIN * rate else None


def _loud(x: np.ndarray) -> float:
    """How loud a stretch is on the whole, in dBFS."""
    return 20 * math.log10(max(1e-6, float(np.sqrt(np.mean(np.square(x, dtype=np.float64)))))) if len(x) else -120.0


def _read_master(path: Path) -> np.ndarray:
    from .wavs import read_wav
    return read_wav(path)[1]
