"""
Finding text that is cut, covered or outside its box, on any screen (used by test_text_fits.py).

CUT is JavaScript, run in the page. It looks at each line of text there is to see, as it was laid out, and says which
of them can't be read whole: sliced by a box that hides what is outside it, drawn over by other text, or off the side
of the screen. What a list can scroll to is not cut, and nor is a line that ends in "..." where the whole of it is a
press away (KNOWN: names in rows that open, and what is said in full elsewhere).
"""

CUT = r"""((known) => {
  const bad = [], lines = [], slack = 2.5;
  const shown = e => e.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true });
  const call = e => { let s = e.id ? '#' + e.id : e.tagName.toLowerCase() + (typeof e.className === 'string' && e.className ? '.' + e.className.trim().split(/\s+/).slice(0, 2).join('.') : '');
    const up = !e.id && e.parentElement && e.parentElement.closest('[id]'); return up ? '#' + up.id + ' ' + s : s; };
  const say = (what, e, t) => { const k = what + ': ' + call(e) + ' "' + t.trim().replace(/\s+/g, ' ').slice(0, 60) + '"'; if (!bad.includes(k)) bad.push(k); };
  const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n = walk.nextNode(); n; n = walk.nextNode()) {
    const e = n.parentElement, t = n.data;
    if (!t.trim() || !e || /^(SCRIPT|STYLE|OPTION|TITLE|NOSCRIPT)$/.test(e.tagName) || e.closest('svg') || !shown(e)) continue;
    const css = getComputedStyle(e), size = parseFloat(css.fontSize);
    if (size < 2 || css.color.endsWith(', 0)')) continue;
    const range = document.createRange(); range.selectNodeContents(n);
    // The letters themselves, not the line's box, which may stand out over a tight line-height
    const rects = [...range.getClientRects()].filter(r => r.width > 1 && r.height > 1).map(r => { const mid = (r.top + r.bottom) / 2; return { l: r.left, r: r.right, t: mid - size * 0.42, b: mid + size * 0.42 }; });
    if (!rects.length) continue;
    let dots = false, away = false;
    let box = { l: -1e9, r: 1e9, t: -1e9, b: 1e9 };
    for (let a = e; a && a !== document.documentElement; a = a.parentElement) {
      const s = getComputedStyle(a), r = a.getBoundingClientRect();
      if (s.clipPath !== 'none' && r.width < 3) { away = true; break; }
      const inline = s.display === 'inline';
      const X = s.overflowX, Y = s.overflowY, cx = !inline && X !== 'visible', cy = !inline && Y !== 'visible';
      if (cx && s.textOverflow === 'ellipsis' && (s.whiteSpace.includes('nowrap') || s.whiteSpace === 'pre' || s.textWrapMode === 'nowrap')) dots = dots || (a.scrollWidth > a.clientWidth + 1 ? a : false);
      if (cy && s.webkitLineClamp !== 'none' && a.scrollHeight > a.clientHeight + 2) dots = dots || a;
      const roll = o => o === 'auto' || o === 'scroll';
      // What a box hides for good, against what can be scrolled to
      if (cx && !roll(X)) { box.l = Math.max(box.l, r.left); box.r = Math.min(box.r, r.right); }
      if (cy && !roll(Y)) { box.t = Math.max(box.t, r.top); box.b = Math.min(box.b, r.bottom); }
      if (cy && roll(Y) && !dots) {     // lines it can be scrolled to: they are looked at when they are in view
        for (let i = rects.length; i--;) if (rects[i].b > r.bottom || rects[i].t < r.top) rects.splice(i, 1);
        if (!rects.length) away = true;
      }
      if (cx && roll(X)) { box.l = -1e9; box.r = 1e9; if (rects.some(q => q.l > r.right || q.r < r.left)) away = true; }
      if (cy && roll(Y)) { box.t = -1e9; box.b = 1e9; }
      if (s.position === 'fixed') break;
    }
    if (away) continue;
    if (dots) { if (!known.some(k => dots.matches(k))) say('shortened', dots, t); continue; }
    for (const q of rects) {
      if (q.r <= box.l || q.l >= box.r || q.b <= box.t || q.t >= box.b) { if (q.b > box.t - size && q.t < box.b + size && q.r > box.l && q.l < box.r) say('cut', e, t); continue; }
      if (q.l < box.l - slack || q.r > box.r + slack || q.t < box.t - slack || q.b > box.b + slack) { say('cut', e, t); continue; }
      if (q.r > innerWidth + slack || q.l < -slack) { say('off the side', e, t); continue; }
      // Its own row or button must hold it
      const own = e.closest('button, .ft-step, .sb-row, .setting-row, .card, .sp-card');
      if (own) { const o = own.getBoundingClientRect(); if (q.t < o.top - slack || q.b > o.bottom + slack || q.l < o.left - slack || q.r > o.right + slack) { say('out of its box', e, t); continue; } }
      if (q.t >= 0 && q.b <= innerHeight) lines.push({ q, e, t });
    }
  }
  const top = l => { const x = (l.q.l + l.q.r) / 2, y = (l.q.t + l.q.b) / 2, h = document.elementFromPoint(x, y); return h && (h === l.e || h.contains(l.e) || l.e.contains(h)); };
  const up = lines.filter(l => { l.top = top(l); return true; });
  for (let i = 0; i < up.length; i++) for (let j = i + 1; j < up.length; j++) {
    const a = up[i], b = up[j]; if (a.e === b.e || !(a.top && b.top)) continue;
    const w = Math.min(a.q.r, b.q.r) - Math.max(a.q.l, b.q.l), h = Math.min(a.q.b, b.q.b) - Math.max(a.q.t, b.q.t);
    if (w > 3 && h > 3) say('over other text', a.e, a.t + ' / ' + b.t);
  }
  return bad;
})"""


