"""Saved reads, for trying the finder: what was really said and where in the script it was, and what the recogniser made of it live.
Recordings stay outside this repository: a read is named by the folder that holds files/autocue-project/takes, its stamp and its run."""
import json, os, sys, time
from pathlib import Path
import numpy as np
from autocue.judge import split_sentences
from autocue.place import NEVER, PlaceFinder, nodes_of, norm
from autocue.server import render_script_with_word_indices

STEP = 0.1          # seconds of sound at a time, as live
WORK = 0.15         # seconds from the end of a chunk to the screen, for the work a Pi does


def takes_of(root): return Path(root) / "files/autocue-project/takes"


class Read:
    def __init__(self, root, stamp, run):
        T = takes_of(root); self.name = f"{stamp}_{run}"
        s = json.loads((T / f"session_{stamp}.json").read_text(encoding="utf-8"))
        L = [json.loads(x) for x in open(T / f"lines_{stamp}.jsonl", encoding="utf-8")]
        self.text = s["text"]; m = s["masters"][run - 1]; self.wav = T / m["file"]; self.seconds = m["seconds"]; a = m["started"]
        words = [(l["at"] - l["duration"] + w[1] / 1000 - a, l["at"] - l["duration"] + w[2] / 1000 - a, w[0]) for l in L if l["online"] == "done" for w in l["words"]]
        spans = [(x, y) for x, y, _ in words]
        words += [(l["at"] - l["duration"] + w[1] / 1000 - a, l["at"] - l["duration"] + w[2] / 1000 - a, w[0]) for l in L if l["online"] != "done" for w in l["words"]
                  if not any(x < l["at"] - l["duration"] + w[2] / 1000 - a and l["at"] - l["duration"] + w[1] / 1000 - a < y for x, y in spans)]
        self.said = sorted(w for w in words if -0.5 <= w[0] < m["seconds"])
        self.setup()

    def setup(self):
        self.html, self.total, self.parsed = render_script_with_word_indices(self.text)
        self.sentences = split_sentences(self.parsed, False); self.nodes = nodes_of(self.sentences)
        self.truth = settle(self.nodes, self.said)
        on = [t for t in self.truth if t[4]]
        self.first = on[0][3] if on and on[0][3] > 12 else 0
        while self.first and not self.nodes[self.first].first: self.first -= 1


def settle(nodes, said):
    """The accurate words, each in its place, by the best way through the whole read at once."""
    f = PlaceFinder(nodes)
    f.off0[:] = np.minimum(f.off0, 4.0)                 # it may begin anywhere
    import autocue.place as place
    keep, place.TRAIL = place.TRAIL, 10**9
    for w in said:
        for part in w[2].replace("-", " ").replace("–", " ").split(): f.hear([(part, w[0], w[1])], final=True)
    place.TRAIL = keep
    return [(s.start, s.end, s.word, s.node, s.on and s.hit) for s in f.path()]


def hear(wav, grammar=None, cache=None):
    """[[seconds, final, [[word, start, end], ...]], ...] as the recogniser would have given them live."""
    if cache and Path(cache).exists(): return json.loads(Path(cache).read_text(encoding="utf-8"))
    from vosk import KaldiRecognizer, Model, SetLogLevel
    from autocue.audio import AudioConverter
    from autocue.wavs import read_wav
    SetLogLevel(-1); global MODEL
    if "MODEL" not in globals(): MODEL = Model(str(Path.home() / ".cache/autocue/models/vosk-model-small-en-gb-0.15"))
    rate, x = read_wav(wav); x = np.asarray(x, np.float32).reshape(-1); conv = AudioConverter(rate, 1, np.float32, None, 16000)
    rec = KaldiRecognizer(MODEL, 16000, json.dumps(grammar + ["[unk]"])) if grammar else KaldiRecognizer(MODEL, 16000); rec.SetWords(True)
    out, last, step = [], None, int(rate * STEP)
    for i in range(0, len(x), step):
        pcm = conv.process(x[i:i + step].tobytes()); t = round(min(len(x), i + step) / rate, 2)
        if rec.AcceptWaveform(pcm):
            r = json.loads(rec.Result()); out.append([t, True, [[w["word"], round(w["start"], 2), round(w["end"], 2)] for w in r.get("result", [])]]); last = None
        else:
            q = json.loads(rec.PartialResult()).get("partial", "")
            if q != last and q: out.append([t, False, [[w, t - 0.4, t - 0.4] for w in q.split()]]); last = q
    if cache: Path(cache).parent.mkdir(parents=True, exist_ok=True); Path(cache).write_text(json.dumps(out), encoding="utf-8")
    return out


class Mix(Read):
    """A harder read made of real ones: pieces of a read in another order, with talk from a freestyle recording in between."""
    def __init__(self, folder, name, root, stamp, run, talk, plan):
        from autocue.wavs import read_wav
        import wave
        base = Read(root, stamp, run); self.name, self.text = f"{name}_{stamp[8:]}_{run}", base.text
        self.wav = Path(folder) / f"{self.name}.wav"; sound, self.said, at = [], [], 0.0
        chat = Read.__new__(Read); T = takes_of(root); s = json.loads((T / f"session_{talk}.json").read_text(encoding="utf-8")); m = s["masters"][0]
        chat.said = sorted((l["at"] - l["duration"] + w[1] / 1000 - m["started"], l["at"] - l["duration"] + w[2] / 1000 - m["started"], w[0])
                           for l in map(json.loads, open(T / f"lines_{talk}.jsonl", encoding="utf-8")) for w in l["words"]); chat.wav = T / m["file"]
        # the moments a line of the read begins, by its accurate words
        begins, seen = [], -1
        for a, b, w, node, hit in base.truth:
            if hit and base.nodes[node].line != seen: seen = base.nodes[node].line; begins.append(a - 0.12)
        begins.append(base.seconds)
        for kind, x, y in plan:                                     # ("read", first line, last line) or ("talk", from, to)
            src = base if kind == "read" else chat
            if kind == "read": x, y = begins[min(x, len(begins) - 2)], begins[min(y, len(begins) - 1)]
            rate, snd = read_wav(src.wav); snd = np.asarray(snd, np.float32).reshape(-1)[int(x * rate):int(y * rate)]
            if len(snd) < rate: continue
            snd = np.interp(np.arange(0, len(snd), rate / 48000), np.arange(len(snd)), snd).astype(np.float32); f = np.linspace(0, 1, 480, dtype=np.float32); snd[:480] *= f; snd[-480:] *= f[::-1]
            self.said += [(a - x + at, b - x + at, w) for a, b, w in src.said if x <= (a + b) / 2 < y]; sound.append(snd); at += len(snd) / 48000
        self.seconds = at; x = np.concatenate(sound)
        if not self.wav.exists():
            with wave.open(str(self.wav), "wb") as o: o.setnchannels(1); o.setsampwidth(2); o.setframerate(48000); o.writeframes((np.clip(x, -1, 1) * 32767).astype("<i2").tobytes())
        self.setup()


PLANS = {"adlib": lambda t: [("read", 0, 5), ("talk", t, t + 14), ("read", 5, 10), ("talk", t + 20, t + 26), ("read", 10, 99)],
         "skip": lambda t: [("read", 0, 3), ("read", 9, 99)],
         "again": lambda t: [("read", 0, 6), ("read", 4, 9), ("read", 8, 9), ("read", 8, 99)],
         "far": lambda t: [("read", 0, 3), ("talk", t, t + 9), ("read", 9, 14), ("talk", t + 12, t + 18), ("read", 4, 9)]}
