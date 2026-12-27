"""
The sound-only version of a podcast: everybody's own microphone put
together at one loudness, the person's own music before and after it,
and the chapters inside the file. The recordings are only read.

An .m4a, because every FFmpeg we ship can make one and it can hold
chapters; ours has no MP3 encoder.
"""

from __future__ import annotations

import asyncio
import contextlib
import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np

from .shoot import inside
from .wavs import read_wav, wav_info

LOUD = -16.0            # LUFS, what podcast players ask for
SPEECH = -23.0          # dB: how loud each person's own speech is made before they are put together
EVENED = 18.0           # dB: the most one person is turned up or down for it
MUSIC = 30.0            # seconds of the music, at most
FADE = 3.0
MOST = 400              # recordings


class MixProblem(ValueError):
    """Why there is none, in words for the person."""


def speech_level(path: Path) -> float:
    """How loud the speech in a recording is, in dB: that of its louder tenths of a second, looked at a minute at a time."""
    rate, seconds = wav_info(path)
    loud: list[float] = []
    for start in np.arange(0.0, max(seconds, 0.1), 60.0):
        _, sound = read_wav(path, float(start), 20.0)       # a third of it is plenty to know
        block = max(1, rate // 10)
        blocks = sound[:len(sound) - len(sound) % block].reshape(-1, block)
        loud += [float(p) for p in 10 * np.log10(np.mean(blocks * blocks, axis=1) + 1e-10)]
    return float(np.percentile(loud, 90)) if loud else -100.0


def plan(root: Path, said: dict[str, Any]) -> dict[str, Any]:
    """What was asked, checked. Raises MixProblem."""
    files = []
    for one in said.get("files") if isinstance(said.get("files"), list) else []:
        path, at = inside(root, one.get("file")) if isinstance(one, dict) else None, one.get("at") if isinstance(one, dict) else None
        if path is None or not path.is_file() or isinstance(at, bool) or not isinstance(at, (int, float)) or not 0 <= at < 1e6:
            raise MixProblem("One of the recordings isn't there any more")
        files.append({"path": path, "at": float(at), "who": str(one.get("who") or path.parent.name)})
    if not 1 <= len(files) <= MOST:
        raise MixProblem("There's no sound to put together")
    music = {}
    for which in ("intro", "outro"):
        if said.get(which):
            path = Path(str(said[which]))
            if not path.is_absolute() or not path.is_file():
                raise MixProblem("The music isn't there any more. Choose it again")
            music[which] = path
    chapters = [(max(0.0, float(c["at"])), " ".join(str(c.get("name") or "").split())[:200]) for c in said.get("chapters") or []
                if isinstance(c, dict) and isinstance(c.get("at"), (int, float)) and not isinstance(c["at"], bool)]
    name = " ".join("".join(" " if c in '<>:"/\\|?*' or c < " " else c for c in str(said.get("name") or "")).split())[:80].strip(". ")
    return {"files": files, "chapters": sorted(chapters), "name": name or "Podcast", **music}


async def _run(*args: str) -> str:
    """FFmpeg, out of the way of everything else. Returns what it said. Raises MixProblem."""
    nice = ("nice", "-n", "15") if shutil.which("nice") else ()
    process = await asyncio.create_subprocess_exec(*nice, *args, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await process.communicate()
    except asyncio.CancelledError:
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        await process.wait()
        raise
    if process.returncode:
        raise MixProblem(f"The sound couldn't be put together ({(err.decode(errors='replace').strip().splitlines() or ['no reason given'])[-1][:200]})")
    return out.decode(errors="replace")


async def seconds_of(path: Path) -> float:
    said = await _run("ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path))
    try:
        return float(said.strip().splitlines()[0])
    except (ValueError, IndexError):
        raise MixProblem(f"{path.name} isn't music that can be played") from None


def _escaped(text: str) -> str:
    return "".join("\\" + c if c in "=;#\\\n" else c for c in text)


def tags(name: str, chapters: list[tuple[float, str]], shift: float, end: float) -> str:
    """FFmpeg's own way of writing down a title and chapters. What comes before the first belongs to it."""
    lines = [";FFMETADATA1", f"title={_escaped(name)}"]
    for n, (at, title) in enumerate(chapters):
        starts, stops = 0.0 if n == 0 else at + shift, chapters[n + 1][0] + shift if n + 1 < len(chapters) else end
        if stops > starts:
            lines += ["[CHAPTER]", "TIMEBASE=1/1000", f"START={round(starts * 1000)}", f"END={round(stops * 1000)}", f"title={_escaped(title)}"]
    return "\n".join(lines) + "\n"


async def make(root: Path, said: dict[str, Any], tell: Callable[[str], None] = lambda _: None) -> dict[str, Any]:
    """Makes it in the shoot's folder, in place of the one before. Returns {file, seconds, intro}: intro is how much later everything is."""
    asked = plan(root, said)
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        raise MixProblem("FFmpeg isn't on this computer, and this needs it")
    tell("listening")
    by_person: dict[str, list[float]] = {}
    for f in asked["files"]:
        by_person.setdefault(f["who"], []).append(await asyncio.to_thread(speech_level, f["path"]))
    gains = {who: min(EVENED, max(-EVENED, SPEECH - max(levels))) if max(levels) > -70 else 0.0 for who, levels in by_person.items()}
    length = max(f["at"] + wav_info(f["path"])[1] for f in asked["files"])
    intro = min(MUSIC, await seconds_of(asked["intro"])) if "intro" in asked else 0.0
    outro = min(MUSIC, await seconds_of(asked["outro"])) if "outro" in asked else 0.0
    shift = max(0.0, intro - min(FADE, intro / 2))          # the first words come in as the music goes
    ends = shift + length

    inputs: list[str] = []
    chains = []
    for n, f in enumerate(asked["files"]):
        inputs += ["-i", str(f["path"])]
        chains.append(f"[{n}:a]aresample=48000,highpass=f=70,volume={gains[f['who']]:.2f}dB,adelay={round((f['at'] + shift) * 1000)}:all=1[v{n}]")
    voices = len(asked["files"])
    chains.append("".join(f"[v{n}]" for n in range(voices)) + f"amix=inputs={voices}:normalize=0:duration=longest,loudnorm=I={LOUD}:TP=-1.5:LRA=11,aresample=48000,aformat=channel_layouts=stereo[talk]")
    parts = ["[talk]"]
    for which, seconds, at in (("intro", intro, 0.0), ("outro", outro, max(0.0, ends - 1.0))):
        if seconds:
            n = len(inputs) // 2
            inputs += ["-i", str(asked[which])]
            fade = min(FADE, seconds / 2)
            chains.append(f"[{n}:a:0]atrim=0:{seconds:.3f},loudnorm=I={LOUD - 3}:TP=-1.5,aresample=48000,aformat=channel_layouts=stereo,afade=t=out:st={seconds - fade:.3f}:d={fade:.3f},"
                          f"adelay={round(at * 1000)}:all=1[{which}]")
            parts.append(f"[{which}]")
    chains.append(f"{''.join(parts)}amix=inputs={len(parts)}:normalize=0:duration=longest,alimiter=limit=0.84:level=0[out]")
    whole = max(ends, ends - 1.0 + outro)

    tell("making")
    target = root / f"{asked['name']}.m4a"
    part = target.with_name(target.stem + ".part.m4a")
    with tempfile.TemporaryDirectory() as temp:
        about, graph = Path(temp) / "about.txt", Path(temp) / "graph.txt"
        about.write_text(tags(asked["name"], asked["chapters"], shift, whole), encoding="utf-8")
        graph.write_text(";\n".join(chains), encoding="utf-8")
        n = len(inputs) // 2
        try:
            await _run("ffmpeg", "-v", "error", "-y", *inputs, "-i", str(about), "-filter_complex_script", str(graph), "-map", "[out]", "-map_metadata", str(n), "-map_chapters", str(n),
                       "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(part))
            part.replace(target)
        finally:
            part.unlink(missing_ok=True)
    return {"file": target.name, "seconds": round(whole, 1), "intro": round(shift, 3)}