# The longest each thing can say, put over what the prompter answers: a copy under way with an edit that failed (what
# was on the glass on 22 Dec 2026), an edit waiting for two cameras, and everything failed at once
LONGEST = r"""// The longest each thing can say, put over what the pretend prompter answers
window.CASE='photo'; const c0=()=>window.CASE;
(()=>{ const real=window.fetch.bind(window);
const st=(state,message,more)=>({state,asked:false,progress:state==='done'?1:null,message:message||'',...more});
const jobs=d=>{ const c=window.CASE; (d.jobs||[]).forEach((j,i)=>{ j.name='Freestyle 22 Dec 2026 20.21'; j.facts={...j.facts,clips_held:2.3e9}; j.stages={
 clean:st('done','1 run cleaned'), enhance: c==='photo'?st('done','x'):c==='wait'?st('failed',"Not used. Auphonic added 6 s to the file (its free account's jingle?). The cleaned sound is still there"):st('failed',"Can't reach Auphonic: no internet?"),
 ingest: c==='photo'?st('running','Copying 4 of 4, 0.7 GB',{progress:.9,eta:30}):c==='wait'?st('done','2 clips and 1 proxy, 2.3 GB, all checked'):st('failed','Not enough room: the clips are 121.4 GB and 13.2 GB is free'),
 conform: c==='photo'?st('failed',"No edit made: the A7III recorded, but its clips aren't in yet. Press Make edit again to make it without it"):c==='wait'?st('waiting',"Waiting for the A7III's and the OsmoNano-A123's clips. The edit is made as soon as they are in. Press Make edit to make it without",{waits:['A7III','OsmoNano-A123']}):st('failed',"No edit made: none of the takes was heard in the ILCE-7M4's clips or the ILCE-7M3's clips. Check that they are this recording's clips, and that the cameras recorded sound"),
 deliver: c==='fail'?st('failed','Google Drive did not take the file: the sign-in has run out. Sign in again under Delivery'):st('waiting')}; }); return d; };
// The Cameras page: two cameras tested and well, four with all that can be wrong, one that would not stop, and a test on
const cams=d=>{ const c=window.CASE, cam=(name,say,state,battery,left,more)=>({id:name,name,connected:true,recording:false,say,state,battery,left,live:false,turn:0,...more});
 d.multicam=d.up=true; d.mode=window.MODE||'video'; d.trouble=''; d.off=['OsmoNano-A123','phone','OsmoAction5pro']; d.refused=''; d.resting=''; d.busy=false; d.say='2 ready to record with your read.';
 d.cameras=[cam('A7IV','100%, 6 h 6 min on the card','',100,'6 h 6 min',{live:true}),cam('A7III','100%, card space not reported','',100,'')];
 const row=(name,say,state)=>({name,say,state}), t=d.test={phase:'done',busy:false,say:'Both recorded for 10 seconds, with your microphone.',left:0,seconds:10,files:3,going:[],last:'yesterday, 16:40',rows:[
  row('A7IV recorded and stopped','Clip arrived over Wi-Fi in 14 seconds','good'),row('A7III recorded and stopped','Its clip stays on the card','good'),row('Sound lines up','A7IV matches your microphone','good'),
  row('A7IV clock','1 hour fast. Set it on the camera','check'),row('Room on the cards','A7IV has 6 h 6 min. A7III: not reported, so look at the camera','check')]};
 if(c==='wait'||c==='fail'){ d.cameras=[...d.cameras,cam('OsmoAction5pro','Not connected','bad',null,'',{connected:false}),cam('OsmoNano-A123','Recording. Battery not reported, 24 min on the card','rec',null,'24 min')]; d.trouble='bad'; d.resting='Pictures rest while the cameras record';
  d.say='3 ready to record with your read. OsmoAction5pro not connected.'; d.refused='Wait until your footage is copied'; }
 if(c==='fail'){ t.going=['OsmoAction5pro','OsmoNano-A123']; t.say='Only OsmoNano-A123 recorded for 10 seconds, with your microphone.'; t.rows=[row('OsmoNano-A123 is still recording','It did not stop. Press Stop the cameras, or stop it on the camera','bad'),
  row('A7III did not record','Did not start recording','bad'),row('OsmoAction5pro recorded, then dropped off','It may still be recording. Look at the camera','bad'),row('A7IV recorded and stopped','Its clip is still on its way over Wi-Fi. It stays on the card too','wait'),
  row('Sound does not line up',"The OsmoNano-A123 and your microphone don't match. Talk while it records, then test again",'check'),row('A7IV clock','23 h 14 min apart from the prompter\'s, which has had no internet to set it by','check'),
  row('Room on the cards','A7IV has 6 h 6 min, OsmoNano-A123 has 24 min. A7III and OsmoAction5pro: not reported, so look at the camera','check')]; }
 if(c==='busy'){ Object.assign(t,{phase:'recording',busy:true,left:8,rows:[],say:'Recording. Say something, so the sound can be compared'}); d.resting='Pictures rest while the cameras are tested'; } };
window.fetch=async(u,o)=>{ const r=await real(u,o), p=String(u.url||u).replace(location.origin,'').split('?')[0]; if(!r.ok||(o&&o.method&&o.method!=='GET')) return r;
 if(!['/jobs','/footage','/delivery','/recordings','/sound-page','/cameras-page'].includes(p)) return r;
 const d=await r.json(); if(p==='/jobs') jobs(d);
 if(p==='/delivery'){ d.destination='drive'; d.signedIn=true; }
 if(p==='/recordings') (d.recordings||[]).forEach(x=>{x.name='Freestyle 22 Dec 2026 20.21'});
 if(p==='/footage'){ d.card=true; d.cards=[{dev:'x',name:'Mass-Storage',state:window.CASE==='photo'?'copying':'safe',clips:4}]; }
 if(p==='/cameras-page') cams(d);
 if(p==='/sound-page'){ d.mic={...d.mic,name:'USB Advanced Audio Device Analog Stereo',plugged:true,chosen:true}; if(c0()==='wait'){ d.out={...d.out,name:'WH-1000XM5 Wireless Headphones',ok:false,away:{address:'x',name:'WH-1000XM5 Wireless Headphones',dropped:true}}; } if(c0()==='fail'){ d.out={...d.out,name:'USB: USB Advanced Audio Device',level:70}; } }
 return new Response(JSON.stringify(d),{headers:{'Content-Type':'application/json'}}); }; })();
"""
