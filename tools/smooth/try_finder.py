"""How well the finder keeps the place on saved reads, through the real recogniser. usage: try_finder.py <cache folder> <root> <stamp:run,run ...>...
A read is lost while the place shown is more than 12 script words from where the reader is."""
import sys, time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
from reads import PLANS, WORK, Mix, Read, hear
from autocue.main import script_vocabulary
from autocue.place import PlaceFinder
from autocue.tracker import ScriptTracker

LOST = 12


def follow(read, events, make=PlaceFinder):
    f = make(read.nodes, at=read.first); out = []; spent = 0.0; n = 0
    for t, final, words in events:
        q = time.perf_counter(); p = f.hear([(w, a, b) for w, a, b in words if w != "[unk]"], final); spent += time.perf_counter() - q; n += 1
        out.append((t + WORK, p.node, p.on, p.away, p.moved))
    return out, f, spent / max(1, n)


def score(read, shown):
    """At the end of each word that was read from the script: where the screen was about 0.7 s later."""
    r = dict(words=0, lost=0, false=0, episodes=[], behind=[]); i = 0; now = read.first - 1; since = None; near = True
    for k, (a, b, w, node, hit) in enumerate(read.truth):
        t = b + 0.7
        while i < len(shown) and shown[i][0] <= t: now = shown[i][1]; i += 1
        if not hit: continue
        # the word really being said by then
        j = k
        while j + 1 < len(read.truth) and read.truth[j + 1][0] <= t - 0.5: j += 1
        real = read.truth[j][3] if read.truth[j][4] and abs(read.truth[j][3] - node) < 8 else node
        r["words"] += 1; e = now - real; r["behind"].append(e)
        if abs(e) > LOST:
            r["lost"] += 1
            if since is None: since = a
        elif since is not None: r["episodes"].append((round(since, 1), round(a - since, 1), e)); since = None
    if since is not None: r["episodes"].append((round(since, 1), round(read.truth[-1][1] - since, 1), None))
    # a false jump: a move to somewhere far from both the word just read and the words read next
    for (t0, p0, *_), (t1, p1, *_) in zip(shown, shown[1:]):
        if abs(p1 - p0) > 14 or p1 < p0 - 2:
            around = [x[3] for x in read.truth if x[4] and t1 - 4 < x[1] < t1 + 3]
            if not any(-4 <= p1 - x <= 14 for x in around): r["false"] += 1; r["episodes"].append(("FALSE", round(t1, 1), p0, p1, around[:1]))
    return r


def today(read, events):
    """The tracker the prompter has now, on the recogniser that knows only the script's words."""
    import bisect
    tr = ScriptTracker(read.text, window_size=8, match_threshold=65.0, jump_threshold=3, max_jump_distance=50, skip_headers=True)
    if read.first: tr.jump_to(read.parsed.raw_to_speakable[read.nodes[read.first].raw][0])
    raws = [x.raw for x in read.nodes]; out = []
    for t, final, words in events:
        q = " ".join(w for w, *_ in words if w != "[unk]")
        if q: out.append((t + WORK, bisect.bisect_left(raws, tr.update(q, is_partial=not final).word_index) - 1, True, False, False))
    return out


def one(job):
    cache, root, stamp, run, *mix = job; read = Mix(cache, mix[0], root, stamp, run, mix[1], PLANS[mix[0]](mix[2])) if mix else Read(root, stamp, run)
    ev = hear(read.wav, None, f"{cache}/{read.name}.open.json"); g = hear(read.wav, script_vocabulary(read.parsed), f"{cache}/{read.name}.script.json")
    return read.name, [("today", score(read, today(read, g)), 0.0)] + [(k, *(lambda s: (score(read, s[0]), s[2]))(follow(read, e))) for k, e in (("open", ev), ("script", g))]


if __name__ == "__main__":
    cache, jobs, root = sys.argv[1], [], None
    for a in sys.argv[2:]:
        if ":" in a and not a[1] == ":": 
            s, r, *m = a.split(":"); jobs += [(cache, root, s, int(x), *([m[0], m[1], float(m[2])] if m else [])) for x in r.split(",")]
        else: root = a
    tot = {}
    with ProcessPoolExecutor(8) as ex:
        for name, rs in ex.map(one, jobs):
            for k, r, ms in rs:
                T = tot.setdefault(k, [0, 0, 0, 0]); T[0] += r["words"]; T[1] += r["lost"]; T[2] += r["false"]; T[3] += len([e for e in r["episodes"] if e[0] != "FALSE"])
                b = sorted(r["behind"]) or [0]
                print(f"{name:24} {k:6} read {r['words']:4} lost {r['lost']:3} false {r['false']} place median {b[len(b)//2]:+d} p10 {b[len(b)//10]:+d} p90 {b[-len(b)//10]:+d} {ms*1000:.2f} ms  {r['episodes'][:7]}")
    for k, T in tot.items(): print("ALL", k, f"words {T[0]} lost {100*T[1]/max(1,T[0]):.1f}% times {T[3]} false jumps {T[2]}")
