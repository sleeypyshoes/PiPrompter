"""How the script moves on a screen: no jumps, whatever is changed while it is moving. Made-up rows."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

GLIDE = Path(__file__).parent.parent / "src/autocue/static/glide.js"
SETUP = """
const {Rows,ScriptMotion}=require(process.argv[1]); const out={};
const words=[]; let y=50; for(let r=0,i=0;r<60;r++){ const n=3+(r*7)%6; for(let k=0;k<n;k++) words.push([i++,y]); y+= r%5===4?120:80; }
const rows=new Rows(words), m=new ScriptMotion(0); m.layout(rows,0); m.place(0,0);
let t=0,last=m.y(0),most=0,back=0; const run=(secs,each)=>{ const to=t+secs; while(t<to-1e-9){ t+=1/60; each&&each(t); m.to(t); const v=m.y(t); most=Math.max(most,Math.abs(v-last)); back=Math.max(back,last-v); last=v; } };
const fresh=()=>{ most=0; back=0; };
"""


def go(js):
    if shutil.which("node") is None:
        pytest.skip("needs node")
    r = subprocess.run(["node", "-e", SETUP + js + ";console.log(JSON.stringify(out))", str(GLIDE)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_rows_are_even_and_joined():
    r = go("""let worst=0,p=rows.y(0); for(let w=0;w<rows.end;w+=.01){const v=rows.y(w); worst=Math.max(worst,v-p); p=v;}
      out.worst=worst; out.there=Math.max(...[3.2,40.5,200.1].map(w=>Math.abs(rows.word(rows.y(w))-w)));""")
    assert r["worst"] < 0.5 and r["there"] < 0.01


def test_steady_is_the_same_speed_all_the_way_and_as_set():
    r = go("""m.choose('steady',120,false,0); run(2); const a=last; fresh(); let least=9; let p=last; run(20,()=>0); out.px=(last-a)/20; out.want=2*rows.perWord(); out.most=most; out.back=back;
      m.choose('steady',240,false,t); run(1); const b=last; run(5); out.fast=(last-b)/5; m.choose('steady',240,true,t); run(1); const c=last; run(5); out.held=last-c; run(1); m.choose('steady',240,false,t); run(200); out.end=rows.bottom()-last;""")
    assert abs(r["px"] - r["want"]) < 0.02 * r["want"] and r["most"] < r["want"] / 60 * 1.02 and r["back"] == 0
    assert abs(r["fast"] - 2 * r["want"]) < 0.03 * r["want"] and r["held"] == 0 and abs(r["end"]) < 0.01


def test_changing_over_nudging_and_agreeing_never_jump():
    r = go("""let w=0; const voice=t=>{const n=Math.floor(t*2.4); if(n>w){w=n;m.hear(w,true,t);} }; run(10,voice); fresh();
      const at=last; m.choose('steady',150,false,t); run(1/60); out.over=Math.abs(last-at); run(5); const b=last; m.nudge(1,t); run(1/60); out.first=Math.abs(last-b); run(1); out.nudged=last-b;
      m.nudge(-2,t); run(1); m.choose('voice',150,false,t); const c=last; run(1/60); out.backover=Math.abs(last-c); run(3); m.agree(3,t); out.most=most;""")
    assert r["over"] < 3 and r["first"] < 5 and r["backover"] < 3 and r["nudged"] > 60 and r["most"] < 12


def test_what_is_drawn_ahead_is_what_happens():
    r = go("""let w=0; run(6,t=>{const n=Math.floor(t*2.4); if(n>w){w=n;m.hear(w,true,t);} }); const a=m.ahead(t,3), t0=t; let worst=0;
      for(const [u,y] of a){ m.to(t0+u); worst=Math.max(worst,Math.abs(m.y(t0+u)-y)); } out.worst=worst; out.n=a.length;
      m.choose('steady',150,false,t0+3); const s=m.ahead(t0+3); out.steady=s.length; out.last=s[s.length-1][1]-rows.bottom();""")
    assert r["worst"] < 0.6 and r["n"] > 20 and r["steady"] < 20 and r["last"] == 0


def test_a_pause_holds_it_and_going_on_does_not_rush():
    r = go("""let w=0; const voice=t=>{const n=Math.floor(t*2.4); if(n>w){w=n;m.hear(w,true,t);} }; run(8,voice); m.choose('voice',140,true,t); run(1); const a=last; run(5,voice); out.held=last-a; fresh(); m.choose('voice',140,false,t); run(2); out.after=last-a;""")
    assert r["held"] < 0.5 and r["after"] < 1
