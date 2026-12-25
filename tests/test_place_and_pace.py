"""The live place finder, and the smooth scroller that follows it. Made-up script: no recordings."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from autocue.place import PlaceFinder, norm

LINES = ["The harbour opened before sunrise and the boats were already waiting.", "Nobody expected the ferry to carry a piano.",
         "Engineers measured the bridge twice because the first answer looked wrong.", "Every village along the river keeps its own calendar.",
         "The baker sells forty loaves on a quiet Tuesday.", "Volcanic soil makes the vineyard unusually generous.",
         "A lighthouse keeper wrote letters to imaginary sailors.", "Winter arrives late, but the mountains notice first."]
SCRIPT, STARTS = [], []
for line in LINES:
    STARTS.append(len(SCRIPT))
    SCRIPT += [norm(w) for w in line.split()]


def test_follows_a_plain_read():
    f = PlaceFinder(SCRIPT, STARTS)
    for i, w in enumerate(SCRIPT):
        at, on = f.feed([w])
        assert i < 2 or (on and abs(at - i) <= 1)


def test_waits_through_an_ad_lib_then_carries_on():
    f = PlaceFinder(SCRIPT, STARTS)
    f.feed(SCRIPT[:STARTS[2]])
    at, on = f.feed(["honestly", "my", "uncle", "once", "tried", "something", "similar", "with", "his", "caravan", "last", "summer"])
    assert not on
    assert abs(at - STARTS[2]) <= 2
    at, on = f.feed(SCRIPT[STARTS[2]:STARTS[2] + 5])
    assert on and at == STARTS[2] + 4


def test_finds_the_reader_far_ahead_and_far_back():
    f = PlaceFinder(SCRIPT, STARTS)
    f.feed(SCRIPT[:6])
    assert f.feed(SCRIPT[STARTS[6]:STARTS[6] + 6]) == (STARTS[6] + 5, True)
    assert f.feed(SCRIPT[STARTS[1]:STARTS[1] + 7]) == (STARTS[1] + 6, True)


def test_a_changed_mind_is_worked_out_again():
    """The recogniser's guesses change: the place is as if it had only ever said the last of them."""
    f, g = PlaceFinder(SCRIPT, STARTS), PlaceFinder(SCRIPT, STARTS)
    f.hear(SCRIPT[:4] + ["piano", "calendar"])
    f.hear(SCRIPT[:8])
    assert f.hear(SCRIPT[:9], final=True).node == g.hear(SCRIPT[:9], final=True).node == 8


def test_a_phrase_heard_twice_in_the_script_does_not_throw_it():
    words = SCRIPT[:STARTS[4]] + SCRIPT[2:7] + SCRIPT[STARTS[4]:]
    f = PlaceFinder(words, STARTS)
    for i, w in enumerate(words[:12]):
        assert f.hear([w], final=True).node <= i + 1


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_the_screen_is_smooth_waits_and_rejoins():
    pace = Path(__file__).parent.parent / "src/autocue/static/pace.js"
    js = """
const {PaceFollower}=require(process.argv[1]); const f=new PaceFollower(); f.reset(0,0); const out={};
let t=0, back=0, most=0, last=0; const run=(to,hear)=>{ while(t<to){ t+=.02; hear&&hear(t); const p=f.tick(t); back=Math.max(back,last-p); most=Math.max(most,(p-last)/.02); last=p; } };
let w=0; run(20, t=>{ const n=Math.floor((t-.55)*2.4); if(n>w){w=n; f.hear(w,t);} }); out.steady=Math.abs(last-20*2.4); out.back=back; out.most=most;
run(30); out.silence=last-w; const quiet=last; run(40); out.still=last-quiet;
let k=t; run(45, t=>{ if(t-k>.4){k=t; f.hear(w,t,true);} }); out.adlib=last-w;
f.hear(w+80,t); run(t+1.5); out.rejoin=Math.abs(last-(w+80)); console.log(JSON.stringify(out));"""
    r = json.loads(subprocess.run(["node", "-e", js, str(pace)], capture_output=True, text=True, check=True).stdout)
    assert r["steady"] < 3 and r["back"] == 0 and r["most"] < 2.2 * 2.6
    assert r["silence"] <= 8 and r["still"] < 0.5 and r["adlib"] <= 8
    assert r["rejoin"] < 6
