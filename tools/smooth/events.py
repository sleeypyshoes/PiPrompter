"""Real sound through both ways of following, at the times a live prompter would have had each result, for score.js and render.mjs.
old: the recogniser that knows only the script's words, and the tracker the prompter had. new: the open recogniser and the place finder.
usage: events.py <cache folder> <root> <out folder> <stamp:run,run ...>...   Recordings stay outside this repository."""
import json
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from reads import Read, hear
from try_finder import follow, today

from autocue.main import script_vocabulary

ROW = 32        # letters on a row, when only the numbers are wanted


def one(job):
    cache, root, out, stamp, run = job
    r = Read(root, stamp, run)
    old = today(r, hear(r.wav, script_vocabulary(r.parsed), f"{cache}/{r.name}.script.json"))
    new, _, ms = follow(r, hear(r.wav, None, f"{cache}/{r.name}.open.json"))
    rows, n = [], 0
    for j, node in enumerate(r.nodes):
        text = r.parsed.raw_tokens[node.raw].text
        if j == 0 or n + len(text) + 1 > ROW:
            rows.append(j)
            n = 0
        n += len(text) + 1
    told = []
    for t, node, on, away, _ in new:        # as main.py tells the screens: on the script, off it, or only that there is a voice
        told.append([round(t, 2), node, on, bool(away)])
    begun = [[0, r.first]]
    for t, node, *_ in old:
        if node != begun[-1][1]:
            begun.append([round(t, 2), node])
    seen, shown = set(), []
    for j, node in enumerate(r.nodes):
        if node.raw not in seen:
            seen.add(node.raw)
            shown.append([j, r.parsed.raw_tokens[node.raw].text, node.line])
    d = {"truth": [[round(b, 2), node] for a, b, w, node, hit in r.truth if hit], "old": begun, "new": told, "lines": rows, "seconds": r.seconds,
         "from": r.first, "shown": shown, "said": [[round(a, 2), round(b, 2), w, bool(hit)] for a, b, w, node, hit in r.truth], "wav": str(r.wav)}
    Path(out).mkdir(parents=True, exist_ok=True)
    (Path(out) / f"{r.name}.json").write_text(json.dumps(d), encoding="utf-8")
    return f"{r.name} {len(r.nodes)} words, {r.seconds:.0f} s, {ms * 1000:.2f} ms a result"


if __name__ == "__main__":
    cache, root, out = sys.argv[1:4]
    jobs = [(cache, root, out, s, int(x)) for a in sys.argv[4:] for s, rs in [a.split(":")] for x in rs.split(",")]
    with ProcessPoolExecutor(8) as ex:
        for line in ex.map(one, jobs):
            print(line, flush=True)
